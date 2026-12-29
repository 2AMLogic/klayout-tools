"""Per-cell facts read from the resolved standard-cell liberty, and the two
response figures built on them: static leakage (issue #1626) and the cells
``area_um2`` does not account for (issue #2635).

Moved out of ``synthesize.py`` under its file-size ratchet (issue #12001);
``synthesize.py`` re-exports every name.
"""

from __future__ import annotations

import re
from typing import NamedTuple

from .liberty_parse import LibertyParseError, parse_liberty_text

#: ``cell_leakage_power`` is the scalar attribute Liberty defines for a
#: cell's state-independent leakage figure -- what issue #1626 asks this
#: module to sum. Not every cell library populates it: some (verified live,
#: ``gf180mcu_fd_sc_mcu9t5v0``) report leakage only via per-input-state
#: ``leakage_power () { when : "..."; value : "..."; }`` groups instead, with
#: no way to reduce those to one number without assuming a state probability
#: this command has no vector data to supply -- exactly the same "no
#: activity factor available" gap the issue explicitly carves switching
#: power out for. :func:`_parse_liberty_cell_facts` therefore reads *only*
#: this scalar attribute and leaves a cell with no such entry absent from its
#: result, rather than guessing from the conditional groups.

#: The value of a library's ``leakage_power_unit`` attribute --
#: ``"1nW"`` (sky130_fd_sc_hd) / ``1uW`` (gf180mcu_fd_sc_mcu9t5v0, unquoted) --
#: the multiplier a bare ``cell_leakage_power`` number in this liberty is
#: expressed in. Verified live against both installed liberty families
#: (issue #1626).
_LEAKAGE_POWER_UNIT_RE = re.compile(
    r"^(?P<magnitude>[-+0-9.eE]+)\s*(?P<unit>[a-zA-Z]+)$"
)

#: Multiplier from one ``leakage_power_unit`` unit to nanowatts.
_LEAKAGE_UNIT_TO_NW: dict[str, float] = {
    "fw": 1e-6,
    "pw": 1e-3,
    "nw": 1.0,
    "uw": 1e3,
    "mw": 1e6,
    "w": 1e9,
}


def _leakage_unit_scale_to_nw(unit_text: str | None) -> float:
    """Multiplier turning a ``cell_leakage_power`` number expressed in the
    library's ``leakage_power_unit`` (``unit_text``, the attribute's value --
    see :data:`_LEAKAGE_POWER_UNIT_RE`) into nanowatts. Defaults to ``1.0``
    -- liberty's own ``1nW`` default is not assumed to apply, but a library
    declaring nothing is read as nanowatts -- when ``unit_text`` is absent or
    names a unit :data:`_LEAKAGE_UNIT_TO_NW` does not recognise. Never
    raises, matching ``synthesize._abc_supports_dont_use``'s own "never break a run
    over an optional/best-effort probe" posture.
    """
    if unit_text is None:
        return 1.0
    match = _LEAKAGE_POWER_UNIT_RE.match(unit_text.strip())
    if match is None:
        return 1.0
    try:
        magnitude = float(match.group("magnitude"))
    except ValueError:
        return 1.0
    per_unit_nw = _LEAKAGE_UNIT_TO_NW.get(match.group("unit").lower())
    if per_unit_nw is None:
        return 1.0
    return magnitude * per_unit_nw


class _LibertyCellFacts(NamedTuple):
    """Per-cell ``cell_leakage_power`` in nW, and the cells with a numeric ``area``."""

    leakage_by_cell: dict[str, float]
    cells_with_area: frozenset[str]


def _parse_liberty_cell_facts(liberty_text: str) -> _LibertyCellFacts | None:
    """Both :class:`_LibertyCellFacts` from one walk of ``liberty_text``'s named
    ``cell (...)`` groups: the scalar ``cell_leakage_power`` (nW, via the liberty's
    ``leakage_power_unit``; only that scalar -- see :data:`_LEAKAGE_POWER_UNIT_RE``)
    and the cells with a numeric ``area``. For duplicate blocks of one name (the
    ``restructure._parse_liberty_pins`` convention) the last valid leakage scalar wins,
    a later block without one keeps the earlier value, and any block with a numeric
    ``area`` establishes coverage. ``None`` for unparseable text or no named cell."""
    try:
        library = parse_liberty_text(liberty_text)
    except LibertyParseError:
        return None
    cells = [cell for cell in library.children("cell") if cell.args]
    if not cells:
        return None
    unit_scale = _leakage_unit_scale_to_nw(library.attributes.get("leakage_power_unit"))
    leakage_by_cell: dict[str, float] = {}
    cells_with_area: set[str] = set()
    for cell in cells:
        name = cell.args[0]
        try:
            float(cell.attributes.get("area", ""))
        except (TypeError, ValueError):
            pass
        else:
            cells_with_area.add(name)
        raw_value = cell.attributes.get("cell_leakage_power")
        if raw_value is None:
            continue
        try:
            value = float(raw_value)
        except ValueError:
            continue
        leakage_by_cell[name] = value * unit_scale
    return _LibertyCellFacts(leakage_by_cell, frozenset(cells_with_area))


def _read_liberty_cell_facts(
    liberty_path: str, instance_counts_by_type: dict[str, int]
) -> _LibertyCellFacts | None:
    """The report's one read of ``liberty_path`` (issue #8679), shared by
    :func:`_compute_leakage` and :func:`_cells_without_area`: the liberty already
    resolved for ``dfflibmap``/``abc -liberty``, no second fetch. ``None`` when the
    counts are empty (not opened; both callers report their own real zero/empty) or
    the file cannot be read or parsed; invalid UTF-8 raises ``UnicodeDecodeError``."""
    if not instance_counts_by_type:
        return None
    try:
        with open(liberty_path, encoding="utf-8") as handle:
            liberty_text = handle.read()
    except OSError:
        return None
    return _parse_liberty_cell_facts(liberty_text)


def _compute_leakage(
    cell_facts: _LibertyCellFacts | None, instance_counts_by_type: dict[str, int]
) -> tuple[float | None, dict[str, float] | None]:
    """``(leakage_power_nw, leakage_by_type_nw)`` for the response -- issue
    #1626: ``sum(cell_leakage_power[cell_type] * instance_count[cell_type])`` over
    the response's own ``instance_counts_by_type`` and ``cell_facts``
    (:func:`_read_liberty_cell_facts`). Static leakage only -- switching power needs
    an activity factor this command has no vectors to supply.

    ``(0.0, {})`` -- a real, not-fabricated zero, matching ``area_um2``'s own
    posture for a design with no relevant cells -- when ``instance_counts_by_type``
    is itself empty. ``(None, None)`` -- never a fabricated or partial number
    passed off as the whole design's leakage -- when the liberty cannot be read, or
    the design *does* instantiate cells but *none* of those types has a
    ``cell_leakage_power`` entry at all (see :data:`_LEAKAGE_POWER_UNIT_RE``). When
    *some* instantiated types are covered, the total sums exactly those, and
    ``leakage_by_type_nw`` names precisely which -- so a caller comparing its own
    keys against ``instance_counts_by_type`` gets a free check for a ``-dont_use``d
    or otherwise-unmapped cell type.
    """
    if not instance_counts_by_type:
        return 0.0, {}
    if cell_facts is None or not cell_facts.leakage_by_cell:
        return None, None

    leakage_by_type: dict[str, float] = {}
    total_nw = 0.0
    for cell_type, count in instance_counts_by_type.items():
        per_instance_nw = cell_facts.leakage_by_cell.get(cell_type)
        if per_instance_nw is None:
            continue
        leakage_by_type[cell_type] = per_instance_nw
        total_nw += per_instance_nw * count

    if not leakage_by_type:
        return None, None
    return total_nw, dict(sorted(leakage_by_type.items()))


def _cells_without_area(
    cell_facts: _LibertyCellFacts | None, instance_counts_by_type: dict[str, int]
) -> list[str] | None:
    """The response's ``cells_without_area`` field (issue #2635): every cell
    type this run instantiated for which the resolved standard-cell liberty
    reports no ``area``, sorted.

    This is what makes ``area_um2`` non-silent: ``stat -liberty`` sums only the
    areas the *one* liberty it was handed declares, so a blackboxed hard macro
    contributes exactly ``0`` with nothing in the response marking it -- a caller
    comparing ``area_um2`` against an area budget is then wrong by the macro's whole
    footprint. A non-empty list says precisely which instantiated types are
    unaccounted for.

    ``[]`` -- a real, not-fabricated empty answer -- when the design
    instantiates nothing at all, or when every instantiated type does have
    an area. ``None`` -- "not establishable", never a fabricated empty list
    -- when the liberty cannot be read or parsed (``cell_facts`` is
    ``None``), or has no ``cell (...)`` group at all (a liberty whose cells
    all lack ``area`` is *not* that case: its cells are parseable, so every
    instantiated type is reported missing), exactly the posture
    ``synthesize._liberty_cell_names`` takes for the same two cases.
    """
    if not instance_counts_by_type:
        return []
    if cell_facts is None:
        return None
    return sorted(
        cell_type
        for cell_type in instance_counts_by_type
        if cell_type not in cell_facts.cells_with_area
    )
