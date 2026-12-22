"""What ``res_array`` reports about its dimensions: grid rounding (issue
#9066) and a length, width or spacing below a deck minimum (issues #4203,
#10214, #10273).

``gen._insert_boxes`` rounds each of a box's edges to the layout dbu
independently, after the unit's placement offset is added, so a ``length_um``
that is not a whole number of dbu is rounded per unit: a series chain then
misses an off-grid total, and units placed in different columns need not draw
the same length. The geometry is unchanged (distributing the remainder over
the units was rejected as a separate matter); the report states what was
drawn instead -- ``drc_hints.length_drawn`` and a ``warnings[]`` entry naming
the numbers.

:func:`_res_array_rounding` gathers it for
:func:`~klayout_tools.gen_describe._res_array_describe`: ``snapped_to_grid``,
the ``length_drawn`` record, and the rounded-to-grid warnings. Split out of
:mod:`klayout_tools.gen_describe` while landing the issue so the new report
fits the per-file size ratchet (the ``gen_res_serpentine`` pattern).

The ``warnings[]`` advisors below are the same kind of report for a
dimension the deck will not accept but the generator draws as asked:
:func:`_res_short_length_warnings` (issue #4203) for a ``length_um`` below the
deck's minimum mask width, :func:`_res_hres_width_warnings` (issue
#10214) for a gf180mcu high-sheet ``width_um`` below the native ``HRES.2``
Poly2 resistor width, and :func:`_res_hres_space_warnings` (issue #10273) for
high-sheet bars drawn closer than the native ``HRES.3`` space
(:func:`_res_hres_warnings` returns both ``HRES`` reports);
:func:`_res_min_length_floor_um` is the floor
``_res_array_snap_length`` enforces. The first two moved here from
:mod:`klayout_tools.gen_describe` while landing issue #10214. This module
imports nothing from ``gen`` or ``gen_describe`` at import time.
"""

from __future__ import annotations

from itertools import pairwise
from typing import Any

from .gen_layer_params import _DEFAULT_RES_FLAVOR, _deck_min_width_um
from .gen_res_head import (
    _GF180MCU_HRES_POLY_WIDTH_UM,
    _res_body_masks,
    _res_flavor_head_implant_layers,
)
from .gen_res_sab import _res_sab_geometry_um
from .gen_snap import _grid_snapped

#: ``HRES.3``: the minimum space between Poly2 resistors the native gf180mcu
#: deck checks on the high-sheet bodies it selected; reported, never enforced
#: (:func:`_res_hres_space_warnings`).
_GF180MCU_HRES_POLY_SPACE_UM = 0.4


def _res_array_drawn_lengths_dbu(info: dict[str, Any], dbu: float) -> list[int]:
    """Body-segment length (integer dbu) each matched unit of a laid-out
    ``res_array`` draws, one entry per ``info["cells"]`` entry in ``R<i>``
    order.

    :func:`klayout_tools.gen._insert_boxes` rounds each of a box's four edges
    to the dbu grid independently, *after* the unit's placement offset is
    added (``int(round((x + ox_um) / dbu))``); the same expression is applied
    here to the body-segment marker box, so the result is what the stream
    holds. A ``length_um`` that is not a whole number of dbu is rounded per
    unit that way, and since a unit's two body edges land on the grid where
    its own column offset puts them, units in different columns can draw
    different lengths (``length_um=35.7125`` on a 0.001um grid draws 35.712um
    in some columns and 35.713um in others at a 0.6um spacing; since the
    column pitch is rounded up onto the grid, issue #9076, a 0.5um spacing
    draws every unit 35.712um). Dummy units
    are not listed: they are outside ``num``."""
    mx0, _, mx1, _ = info["unit"]["boxes_um"]["marker"][0]

    def _edge(value_um: float) -> int:
        return int(round(value_um / dbu))

    return [_edge(mx1 + c["x0_um"]) - _edge(mx0 + c["x0_um"]) for c in info["cells"]]


def _res_array_length_drawn(
    params: dict[str, Any], info: dict[str, Any], dbu: float
) -> dict[str, Any] | None:
    """The ``drc_hints.length_drawn`` record of a ``res_array`` whose
    ``length_um`` is not a whole multiple of the layout dbu, or ``None`` when
    it is: nothing is rounded, so nothing is reported.

    ``requested_um`` is the length the drawer was given -- after the #4666
    snap, which has already rewritten ``params["length_um"]``. ``drawn_um`` is
    the body length every matched unit draws; when the units do not all draw
    the same length (:func:`_res_array_drawn_lengths_dbu`) it is replaced by
    ``drawn_units_um``, one entry per unit in ``R<i>`` order. For a series
    chain the requested and drawn totals are added, the drawn total being the
    exact sum of the units' drawn lengths."""
    requested_um = params["length_um"]
    if not _grid_snapped(dbu, requested_um):
        return None
    lengths_dbu = _res_array_drawn_lengths_dbu(info, dbu)
    drawn_um = [round(length * dbu, 9) for length in lengths_dbu]
    record: dict[str, Any] = {"requested_um": requested_um}
    if len(set(drawn_um)) == 1:
        record["drawn_um"] = drawn_um[0]
    else:
        record["drawn_units_um"] = drawn_um
    record["grid_um"] = dbu
    if params.get("series", False):
        record["requested_total_um"] = round(params["num"] * requested_um, 9)
        record["drawn_total_um"] = round(sum(lengths_dbu) * dbu, 9)
    return record


def _res_array_length_drawn_warning(record: dict[str, Any], num: int) -> str:
    """The ``warnings[]`` entry naming what :func:`_res_array_length_drawn`
    recorded. It takes the place of ``res_array``'s generic rounded-to-grid
    warning, which said neither by how much the length was rounded nor what
    a series chain totals."""
    from .gen_describe import _fmt_um

    requested = _fmt_um(record["requested_um"])
    if "drawn_um" in record:
        drawn = (
            f"each of the {num} unit bodies is drawn "
            if num > 1
            else "the unit body is drawn "
        ) + f"{_fmt_um(record['drawn_um'])} long"
    else:
        units = record["drawn_units_um"]
        drawn = (
            f"the {num} unit bodies are drawn {_fmt_um(min(units))} to "
            f"{_fmt_um(max(units))} long, depending on where each unit's column "
            "placement rounds (drc_hints.length_drawn.drawn_units_um lists them "
            "per unit)"
        )
    message = (
        f"generator 'res_array': params.length_um={requested} is not a multiple "
        f"of the {_fmt_um(record['grid_um'])} layout grid (dbu) -- {drawn}"
    )
    if "drawn_total_um" in record:
        message += (
            f", so the series chain of {num} totals "
            f"{_fmt_um(record['drawn_total_um'])} against the requested "
            f"{_fmt_um(record['requested_total_um'])} ({num} x {requested})"
        )
    return message + (
        "; compare the schematic against drc_hints.length_drawn or request a "
        "length_um that is a multiple of the layout grid"
    )


def _res_array_rounding(
    params: dict[str, Any],
    info: dict[str, Any],
    dbu: float,
    spacing_snapped: bool,
    effective_spacing_um: float,
) -> tuple[bool, dict[str, Any] | None, list[str]]:
    """``(snapped_to_grid, length_drawn, warnings)`` of a laid-out
    ``res_array``: whether any requested dimension was rounded to the dbu
    grid, the ``drc_hints.length_drawn`` record (``None`` when the length is
    on it), and the ``warnings[]`` entries stating the rounding.

    ``effective_spacing_um`` is the intra-array spacing as drawn and
    ``spacing_snapped`` whether it was widened past the request. The generic
    rounded-to-grid entry is emitted for a widened spacing or an off-grid
    width or spacing; an off-grid length gets the entry naming what
    ``length_drawn`` recorded instead.

    The column pitch is rounded up onto the dbu (issue #9076), so an off-grid
    ``length_um`` over an on-grid ``spacing_um`` widens the drawn gap by a
    fraction of a dbu: ``0.5um`` becomes ``0.5005um`` for ``35.7125``. That
    widening is the length's own rounding, which ``length_drawn`` already
    states, so it is no second rounded dimension and adds no generic entry
    (``drc_hints.notes`` still names the widened gap)."""
    length_drawn = _res_array_length_drawn(params, info, dbu)
    gap_follows_length = length_drawn is not None and not _grid_snapped(
        dbu, params["spacing_um"]
    )
    other_snapped = (spacing_snapped and not gap_follows_length) or _grid_snapped(
        dbu,
        params["width_um"],
        *(() if gap_follows_length else (effective_spacing_um,)),
    )
    warnings = (
        ["one or more dimensions were rounded to the technology grid"]
        if other_snapped
        else []
    )
    if length_drawn is not None:
        warnings.append(_res_array_length_drawn_warning(length_drawn, params["num"]))
    return other_snapped or length_drawn is not None, length_drawn, warnings


def _res_min_length_floor_um(
    family: str, params: dict[str, Any]
) -> tuple[str, float] | None:
    """``(rule id, um)`` of the largest deck minimum mask width among the
    body-sized masks (:func:`_res_body_masks`; whole-unit masks do not track
    ``length_um``) of a poly ``res_array``'s flavour (issue #4203), or ``None``
    where no salicide block is drawn (:func:`_res_sab_geometry_um`) or the deck
    declares no such rule. The minimum is read from the deck rule, never restated."""
    flavor = params.get("flavor", _DEFAULT_RES_FLAVOR)
    if _res_sab_geometry_um(family, flavor) == (0.0, 0.0):
        return None
    worst: tuple[str, float] | None = None
    for pair in _res_body_masks(family, flavor):
        rule = _deck_min_width_um(family, pair)
        if rule is not None and (worst is None or rule[1] > worst[1]):
            worst = rule
    return worst


def _res_short_length_warnings(family: str, params: dict[str, Any]) -> list[str]:
    """Advisory ``warnings[]`` entry when a poly ``res_array``'s ``length_um``
    is below the deck's minimum width of a body-sized mask (issue #4203).

    The SAB and the implant masks of the flavour span the resistor body
    segment, whose length is exactly ``length_um``, so a shorter length draws a
    mask narrower than the deck's ``*.width.*`` minimum."""
    worst = _res_min_length_floor_um(family, params)
    if worst is None or params["length_um"] >= worst[1]:
        return []
    from .gen_describe import _fmt_um

    return [
        f"generator 'res_array': params.length_um={_fmt_um(params['length_um'])} "
        f"is below the '{family}' deck's {worst[0]} minimum mask width "
        f"({_fmt_um(worst[1])}) -- the body-length SAB/implant mask will be "
        "drawn narrower than that rule and expect a width DRC finding"
    ]


def _res_hres_width_warnings(family: str, params: dict[str, Any]) -> list[str]:
    """Advisory ``warnings[]`` entry when a poly ``res_array``'s ``width_um`` is
    below the native gf180mcu ``HRES.2`` Poly2 resistor width (issue #10214).

    A high-sheet flavour's contacted-head Pplus is what makes the PDK's own
    deck select the body, so from then on every unit narrower than 1um is
    reported by ``klt drc --engine klayout``. The width is a primary requested
    dimension and is drawn as asked; a flavour without the head implant is
    never selected and gets no entry."""
    flavor = params.get("flavor", _DEFAULT_RES_FLAVOR)
    if params["width_um"] >= _GF180MCU_HRES_POLY_WIDTH_UM:
        return []
    if not _res_flavor_head_implant_layers(family, flavor):
        return []
    from .gen_describe import _fmt_um

    return [
        f"generator 'res_array': params.width_um={_fmt_um(params['width_um'])} is "
        f"below the native HRES.2 minimum Poly2 resistor width of "
        f"{_fmt_um(_GF180MCU_HRES_POLY_WIDTH_UM)} for flavor '{flavor}' on PDK "
        f"family '{family}' -- every unit is drawn as requested and reported by "
        "the PDK's own deck (klt drc --engine klayout)"
    ]


def _res_array_poly_gaps_dbu(info: dict[str, Any], dbu: float) -> list[int]:
    """Drawn space (integer dbu) between each pair of same-row neighbouring
    unit poly bars of a laid-out ``res_array``, dummy units included.

    The edges are rounded as :func:`klayout_tools.gen._insert_boxes` rounds
    them (see :func:`_res_array_drawn_lengths_dbu`), so each entry is the gap
    the stream holds. A unit alone in its row contributes nothing. Rows are
    not compared with each other: the row pitch keeps
    :data:`~klayout_tools.gen_base.MIN_SAME_LAYER_SPACING_UM` between them
    whatever ``spacing_um`` is."""
    boxes = info["unit"]["boxes_um"]["poly"]
    left_um = min(box[0] for box in boxes)
    right_um = max(box[2] for box in boxes)
    rows: dict[float, list[float]] = {}
    for cell in info["cells"] + info["dummy_cells"]:
        rows.setdefault(cell["y0_um"], []).append(cell["x0_um"])
    return [
        int(round((left_um + x1) / dbu)) - int(round((right_um + x0) / dbu))
        for origins in rows.values()
        for x0, x1 in pairwise(sorted(origins))
    ]


def _res_hres_space_warnings(
    family: str, params: dict[str, Any], info: dict[str, Any], dbu: float
) -> list[str]:
    """Advisory ``warnings[]`` entry when a poly ``res_array`` draws
    neighbouring bars closer than the native gf180mcu ``HRES.3`` Poly2
    resistor space (issue #10273).

    The deck checks the space between the bodies its selector picked, so only
    a flavour with the contacted-head implant is concerned, and only a gap
    that is drawn (:func:`_res_array_poly_gaps_dbu`): a ``spacing_um`` the
    grid widened to the minimum is clean. Abutting bars (``spacing_um: 0``)
    are one polygon with no space left to check, so they get no entry either.
    ``spacing_um`` is drawn as asked."""
    flavor = params.get("flavor", _DEFAULT_RES_FLAVOR)
    if not _res_flavor_head_implant_layers(family, flavor):
        return []
    limit_dbu = int(round(_GF180MCU_HRES_POLY_SPACE_UM / dbu))
    close = [g for g in _res_array_poly_gaps_dbu(info, dbu) if 0 < g < limit_dbu]
    if not close:
        return []
    from .gen_describe import _fmt_um

    return [
        f"generator 'res_array': params.spacing_um={_fmt_um(params['spacing_um'])} "
        f"draws neighbouring Poly2 bars {_fmt_um(round(min(close) * dbu, 9))} "
        f"apart, below the native HRES.3 minimum space between Poly2 resistors "
        f"of {_fmt_um(_GF180MCU_HRES_POLY_SPACE_UM)} for flavor '{flavor}' on PDK "
        f"family '{family}' -- the array is drawn as requested and the PDK's own "
        f"deck (klt drc --engine klayout) reports every such gap ({len(close)} "
        "drawn)"
    ]


def _res_hres_warnings(
    family: str, params: dict[str, Any], info: dict[str, Any], dbu: float
) -> list[str]:
    """Every native-``HRES`` advisory of a laid-out poly ``res_array``:
    :func:`_res_hres_width_warnings`, then :func:`_res_hres_space_warnings`."""
    return _res_hres_width_warnings(family, params) + _res_hres_space_warnings(
        family, params, info, dbu
    )
