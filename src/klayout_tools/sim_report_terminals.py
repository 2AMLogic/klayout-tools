"""Report the nodes of selected flattened ngspice elements (issue #12543).

The requested paths are selectors only. They never appear in the deck.
An X call has no card left in the listing, so it selects its descendants.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Sequence
from typing import Any

from . import sim_expanded_listing as listing
from .sim_errors import SimError
from .sim_measurement_kind import discard_rawfile

OPTION = "report_terminals"
FEATURE = f"options.{OPTION}"
_FILENAMES = (listing.FILENAME, listing.LOGICAL_FILENAME)

# An older development build can have the same release prefix but silently
# ignore the option. Require the worker to reject a malformed selection.
WORKER_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$probe"' EXIT
    echo 'V1 out 0 1' > "$probe/deck.spice" || exit 1
    cat > "$probe/request.json" <<'KLT_TERMINALS_PROBE' || exit 1
{"netlist":"deck.spice","analysis":{"kind":"op"},
 "options":{"report_terminals":[]}}
KLT_TERMINALS_PROBE
    out=$(klt sim "$probe/request.json" --backend local --dry-run \\
        --format json 2>&1) && exit 1
    case "$out" in *"options.report_terminals must be a non-empty list"*) exit 0 ;; esac
    exit 1
)"""


def declared(request: dict[str, Any]) -> bool:
    return OPTION in (request.get("options") or {})


def resolve(request: dict[str, Any]) -> tuple[str, ...]:
    """Validate the original request before a twoport is lowered to AC."""
    if not declared(request):
        return ()
    for key in ("commands", "decks"):
        if key in request:
            raise SimError(f"{FEATURE} does not support request.{key}")
    if request.get("engine", "ngspice") != "ngspice":
        raise SimError(f"{FEATURE} does not support engine {request['engine']!r}")
    if request.get("analysis_steps") is not None:
        raise SimError(f"{FEATURE} does not support analysis_steps")
    analysis = request.get("analysis")
    if not isinstance(analysis, dict):
        raise SimError(f"{FEATURE} requires an analysis object")
    for key in ("passes", "twoport"):
        if analysis.get(key) is not None:
            raise SimError(f"{FEATURE} does not support analysis.{key}")
    kind = analysis.get("kind")
    if str(kind).lower() not in ("op", "dc", "ac", "tran"):
        raise SimError(f"{FEATURE} does not support analysis.kind {kind!r}")
    return _validate_paths(request["options"][OPTION])


def _validate_paths(names: Any) -> tuple[str, ...]:
    if not isinstance(names, list) or not names:
        raise SimError(f"{FEATURE} must be a non-empty list of instance paths")
    for index, name in enumerate(names):
        if not isinstance(name, str) or not name.strip():
            raise SimError(f"{FEATURE}[{index}] must be a non-empty string")
    return tuple(names)


def control_lines(names: tuple[str, ...]) -> list[str]:
    return [listing.COMMAND, listing.LOGICAL_COMMAND] if names else []


def clear_stale(names: tuple[str, ...], corner_dir: str) -> None:
    """Never report an old listing if a new run fails before .control."""
    for name in _FILENAMES if names else ():
        with contextlib.suppress(FileNotFoundError):
            os.remove(os.path.join(corner_dir, name))


def capture(names: tuple[str, ...], corner_dir: str) -> listing.Expanded | None:
    if not names:
        return None
    paths = [os.path.join(corner_dir, name) for name in _FILENAMES]
    expanded = listing.read(paths[0])
    expanded.hierarchy = listing.read_hierarchy(paths[1])
    for path in paths:
        discard_rawfile(path)
    return expanded


# These take optional nodes (substrate, temperature) before the model.
# A conventional MOS needs four nodes even if its bulk names a bin family.
_OPTIONAL_NODES = "dmq"
# The MOS levels whose fourth node is the bulk. It is the back gate of an SOI
# level and the junction temperature of a VDMOS, a model type of its own.
_BULK_LEVELS = frozenset({0, 1, 2, 3, 4, 5, 6, 8, 9, 14, 49, 54, 68, 73})
_NAMES = {
    **dict.fromkeys("rcilv", ("positive", "negative")),
    "d": ("anode", "cathode"),
    "m": ("drain", "gate", "source", "bulk"),
    "q": ("collector", "base", "emitter", "substrate"),
    "j": ("drain", "gate", "source"),
    "z": ("drain", "gate", "source"),
}


def _xspice_nodes(tokens: list[str]) -> list[str | None]:
    """An A card can group ports in vectors or differential pairs. A %vnam
    input (as on a polynomial F or H) names a source instead of a node.
    Inversion takes no position. An unconnected port takes one."""
    ports = re.sub(r"%vnam\s*(?:\[[^\]]*\]|\S+)", "", " ".join(tokens), flags=re.I)
    return [
        None if t.lower() == "null" else t
        for t in re.split(r"[\s~\[\]()]+", ports)
        if t and not t.startswith("%")
    ]


def _model_card(name: str, kind: str, expanded: listing.Expanded) -> str | None:
    """The listed ``.model`` an element's token names. Only a MOS can name the
    family of its bins: ``nm`` for ``nm.1``."""
    name = name.lower()
    if name in expanded.model_types:
        return name
    return expanded.bins.get(name) if kind == "m" else None


def _model_index(element: listing.Element, expanded: listing.Expanded) -> int:
    kind, tokens = element.kind, element.fields
    # A VDMOS without temperature nodes can name its model after the source.
    if kind == "m" and len(tokens) > 3:
        if expanded.model_types.get(tokens[3].lower(), "").startswith("vdmos"):
            return 3
    if kind in _OPTIONAL_NODES:
        # Like ngspice, take the first model after the required nodes.
        for i in range(listing.NODE_COUNTS[kind], len(tokens)):
            if _model_card(tokens[i], kind, expanded):
                return i
    # OSDI N and XSPICE A cards always end with the model.
    return len(element.positional) - 1


def _nodes_and_model(
    element: listing.Element, expanded: listing.Expanded
) -> tuple[Sequence[str | None], str | None]:
    kind, tokens = element.kind, element.positional
    if kind in listing.NODE_COUNTS and kind not in _OPTIONAL_NODES:
        count = listing.NODE_COUNTS[kind]
        model = None
        if kind in "rcl":
            # A passive may carry a value, a model, or both in either order.
            models = expanded.model_types
            model = next((t for t in tokens[count:] if t.lower() in models), None)
        elif kind in "josuwyz":
            at = count + int(kind == "w")  # W's controlling voltage source
            model = tokens[at] if at < len(tokens) else None
        return tokens[:count], model
    at = _model_index(element, expanded)
    nodes = element.fields[:at]
    model = element.fields[at] if tokens else None
    return (_xspice_nodes(nodes) if kind == "a" else nodes), model


def _roles(kind: str, model: str | None, expanded: listing.Expanded) -> tuple[str, ...]:
    """The names of the leading terminals, fewer where the model decides."""
    names = _NAMES.get(kind, ())
    if kind == "m":
        card = _model_card(model or "", kind, expanded) or ""
        if expanded.mos_levels.get(card) not in _BULK_LEVELS:
            return names[:3]
    return names


def _element(
    path: str, element: listing.Element, expanded: listing.Expanded
) -> dict[str, Any]:
    nodes, model = _nodes_and_model(element, expanded)
    names = _roles(element.kind, model, expanded)
    return {
        "path": path,
        "kind": element.kind,
        "model": model,
        "terminals": [
            {
                "position": i + 1,
                "node": node,
                **({"name": names[i]} if i < len(names) else {}),
            }
            for i, node in enumerate(nodes)
        ],
    }


def _matches(
    names: tuple[str, ...], expanded: listing.Expanded | None
) -> dict[str, list[dict[str, Any]]] | None:
    """Group in listing order, including both parent and child selections.
    None if any device has no known place, as it could belong to any of them."""
    if expanded is None or not expanded.has_device_cards:
        return None
    found: dict[str, list[dict[str, Any]]] = {name.lower(): [] for name in names}
    for element in expanded.elements:
        paths = expanded.hierarchy.paths(element)
        if not paths:
            return None
        for path in paths:
            if path in found:
                found[path].append(_element(paths[-1], element, expanded))
    return found


def corner_fields(
    names: tuple[str, ...],
    expanded: listing.Expanded | None,
    diagnostics: list[dict[str, str]],
) -> dict[str, Any]:
    """Report each selector in request order. An unavailable listing leaves
    every selection unknown, distinct from a successful search with no hit."""
    if not names:
        return {}
    found = _matches(names, expanded)
    if found is None:
        diagnostics.append(
            {
                "severity": "warning",
                "code": "terminal_listing_unavailable",
                "message": f"{FEATURE}: listing missing, incomplete or ambiguous",
            }
        )
        return {
            OPTION: [
                {"instance": name, "status": "listing_unavailable", "elements": None}
                for name in names
            ]
        }
    results = []
    for name in names:
        elements = found[name.lower()]
        if not elements:
            diagnostics.append(
                {
                    "severity": "warning",
                    "code": "terminal_instance_unmatched",
                    "message": f"{FEATURE}: no flattened elements at or below {name!r}",
                }
            )
        results.append(
            {
                "instance": name,
                "status": "matched" if elements else "unmatched",
                "elements": elements,
            }
        )
    return {OPTION: results}


def finalize(corners: list[dict[str, Any]], names: tuple[str, ...]) -> None:
    """Corners that never reached the engine have no listing to search."""
    if not names:
        return
    for corner in corners:
        if OPTION not in corner:
            corner.update(corner_fields(names, None, corner["diagnostics"]))
