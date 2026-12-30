"""``klt extract --load-solve`` (issue #12099): the DC node voltages of one net
under a known current at each of its terminals.

``--resistance-graph`` answers every terminal pair of a net, which is an
``N x N`` matrix from ``N - 1`` injections. A static current pattern on a
supply or ground rail is one load vector, so it is one solve: the reference
ports are held at their voltages, each load injects its current, and
:func:`klayout_tools.ir_solver.solve_ir_drop` returns every node voltage.

This module owns the load case (parsing and validation) and the hook
``run_extract`` calls. The geometry-to-graph step is
:mod:`klayout_tools.extract_load_solve_network` and the solve and report are
:mod:`klayout_tools.extract_load_solve_report`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number, is_int
from .extract_base import ExtractError
from .extract_declared_ports import ResistancePort, _modelled_roles, _parse_entry
from .extract_load_solve_network import build_load_network
from .extract_load_solve_report import solve_report

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck

FLAG = "--load-solve"

#: Mesh nodes a load-solve network may take, and by default the mesh cells one
#: conductor polygon may take. Edges get four times the node cap.
DEFAULT_MAX_NODES = 2_000_000

#: Link updates the direct elimination may make (about two minutes of work)
#: before the network goes to the iterative solver instead.
DEFAULT_MAX_DIRECT_WORK = 300_000_000

_CASE_KEYS = ("net", "ports", "loads", "limits")
_PLACE_KEYS = ("name", "layer", "box", "edge", "terminals")
_LIMIT_KEYS = ("max_nodes", "max_mesh_cells", "max_direct_work", "max_iterations")


@dataclass(frozen=True)
class LoadLimits:
    max_nodes: int = DEFAULT_MAX_NODES
    max_mesh_cells: int = DEFAULT_MAX_NODES
    #: ``0`` skips the direct elimination.
    max_direct_work: int = DEFAULT_MAX_DIRECT_WORK
    #: ``None`` keeps the iterative solver's own budget.
    max_iterations: int | None = None


@dataclass(frozen=True)
class LoadCase:
    """A validated load case. ``ports`` are held at ``port_voltages_v`` and
    ``loads`` inject ``load_currents_a`` into the net, each pair aligned."""

    net: str
    ports: tuple[ResistancePort, ...]
    port_voltages_v: tuple[float, ...]
    loads: tuple[ResistancePort, ...]
    load_currents_a: tuple[float, ...]
    deck: ParasiticsDeck
    limits: LoadLimits = LoadLimits()


def _document(source: Any) -> Mapping[str, Any]:
    """The case object: ``source`` itself, or the JSON file it names."""
    if isinstance(source, Mapping):
        return source
    try:
        with open(source, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise ExtractError(f"{FLAG}: cannot read {source!r}: {exc}") from exc
    if not isinstance(document, Mapping):
        raise ExtractError(f"{FLAG}: {source!r} must hold a JSON object")
    return document


def _reject_unknown(given: Mapping[str, Any], known: Sequence[str], what: str) -> None:
    unknown = sorted(str(key) for key in given if key not in known)
    if unknown:
        raise ExtractError(
            f"{FLAG}: {what} has unknown key(s) {', '.join(unknown)} "
            f"(expected {', '.join(known)})"
        )


def _entry(
    entry: Any, what: str, net: str, value_key: str, default: float | None
) -> tuple[ResistancePort, float]:
    """One ``ports[]`` or ``loads[]`` object: where it is, spelled as a
    ``--resistance-port`` without ``net``, and its voltage or current."""
    if not isinstance(entry, Mapping):
        raise ExtractError(f"{FLAG}: {what} must be an object (got {entry!r})")
    _reject_unknown(entry, (*_PLACE_KEYS, value_key), what)
    value = entry.get(value_key, default)
    if not is_finite_number(value):
        raise ExtractError(
            f"{FLAG}: {what} needs a finite number {value_key!r} (got {value!r})"
        )
    fields = {key: entry[key] for key in _PLACE_KEYS if entry.get(key) is not None}
    # A device-terminal entry is named by its selection unless it says otherwise.
    if "name" not in fields and isinstance(fields.get("terminals"), str):
        fields["name"] = fields["terminals"]
    try:
        place = _parse_entry({**fields, "net": net})
    except ExtractError as exc:
        message = str(exc).replace("--resistance-port", f"{FLAG} {what}")
        raise ExtractError(message) from exc
    return place, float(value)


def _entries(
    document: Mapping[str, Any],
    key: str,
    net: str,
    value_key: str,
    default: float | None,
) -> list[tuple[ResistancePort, float]]:
    raw = document.get(key)
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)) or not raw:
        raise ExtractError(f"{FLAG}: {key!r} must be a non-empty array")
    return [
        _entry(entry, f"{key}[{index}]", net, value_key, default)
        for index, entry in enumerate(raw)
    ]


def _limits(raw: Any) -> LoadLimits:
    if raw is None:
        return LoadLimits()
    if not isinstance(raw, Mapping):
        raise ExtractError(f"{FLAG}: 'limits' must be an object (got {raw!r})")
    _reject_unknown(raw, _LIMIT_KEYS, "'limits'")
    given = {key: value for key, value in raw.items() if value is not None}
    for key, value in given.items():
        least = 0 if key == "max_direct_work" else 1
        if not is_int(value) or value < least:
            raise ExtractError(
                f"{FLAG}: limits.{key} must be an integer >= {least} (got {value!r})"
            )
    nodes = given.get("max_nodes", DEFAULT_MAX_NODES)
    return LoadLimits(
        nodes,
        given.get("max_mesh_cells", nodes),
        given.get("max_direct_work", DEFAULT_MAX_DIRECT_WORK),
        given.get("max_iterations"),
    )


def resolve_load_solve(source: Any, deck: ParasiticsDeck | None) -> LoadCase | None:
    """Validate ``run_extract``'s ``load_solve`` value (a case object or the
    path of its JSON file) before any geometry is read. ``None`` in, ``None``
    out."""
    if source is None:
        return None
    if deck is None:
        raise ExtractError(f"{FLAG} requires --parasitics")
    document = _document(source)
    _reject_unknown(document, _CASE_KEYS, "the load case")
    net = document.get("net")
    if not isinstance(net, str) or not net.strip():
        raise ExtractError(f"{FLAG}: 'net' must be a non-empty string")
    net = net.strip()
    ports = _entries(document, "ports", net, "voltage_v", 0.0)
    loads = _entries(document, "loads", net, "current_into_net_a", None)
    roles = _modelled_roles(deck)
    seen: set[str] = set()
    for place, _value in [*ports, *loads]:
        if place.name in seen:
            raise ExtractError(f"{FLAG}: name {place.name!r} is given more than once")
        seen.add(place.name)
        if place.layer is not None and place.layer not in roles:
            raise ExtractError(
                f"{FLAG}: {place.name!r}: unsupported layer {place.layer!r} "
                f"(available: {', '.join(roles)})"
            )
    return LoadCase(
        net,
        tuple(place for place, _ in ports),
        tuple(value for _, value in ports),
        tuple(place for place, _ in loads),
        tuple(value for _, value in loads),
        deck,
        _limits(document.get("limits")),
    )


def solve_load_case(
    case: LoadCase | None,
    netlist: kdb.Netlist,
    extractors: Sequence[kdb.LayoutToNetlist],
    deck: ExtractionDeck,
    top_cell_name: str,
    dbu: float,
) -> dict[str, Any]:
    """The report's ``{"load_solve": {...}}``, or ``{}`` without a case.

    Call it on the extracted netlist before parasitic elements are injected.
    ``extractors`` holds the live ``LayoutToNetlist`` the netlist came from."""
    if case is None:
        return {}
    circuit = netlist.circuit_by_name(top_cell_name)
    if circuit is None or not extractors:
        raise ExtractError(f"{FLAG}: the extraction has no net {case.net!r}")
    network = build_load_network(case, circuit, extractors[0], deck, dbu)
    return {"load_solve": solve_report(case, network)}


def load_solve_text(block: Mapping[str, Any] | None) -> str:
    """The text rendering of the report's ``load_solve`` block, ending in a
    newline; empty when ``--load-solve`` was not given."""
    if block is None:
        return ""
    terminals = block["terminals"]
    solved = [t for t in terminals if t["status"] == "ok"]
    lines = [
        "",
        f"Load solve: {block['status']}, net {block['net']}, {len(solved)} of "
        f"{len(terminals)} terminal(s) solved, {block['nodes']} nodes",
    ]
    if solved:
        low = min(solved, key=lambda t: t["voltage_v"])
        high = max(solved, key=lambda t: t["voltage_v"])
        lines.append(
            f"  voltage: min {low['voltage_v']:.6g} V ({low['name']}), "
            f"max {high['voltage_v']:.6g} V ({high['name']})"
        )
    totals = block["conservation"]
    if totals is not None:
        lines.append(
            "  current into net: terminals "
            f"{totals['terminal_current_into_net_a']:.6g} A, ports "
            f"{totals['port_current_into_net_a']:.6g} A"
        )
    codes = sorted({d["code"] for d in block["diagnostics"]})
    if codes:
        lines.append(f"  diagnostics: {', '.join(codes)}")
    return "\n".join(lines) + "\n"
