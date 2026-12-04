"""``cap_array``'s separate-plate parallel MiM bank on gf180mcuD (issue #8882).

A gf180mcu MiM capacitor is a ``FuseTop`` top plate over a ``Metal4`` bottom
plate, both landed on ``Metal5`` through ``Via4``. The shared-plate bank of
:func:`~klayout_tools.gen_cap_parallel._cap_parallel_layout` (sky130) does not
carry over to that stack: the DRM caps one connected MiM bottom plate at
10,000um^2 (MIMTM.8b / MIMTM.11) and forbids ``Via3`` on it (MIMTM.10), so a
bank of 40 x 40um units can neither share one ``Metal4`` plate nor land it
from below. A gf180mcuD bank therefore keeps one ``Metal4`` plate per unit and
ties the units on ``Metal5``:

- ``C_TOP``: a strap over each ``FuseTop`` plate and its ``Via4`` grid,
  extended north across the plate's exposed ``Metal4`` ring into a trunk in
  the corridor above its row.
- ``C_BOT``: a tab in each plate's south ring -- the ``Metal4`` between the
  ``FuseTop`` edge and the plate edge -- carrying one ``Via4`` and dropping
  into a trunk in the corridor below its row.

The two networks never cross. Every ``C_TOP`` trunk runs west to the ``C_TOP``
landing pad, through a west bus when the bank has several rows; every
``C_BOT`` trunk runs east to the ``C_BOT`` landing pad, through an east bus.
Trunks and buses stay in the corridors between site rows and outside the site
columns, so a vacant site's unit footprint -- the ``Metal4`` plate a unit
would occupy there -- carries no bank geometry and is reported in the
response's ``navigable_regions``.

``sites`` place units on a grid: site ``[column, row]`` puts its unit origin
at ``(column - min_column) * pitch_x`` / ``(row - min_row) * pitch_y`` with
one pitch per axis, ``unit plate extent + effective spacing`` -- the same
``max(spacing_um, family floor)`` the row layout uses. Without ``sites`` the
bank is one row of ``num`` units.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .gen_base import ENCLOSURE_MARGIN_UM, GenError
from .gen_layer_tables import (
    _PDK_CAP_GEOMETRY_MIN_UM,
    _PDK_CAP_PARALLEL_UNIT_RANGE_UM,
    CAP_BOTTOM_PLATE_MARGIN_UM,
    CAP_PARALLEL_VIA_EDGE_INSET_UM,
)
from .gen_snap import _GRID_DBU_UM, _snap_square_box_um

Box = tuple[float, float, float, float]

#: PDK variants ``cap_array``'s ``connect="parallel"`` separate-plate bank is
#: verified on (``klt drc --deck gf180mcu`` clean and every unit extracted
#: across the same two nets, see ``tests/test_gen_cap_bank.py``), mapped to
#: the geometry the bank derives from the variant's curated deck
#: (``klayout_tools.decks.gf180mcu``):
#:
#: - ``cap_bank_metal_min_w_um`` 0.28um -- ``metal5.width.1`` (DRM 7.13
#:   "Mn.1"), the landing metal of both terminals;
#: - ``cap_bank_metal_space_um`` 0.28um -- ``metal5.space.1`` ("Mn.2a"), the
#:   clearance kept between the two ``Metal5`` networks;
#: - ``cap_bank_plate_enclose_via_um`` 0.40um -- ``mim.enclosing.via4.1``
#:   (DRM 10.4.2 "MIMTM.2"), the ``Metal4`` enclosure every ``Via4`` on a
#:   virtual bottom plate needs;
#: - ``cap_bank_plate_max_area_um2`` 10,000um^2 -- MIMTM.8b / MIMTM.11, the
#:   largest allowed connected MiM bottom plate. Not in the curated deck: a
#:   unit whose plate would exceed it is rejected instead.
#:
#: Keyed by the resolved variant rather than the family because only
#: gf180mcuD was verified; ``stack=2`` has no bank at all (sky130 only).
_CAP_BANK_VARIANTS: dict[str, dict[str, float]] = {
    "gf180mcuD": {
        "cap_bank_metal_min_w_um": 0.28,
        "cap_bank_metal_space_um": 0.28,
        "cap_bank_plate_enclose_via_um": 0.40,
        "cap_bank_plate_max_area_um2": 10_000.0,
    },
}

#: The :data:`_CAP_BANK_VARIANTS` keys that are also hidden PCell params
#: (:func:`declare_cap_bank_params`), so the layout floors reach
#: :func:`cap_bank_layout` through the PCell like every other family floor.
_CAP_BANK_PCELL_KEYS = (
    "cap_bank_metal_min_w_um",
    "cap_bank_metal_space_um",
    "cap_bank_plate_enclose_via_um",
)

#: Grid (um) trunk widths are floored to, so halving a corridor never leaves
#: a wire edge off gf180mcu's 0.005um manufacturing grid.
_BANK_GRID_UM = 0.01

#: How far (um) the bottom-contact ``Via4`` sits past the plate's minimum
#: enclosure -- headroom over ``mim.enclosing.via4.1``, not a rule.
_BANK_VIA_EDGE_MARGIN_UM = 0.04

#: Extra ``Metal5`` clearance (um) between a ``C_BOT`` tab and the ``C_TOP``
#: strap over the same plate, beyond ``cap_bank_metal_space_um``.
_BANK_STRAP_GAP_MARGIN_UM = 0.02

#: Extra ``Metal5`` clearance (um) between a bus and the nearest unit plate,
#: beyond ``cap_bank_metal_space_um``.
_BANK_BUS_GAP_MARGIN_UM = 0.02

#: Widest (um) a corridor trunk or boundary bus is drawn. The rest of a wide
#: ``spacing_um`` stays open for the caller.
_BANK_TRUNK_MAX_W_UM = 2.0

#: Side (um) of each terminal landing pad; a bus wider than this widens it.
_BANK_PORT_PAD_MIN_UM = 1.0

_BOX_KEYS = (
    "bottom_plate",
    "top_plate",
    "top_via",
    "top_via_metal",
    "bottom_via",
    "bottom_via_metal",
)


def cap_bank_geometry(variant: str, stack: int) -> dict[str, float] | None:
    """The separate-plate bank's geometry floors for PDK ``variant`` drawn at
    ``stack`` (see :data:`_CAP_BANK_VARIANTS`), or ``None`` when that
    combination has no verified bank."""
    if stack != 1:
        return None
    return _CAP_BANK_VARIANTS.get(variant)


def cap_bank_pcell_params(geometry: dict[str, float] | None) -> dict[str, Any]:
    """Hidden PCell values for a bank with ``geometry`` (``None`` draws no
    bank: every floor resolves to its inactive default)."""
    return {
        "cap_bank_present": geometry is not None,
        **{key: (geometry or {}).get(key, 0.0) for key in _CAP_BANK_PCELL_KEYS},
    }


def cap_array_cells(
    num: int, pitch_x: float, pitch_y: float, sites: list[Any], gridded: bool
) -> list[dict[str, Any]]:
    """Unit origins for ``num`` units on a ``pitch_x`` / ``pitch_y`` grid.

    Without ``sites`` and with ``gridded`` false: the single row every
    ``cap_array`` layout has always drawn, unchanged. Otherwise one unit per
    ``[column, row]`` -- ``sites`` as validated, or the row's own
    ``(i, 0)`` -- shifted so the lowest column and row sit at the origin,
    each cell also carrying its normalized ``col`` / ``row``."""
    if not sites and not gridded:
        return [{"idx": i, "x0_um": i * pitch_x, "y0_um": 0.0} for i in range(num)]
    grid_sites = sites or [(i, 0) for i in range(num)]
    min_col = min(col for col, _ in grid_sites)
    min_row = min(row for _, row in grid_sites)
    return [
        {
            "idx": i,
            "x0_um": (col - min_col) * pitch_x,
            "y0_um": (row - min_row) * pitch_y,
            "col": col - min_col,
            "row": row - min_row,
        }
        for i, (col, row) in enumerate(grid_sites)
    ]


@dataclass(frozen=True)
class _BankDims:
    """Everything :func:`cap_bank_layout` derives from one unit and the bank
    floors; lengths in um, ``grid`` is the ``(nx, ny)`` top-via count."""

    margin: float
    plate_w: float
    plate_h: float
    unit_w: float
    unit_h: float
    via_inset: float
    tab_depth: float
    tab_w: float
    trunk_w: float
    bus_gap: float
    pad: float
    grid: tuple[int, int]
    via_pitch: float


def _bank_via_grid(
    plate_w: float, plate_h: float, via_side: float, pitch: float
) -> tuple[int, int]:
    """``(nx, ny)`` top-contact vias per unit: the plate less the edge inset,
    filled at ``pitch``, at least one row and column."""
    counts = []
    for side in (plate_w, plate_h):
        room = side - 2 * CAP_PARALLEL_VIA_EDGE_INSET_UM - via_side
        counts.append(max(1, int(room / pitch + 1e-9) + 1))
    return counts[0], counts[1]


def _bank_dims(
    unit: dict[str, Any],
    spacing_um: float,
    via_side: float,
    top_via_pitch_um: float,
    geometry: dict[str, float],
) -> _BankDims:
    plate = unit["boxes_um"]["top_plate"][0]
    margin, plate_w, plate_h = plate[0], plate[2] - plate[0], plate[3] - plate[1]
    min_w = geometry["cap_bank_metal_min_w_um"]
    space = geometry["cap_bank_metal_space_um"]
    via_inset = geometry["cap_bank_plate_enclose_via_um"] + _BANK_VIA_EDGE_MARGIN_UM
    tab_depth = margin - space - _BANK_STRAP_GAP_MARGIN_UM
    if via_inset + via_side > min(tab_depth, margin):
        raise GenError(
            "generator 'cap_array': the bottom plate's "
            f"{margin}um ring around FuseTop cannot host a {via_side}um "
            f"contact via {via_inset}um in from the plate edge -- the "
            "separate-plate bank is not drawable at these floors"
        )
    half_corridor = (
        math.floor(((spacing_um - space) / 2.0) / _BANK_GRID_UM) * _BANK_GRID_UM
    )
    if half_corridor < min_w:
        raise GenError(
            "generator 'cap_array': params.spacing_um="
            f"{spacing_um} leaves less than {min_w}um for each trunk between "
            "two site rows"
        )
    via_pitch = top_via_pitch_um if top_via_pitch_um > 0.0 else 2.0 * via_side
    return _BankDims(
        margin=margin,
        plate_w=plate_w,
        plate_h=plate_h,
        unit_w=unit["total_w_um"],
        unit_h=unit["total_h_um"],
        via_inset=via_inset,
        tab_depth=tab_depth,
        tab_w=max(min_w, via_side + 2 * ENCLOSURE_MARGIN_UM),
        trunk_w=min(half_corridor, _BANK_TRUNK_MAX_W_UM),
        bus_gap=space + _BANK_BUS_GAP_MARGIN_UM,
        pad=max(_BANK_PORT_PAD_MIN_UM, min(half_corridor, _BANK_TRUNK_MAX_W_UM)),
        grid=_bank_via_grid(plate_w, plate_h, via_side, via_pitch),
        via_pitch=via_pitch,
    )


def _snap_um(value: float) -> float:
    """``value`` rounded to the drawing grid, free of float noise."""
    return round(round(value / _GRID_DBU_UM) * _GRID_DBU_UM, 6)


def _bank_unit_boxes(
    cell: dict[str, Any], dims: _BankDims, via_side: float
) -> dict[str, list[Box]]:
    """One unit's plates, both ``Via4`` sets and both ``Metal5`` pieces, in
    absolute coordinates: the ``C_TOP`` strap covers the ``FuseTop`` plate
    and the whole exposed ring north of it; the ``C_BOT`` tab sits in the
    south ring with its ``Via4`` centred ``via_inset`` up from the plate
    edge."""
    x0, y0 = cell["x0_um"], cell["y0_um"]
    cx, cy = x0 + dims.unit_w / 2.0, y0 + dims.margin + dims.plate_h / 2.0
    half = via_side / 2.0
    nx, ny = dims.grid
    top_via = [
        _snap_square_box_um(
            cx + (ix - (nx - 1) / 2.0) * dims.via_pitch,
            cy + (iy - (ny - 1) / 2.0) * dims.via_pitch,
            half,
            _GRID_DBU_UM,
        )
        for ix in range(nx)
        for iy in range(ny)
    ]
    tab_x = x0 + dims.margin
    return {
        "bottom_plate": [(x0, y0, x0 + dims.unit_w, y0 + dims.unit_h)],
        "top_plate": [
            (
                tab_x,
                y0 + dims.margin,
                tab_x + dims.plate_w,
                y0 + dims.margin + dims.plate_h,
            )
        ],
        "top_via": top_via,
        "top_via_metal": [(x0, y0 + dims.margin, x0 + dims.unit_w, y0 + dims.unit_h)],
        "bottom_via": [
            _snap_square_box_um(
                tab_x + dims.tab_w / 2.0, y0 + dims.via_inset + half, half, _GRID_DBU_UM
            )
        ],
        "bottom_via_metal": [(tab_x, y0, tab_x + dims.tab_w, y0 + dims.tab_depth)],
    }


def _bank_rows(cells: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """The bank's cells grouped by site row, rows south to north and each row
    west to east."""
    rows: dict[int, list[dict[str, Any]]] = {}
    for cell in cells:
        rows.setdefault(cell["row"], []).append(cell)
    return [sorted(rows[row], key=lambda c: c["x0_um"]) for row in sorted(rows)]


def _bank_vacant_sites(
    cells: list[dict[str, Any]], pitch_x: float, pitch_y: float, dims: _BankDims
) -> list[Box]:
    """Unit footprints of the sites inside the site grid that no unit
    occupies, west to east within each row and rows south to north."""
    occupied = {(c["col"], c["row"]) for c in cells}
    vacant = []
    for row in range(max(r for _, r in occupied) + 1):
        for col in range(max(c for c, _ in occupied) + 1):
            if (col, row) not in occupied:
                vacant.append(
                    (
                        round(col * pitch_x, 6),
                        round(row * pitch_y, 6),
                        round(col * pitch_x + dims.unit_w, 6),
                        round(row * pitch_y + dims.unit_h, 6),
                    )
                )
    return vacant


def cap_bank_layout(
    unit: dict[str, Any],
    cells: list[dict[str, Any]],
    spacing_um: float,
    top_via_pitch_um: float,
    via_side: float,
    geometry: dict[str, float],
) -> dict[str, Any]:
    """Boxes (absolute ``cap_array`` coordinates, um) and terminals of the
    separate-plate bank: ``unit`` is :func:`~klayout_tools.gen._cap_unit_layout`'s
    result, ``cells`` come from :func:`cap_array_cells`, ``spacing_um`` is the
    effective inter-unit spacing and ``geometry`` the variant's
    :data:`_CAP_BANK_VARIANTS` entry.

    ``boxes_um`` holds ``bottom_plate`` (one ``Metal4`` plate per unit),
    ``top_plate`` (each ``FuseTop``), ``top_via`` / ``top_via_metal`` (the
    ``C_TOP`` network) and ``bottom_via`` / ``bottom_via_metal`` (the ``C_BOT``
    network). ``bot_xy`` / ``top_escape_xy`` are the landing-pad centres and
    ``navigable_regions_um`` the unit footprint of every vacant site.
    """
    dims = _bank_dims(unit, spacing_um, via_side, top_via_pitch_um, geometry)
    boxes: dict[str, list[Box]] = {key: [] for key in _BOX_KEYS}
    row_edges = []
    for row in _bank_rows(cells):
        for cell in row:
            for key, cell_boxes in _bank_unit_boxes(cell, dims, via_side).items():
                boxes[key].extend(cell_boxes)
        y0 = row[0]["y0_um"]
        row_edges.append(
            (
                y0,
                min(c["x0_um"] for c in row) + dims.margin,
                max(c["x0_um"] for c in row) + dims.unit_w,
            )
        )
    x_max = max(c["x0_um"] for c in cells) + dims.unit_w
    half_trunk = dims.trunk_w / 2.0
    west_end = -(dims.bus_gap + half_trunk)
    east_end = x_max + dims.bus_gap + half_trunk
    for y0, x_tabs, x_east in row_edges:
        boxes["top_via_metal"].append(
            (west_end, y0 + dims.unit_h, x_east, y0 + dims.unit_h + dims.trunk_w)
        )
        boxes["bottom_via_metal"].append((x_tabs, y0 - dims.trunk_w, east_end, y0))
    top_centre = (
        _snap_um(west_end),
        _snap_um(row_edges[-1][0] + dims.unit_h + dims.pad / 2.0),
    )
    bot_centre = (_snap_um(east_end), _snap_um(row_edges[0][0] - dims.pad / 2.0))
    top_pad = _snap_square_box_um(*top_centre, dims.pad / 2.0, _GRID_DBU_UM)
    bot_pad = _snap_square_box_um(*bot_centre, dims.pad / 2.0, _GRID_DBU_UM)
    boxes["top_via_metal"].append(top_pad)
    boxes["bottom_via_metal"].append(bot_pad)
    if len(row_edges) > 1:
        boxes["top_via_metal"].append(
            (
                west_end - half_trunk,
                row_edges[0][0] + dims.unit_h,
                west_end + half_trunk,
                row_edges[-1][0] + dims.unit_h + dims.trunk_w,
            )
        )
        boxes["bottom_via_metal"].append(
            (
                east_end - half_trunk,
                row_edges[0][0] - dims.trunk_w,
                east_end + half_trunk,
                row_edges[-1][0],
            )
        )
    return {
        "boxes_um": boxes,
        "vias_per_unit": dims.grid[0] * dims.grid[1],
        "top_via_pitch_um": dims.via_pitch,
        "bot_xy": bot_centre,
        "top_escape_xy": top_centre,
        "bot_pad_w_um": dims.pad,
        "top_pad_w_um": dims.pad,
        "navigable_regions_um": _bank_vacant_sites(
            cells, dims.unit_w + spacing_um, dims.unit_h + spacing_um, dims
        ),
    }


def _check_cap_bank_unit(
    family: str, params: dict[str, Any], bank: dict[str, float]
) -> None:
    """Reject a separate-plate bank unit whose bottom plate -- ``FuseTop``
    plus the family's virtual-bottom-plate margin -- would exceed the
    variant's limit on one connected MiM bottom plate (DRM MIMTM.8b /
    MIMTM.11, ``cap_bank_plate_max_area_um2``). The rule is not in the
    curated deck, so nothing downstream would catch it."""
    floors = _PDK_CAP_GEOMETRY_MIN_UM.get(family, {})
    margin = max(
        CAP_BOTTOM_PLATE_MARGIN_UM,
        floors.get("cap_bottom_plate_margin_min_um", 0.0),
    )
    plate_w = params["plate_w_um"] + 2 * margin
    plate_h = params["plate_h_um"] + 2 * margin
    limit = bank["cap_bank_plate_max_area_um2"]
    if plate_w * plate_h > limit:
        raise GenError(
            "generator 'cap_array': params.plate_w_um="
            f"{params['plate_w_um']}/plate_h_um={params['plate_h_um']} draw a "
            f"{plate_w * plate_h:.0f}um2 MiM bottom plate, over the "
            f"{limit:g}um2 allowed on one connected plate -- use smaller units"
        )


def _check_cap_parallel_supported(
    variant: str, family: str, params: dict[str, Any]
) -> None:
    """Reject ``connect="parallel"`` on a PDK it is not verified on, or a
    unit plate side outside the family's characterised range (issue #3022).
    A no-op for ``connect="independent"``.

    Two verified stacks (issue #8882): sky130's shared bottom plate, and
    gf180mcuD's separate-plate bank, whose own limit is the per-unit
    ``Metal4`` plate area rather than a characterised side range."""
    if params.get("connect", "independent") != "parallel":
        return
    bank = cap_bank_geometry(variant, params.get("stack", 1))
    if bank is not None:
        _check_cap_bank_unit(family, params, bank)
        return
    if params.get("sites"):
        raise GenError(
            "generator 'cap_array': params.sites is only supported on the "
            "gf180mcuD separate-plate bank (connect='parallel', stack=1), "
            f"not on PDK variant '{variant}'"
        )
    unit_range = _PDK_CAP_PARALLEL_UNIT_RANGE_UM.get(family)
    if unit_range is None:
        raise GenError(
            "generator 'cap_array': params.connect='parallel' is only verified "
            "on sky130 and on PDK variant gf180mcuD, not on PDK variant "
            f"'{variant}'"
        )
    lo, hi = unit_range
    for name in ("plate_w_um", "plate_h_um"):
        if not lo <= params[name] <= hi:
            raise GenError(
                f"generator 'cap_array': params.{name} must be within the "
                f"{family} MiM characterised unit range {lo}-{hi}um for "
                f"connect='parallel' (got {params[name]})"
            )
