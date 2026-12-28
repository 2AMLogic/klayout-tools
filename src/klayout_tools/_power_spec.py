"""Power specification validation, via resistance and extraction limits."""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_int
from ._paths import parse_layer_datatype, reject_unknown_keys, validate_via_entries

#: The keys each part of the ``klt power`` spec file recognises (issue
#: #2243). Any other key is rejected with its full path rather than ignored
#: -- see ``docs/cli/power.md``'s "Unrecognised spec keys".
_SPEC_KEYS = (
    "power_nets",
    "stackup",
    "vias",
    "devices",
    "pads",
    "current_model",
    "max_decomposition_cells",
    "max_ir_iterations",
)
_POWER_NET_KEYS = ("name", "match")
_STACKUP_KEYS = (
    "name",
    "layer",
    "label_layer",
    "sheet_resistance_ohm_per_sq",
    "sheet_resistance_source",
    "current_limit_a_per_um",
    "current_limit_source",
)
_VIA_EXTRA_KEYS = (
    "resistance_ohm",
    "resistance_ohm_source",
    "current_limit_a",
    "current_limit_source",
    "cut_size_um",
    "cut_space_um",
)


class PowerError(Exception):
    """Raised when ``klt power`` cannot run: a bad layout/spec file, a
    malformed stackup/via/power-net declaration, an unresolvable top cell,
    or a request whose declared power nets match no geometry at all.

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback -- see ``docs/json-contract.md``.
    """


#: The ``power_nets`` match modes (issue #2171). ``"label"`` -- the default,
#: and the only one that works on a real pad-connected PDN -- matches a net
#: that *carries* the requested label among the comma-joined label set
#: KLayout names it after; ``"exact"`` is the pre-#2171 behaviour, matching
#: only a net whose whole ``expanded_name()`` is the requested string. See
#: :func:`_matched_nets` and ``docs/cli/power.md``'s "Matching a power net".
_MATCH_MODES = ("label", "exact")


def _parse_power_net_entry(entry: Any, index: int, spec_path: str) -> tuple[str, str]:
    """One ``power_nets`` entry -> ``(name, match_mode)``.

    A bare string is the common form (``"VDD_CORE"``, matched by label); the
    object form ``{"name": ..., "match": "exact"|"label"}`` exists so a spec
    can opt back into whole-name matching when two nets in the same layout
    deliberately share a label.
    """
    if isinstance(entry, dict):
        reject_unknown_keys(
            entry, _POWER_NET_KEYS, spec_path, f"power_nets[{index}]", PowerError
        )
        name = str(entry.get("name", "")).strip()
        match = str(entry.get("match", _MATCH_MODES[0]))
    elif isinstance(entry, str):
        name, match = entry.strip(), _MATCH_MODES[0]
    else:
        name, match = "", _MATCH_MODES[0]
    if not name:
        raise PowerError(
            f"spec '{spec_path}': power_nets[{index}] must be a non-empty string or "
            "an object with a non-empty 'name' (and an optional 'match' mode)"
        )
    if match not in _MATCH_MODES:
        raise PowerError(
            f"spec '{spec_path}': power_nets[{index}] 'match' must be one of "
            f"{', '.join(repr(mode) for mode in _MATCH_MODES)} (got {match!r})"
        )
    return name, match


def _validate_power_nets(spec: dict[str, Any], spec_path: str) -> list[dict[str, str]]:
    """The spec's ``power_nets`` as ``[{"name", "match"}]``, deduplicated by
    name in first-seen order (the order ``networks`` is reported in)."""
    raw = spec.get("power_nets")
    if not isinstance(raw, list) or not raw:
        raise PowerError(f"spec '{spec_path}' must have a non-empty 'power_nets' array")
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, entry in enumerate(raw):
        name, match = _parse_power_net_entry(entry, index, spec_path)
        if name in seen:
            continue
        seen.add(name)
        entries.append({"name": name, "match": match})
    return entries


def _parse_nonneg_float(raw: Any, spec_path: str, field: str) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise PowerError(
            f"spec '{spec_path}': {field} must be a number (got {raw!r})"
        ) from exc
    if value < 0:
        raise PowerError(f"spec '{spec_path}': {field} must be >= 0 (got {value!r})")
    return value


def _validate_stackup_entry(
    entry: Any, i: int, spec_path: str, names: set[str]
) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise PowerError(f"spec '{spec_path}': stackup[{i}] must be a JSON object")
    reject_unknown_keys(entry, _STACKUP_KEYS, spec_path, f"stackup[{i}]", PowerError)
    for key in ("name", "layer", "sheet_resistance_ohm_per_sq"):
        if key not in entry:
            raise PowerError(f"spec '{spec_path}': stackup[{i}] missing {key!r}")
    name = str(entry["name"])
    if name in names:
        raise PowerError(f"spec '{spec_path}': duplicate stackup name {name!r}")
    names.add(name)

    layer = parse_layer_datatype(
        str(entry["layer"]), spec_path, f"stackup[{i}].layer", PowerError
    )
    label_layer = None
    if entry.get("label_layer") is not None:
        label_layer = parse_layer_datatype(
            str(entry["label_layer"]),
            spec_path,
            f"stackup[{i}].label_layer",
            PowerError,
        )

    sheet_r = _parse_nonneg_float(
        entry["sheet_resistance_ohm_per_sq"],
        spec_path,
        f"stackup[{i}].sheet_resistance_ohm_per_sq",
    )

    # `current_limit_a_per_um` (issue #846, Phase 1c): this role's own
    # EM (electromigration) current-density limit, expressed the same
    # way the PDK's own tech LEF expresses it -- a per-width-micron
    # current, not a per-area one (see `docs/cli/power.md`'s "EM
    # current-density verdict" section for why: a `DCCURRENTDENSITY`
    # entry in a real sky130 `.tlef` is already `mA/um` at that layer's
    # fixed drawn thickness, so no separate thickness term is needed).
    # Optional -- a stackup entry that omits it simply reports no EM
    # verdict for its edges (`current_limit_a: null`), matching how an
    # omitted `label_layer` simply cannot name a net.
    current_limit_a_per_um = entry.get("current_limit_a_per_um")
    if current_limit_a_per_um is not None:
        current_limit_a_per_um = _parse_nonneg_float(
            current_limit_a_per_um, spec_path, f"stackup[{i}].current_limit_a_per_um"
        )

    # `current_limit_source` (optional): a free-text citation of exactly
    # where `current_limit_a_per_um` came from (e.g. the PDK doc/rule
    # name), echoed back in `em_verdict` -- see `docs/cli/power.md`'s
    # worked example, which cites a real sky130 `.tlef`
    # `DCCURRENTDENSITY` line this way.
    current_limit_source = entry.get("current_limit_source")
    if current_limit_source is not None:
        current_limit_source = str(current_limit_source)

    # Issue #5791: the `sheet_resistance_ohm_per_sq` citation.
    sheet_resistance_source = _read_source_citation(entry, "sheet_resistance_source")

    return {
        "name": name,
        "layer": layer,
        "label_layer": label_layer,
        "sheet_resistance_ohm_per_sq": sheet_r,
        "sheet_resistance_source": sheet_resistance_source,
        "current_limit_a_per_um": current_limit_a_per_um,
        "current_limit_source": current_limit_source,
    }


def _validate_stackup(spec: dict[str, Any], spec_path: str) -> list[dict[str, Any]]:
    raw = spec.get("stackup")
    if not isinstance(raw, list) or not raw:
        raise PowerError(f"spec '{spec_path}' must have a non-empty 'stackup' array")

    names: set[str] = set()
    entries = [
        _validate_stackup_entry(entry, i, spec_path, names)
        for i, entry in enumerate(raw)
    ]

    if not any(entry["label_layer"] is not None for entry in entries):
        raise PowerError(
            f"spec '{spec_path}': at least one 'stackup' entry must set "
            "'label_layer' -- otherwise no net in the layout can ever be "
            "matched by name"
        )
    return entries


def _validate_via_cut_geometry(
    entry: dict[str, Any], spec_path: str, i: int
) -> dict[str, float | None]:
    """Issue #3401: optional cut geometry, both-or-neither, so a merged
    via-array shape can be priced as ``resistance_ohm / n_cuts``."""
    if ("cut_size_um" in entry) != ("cut_space_um" in entry):
        raise PowerError(
            f"spec '{spec_path}': vias[{i}] must give 'cut_size_um' and "
            "'cut_space_um' together or neither"
        )
    cut_geometry: dict[str, float | None] = {"cut_size_um": None, "cut_space_um": None}
    for key in cut_geometry:
        if key not in entry:
            continue
        try:
            value = float(entry[key])
        except (TypeError, ValueError) as exc:
            raise PowerError(
                f"spec '{spec_path}': vias[{i}].{key} must be a number "
                f"(got {entry[key]!r})"
            ) from exc
        if not value > 0:
            raise PowerError(
                f"spec '{spec_path}': vias[{i}].{key} must be > 0 (got {value!r})"
            )
        cut_geometry[key] = value
    return cut_geometry


def _read_source_citation(entry: dict[str, Any], key: str) -> str | None:
    """An optional provenance-citation spec field (issue #5791),
    ``str()``-coerced exactly like ``current_limit_source``: free text, in
    any JSON type, never type-checked."""
    value = entry.get(key)
    return None if value is None else str(value)


def _via_resistance_citation(
    entry: dict[str, Any],
    spec_path: str,
    index: int,
    resistance_ohm: float | None,
) -> str | None:
    """The via's optional ``resistance_ohm_source`` citation (issue #5791),
    refused without an explicit ``resistance_ohm``: under ``--deck`` an
    omitted number is filled from the deck
    (:func:`_apply_deck_via_resistance`) and the report's own
    ``vias[].resistance_source`` would then say ``deck:<name>:<corner>``, so
    echoing a spec citation on top would assert false provenance in a report
    ``klt signoff`` can cite. An explicit ``resistance_ohm`` always wins
    over the deck, so every accepted citation is truthful."""
    source = _read_source_citation(entry, "resistance_ohm_source")
    if source is not None and resistance_ohm is None:
        raise PowerError(
            f"spec '{spec_path}': vias[{index}] gives "
            "'resistance_ohm_source' without 'resistance_ohm' -- "
            "with --deck the number would come from the deck and "
            "the citation would claim spec provenance it does not "
            "have; set 'resistance_ohm' explicitly or drop the "
            "citation"
        )
    return source


def _validate_vias(
    spec: dict[str, Any],
    spec_path: str,
    stackup_names: list[str],
    *,
    deck_given: bool = False,
) -> list[dict[str, Any]]:
    """``deck_given`` (issue #3400) makes ``resistance_ohm`` optional: a via
    that omits it gets ``resistance_ohm: None`` here and is filled from the
    parasitics deck by :func:`_apply_deck_via_resistance`. An explicit value
    (including ``0``) is always kept as the spec's own."""
    entries: list[dict[str, Any]] = []
    for i, entry, name, layer, between in validate_via_entries(
        spec,
        spec_path,
        stackup_names,
        PowerError,
        required_keys=(
            ("layer", "between")
            if deck_given
            else ("layer", "between", "resistance_ohm")
        ),
        extra_allowed_keys=_VIA_EXTRA_KEYS,
    ):
        resistance_ohm: float | None = None
        if "resistance_ohm" in entry:
            try:
                resistance_ohm = float(entry["resistance_ohm"])
            except (TypeError, ValueError) as exc:
                raise PowerError(
                    f"spec '{spec_path}': vias[{i}].resistance_ohm must be a "
                    f"number (got {entry['resistance_ohm']!r})"
                ) from exc
            if resistance_ohm < 0:
                raise PowerError(
                    f"spec '{spec_path}': vias[{i}].resistance_ohm must be >= 0 "
                    f"(got {resistance_ohm!r})"
                )

        # `current_limit_a` (issue #846, Phase 1c): this via role's own EM
        # limit -- unlike a metal role's `current_limit_a_per_um`, a real
        # PDK's `DCCURRENTDENSITY` for a via/cut layer is already a flat
        # per-shape amperage (e.g. sky130's `.tlef` "mA per via"), matching
        # this spec's existing "one merged via polygon = one resistor"
        # model (`resistance_ohm` above): the limit applies verbatim to
        # every merged via edge this role contributes, with no width term.
        current_limit_a = entry.get("current_limit_a")
        if current_limit_a is not None:
            current_limit_a = _parse_nonneg_float(
                current_limit_a, spec_path, f"vias[{i}].current_limit_a"
            )

        current_limit_source = entry.get("current_limit_source")
        if current_limit_source is not None:
            current_limit_source = str(current_limit_source)

        # Issue #5791; deck guard in `_via_resistance_citation`.
        resistance_ohm_source = _via_resistance_citation(
            entry, spec_path, i, resistance_ohm
        )

        cut_geometry = _validate_via_cut_geometry(entry, spec_path, i)

        entries.append(
            {
                "name": name,
                "layer": layer,
                "between": between,
                "resistance_ohm": resistance_ohm,
                "resistance_source": "spec",
                "resistance_ohm_source": resistance_ohm_source,
                "current_limit_a": current_limit_a,
                "current_limit_source": current_limit_source,
                **cut_geometry,
            }
        )
    return entries


def _apply_deck_via_resistance(
    vias: list[dict[str, Any]], deck_name: str, corner: str, spec_path: str
) -> None:
    """Fill each via that carries no ``resistance_ohm`` from ``deck_name``'s
    per-cut resistance at ``corner`` (issue #3400), recording
    ``resistance_source = "deck:<name>:<corner>"``. Mutates ``vias``.

    The spec via's GDS ``layer`` is located in the extraction deck's ``vias``
    stack; entry ``i`` there joins ``metals[i]`` to ``metals[i + 1]``, and
    the parasitics deck's :class:`~.decks.parasitics.CutRC` with
    ``lower_metal_index == i`` carries its resistance. A layer the deck does
    not know, a cut level with no curated :class:`CutRC`, or a corner the
    deck does not publish is an error -- never a silent default. A published
    ``0.0`` passes through unchanged (an ideal short).
    """
    from .decks import (
        UnknownExtractionDeckError,
        get_extraction_deck,
        get_parasitics_deck,
    )

    pending = [via for via in vias if via["resistance_ohm"] is None]
    if not pending:
        return
    try:
        extraction = get_extraction_deck(deck_name)
        parasitics = get_parasitics_deck(deck_name)
    except UnknownExtractionDeckError as exc:
        raise PowerError(str(exc)) from exc

    cuts = {cut.lower_metal_index: cut for cut in parasitics.cuts}
    for via in pending:
        layer = tuple(via["layer"])
        label = f"vias[{via['name']!r}] (layer {layer[0]}/{layer[1]})"
        try:
            level = extraction.vias.index(layer)
        except ValueError:
            raise PowerError(
                f"spec '{spec_path}': {label} has no 'resistance_ohm' and "
                f"deck '{deck_name}' has no via layer {layer[0]}/{layer[1]} "
                "to default it from -- set 'resistance_ohm' explicitly"
            ) from None
        cut = cuts.get(level)
        if cut is None:
            raise PowerError(
                f"spec '{spec_path}': {label} has no 'resistance_ohm' and "
                f"deck '{deck_name}' publishes no cut resistance for that "
                "via level -- set 'resistance_ohm' explicitly"
            )
        resistance = cut.resistance(corner)
        if resistance is None:
            raise PowerError(
                f"spec '{spec_path}': {label} has no 'resistance_ohm' and "
                f"deck '{deck_name}' publishes no '{corner}' resistance for "
                f"cut {cut.name!r} -- set 'resistance_ohm' explicitly or "
                "pick another corner"
            )
        via["resistance_ohm"] = resistance
        via["resistance_source"] = f"deck:{deck_name}:{corner}"


def _require_number(
    entry: dict[str, Any], key: str, spec_path: str, field: str
) -> float:
    if key not in entry:
        raise PowerError(f"spec '{spec_path}': {field} missing {key!r}")
    try:
        return float(entry[key])
    except (TypeError, ValueError) as exc:
        raise PowerError(
            f"spec '{spec_path}': {field}.{key} must be a number (got {entry[key]!r})"
        ) from exc


def _validate_max_decomposition_cells(
    spec: dict[str, Any], spec_path: str, default: int
) -> int:
    """Validate the (optional) ``max_decomposition_cells`` field (issue
    #3124): the mesh-cell cap a non-rectangular merged polygon's
    decomposition may need before its island is declared unsolved. Defaults
    to the caller's current decomposition limit."""
    raw = spec.get("max_decomposition_cells")
    if raw is None:
        return default
    if not is_int(raw) or raw < 1:
        raise PowerError(
            f"spec '{spec_path}': 'max_decomposition_cells' must be a positive "
            f"integer, got {raw!r}"
        )
    return raw


def _validate_max_ir_iterations(raw: Any, label: str) -> int | None:
    """Validate an IR-solve iteration cap (issue #11561): ``raw`` is the
    spec's ``max_ir_iterations`` or ``--max-ir-iterations``'s value and
    ``label`` names it in the error. ``None`` (nothing given) means the
    solver's own default; anything given must be a positive integer."""
    if raw is None:
        return None
    if not is_int(raw) or raw < 1:
        raise PowerError(f"{label} must be a positive integer, got {raw!r}")
    return raw


def _resolve_resistance_corner(deck: str | None, resistance_corner: str | None) -> str:
    """Validate ``--resistance-corner`` against ``--deck`` (issue #3400) and
    return the corner in force (``nominal`` unless one was given)."""
    if deck is None and resistance_corner is not None:
        raise PowerError(
            "--resistance-corner needs --deck: the corner selects which of "
            "a deck's published via resistances to use"
        )
    corner = resistance_corner if resistance_corner is not None else "nominal"
    if deck is not None:
        from .decks import RESISTANCE_CORNERS

        if corner not in RESISTANCE_CORNERS:
            raise PowerError(
                f"unknown resistance corner '{corner}' "
                f"(available: {', '.join(RESISTANCE_CORNERS)})"
            )
    return corner
