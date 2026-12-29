"""``cap_array`` ``connect="parallel"`` shared-plate bank (issue #3022).

Split out of :mod:`klayout_tools.gen` (file-size ratchet) when issue #8882
added the gf180mcuD separate-plate bank next to it; ``gen`` re-exports
:func:`_cap_parallel_layout`, so ``from klayout_tools.gen import
_cap_parallel_layout`` keeps working. Sibling of
:mod:`klayout_tools.gen_cap_stack` (the ``stack: 2`` level built on this
layout) and :mod:`klayout_tools.gen_cap_bank`.
"""

from __future__ import annotations

from typing import Any

from .gen_base import CONTACT_SIZE_UM, ENCLOSURE_MARGIN_UM
from .gen_layer_tables import (
    CAP_BOTTOM_PLATE_MARGIN_UM,
    CAP_PARALLEL_VIA_EDGE_INSET_UM,
    CAP_TOP_ESCAPE_CLEARANCE_UM,
)
from .gen_snap import _GRID_DBU_UM, _snap_square_box_um


def _cap_parallel_layout(
    plate_w_um: float,
    plate_h_um: float,
    unit: dict[str, Any],
    cells: list[dict[str, Any]],
    top_via_metal_min_w_um: float,
    top_via_min_w_um: float,
    bottom_plate_margin_min_um: float,
    top_via_pitch_um: float,
    top_escape_clearance_min_um: float = 0.0,
) -> dict[str, Any]:
    """Boxes (absolute ``cap_array`` coordinates, um) wiring ``cells`` into one
    two-terminal capacitor (issue #3022): a single bottom plate under every
    unit, each unit's own top plate carrying a grid of top-plate vias, and one
    top-plate-metal strap over all the via grids that also runs a stub north
    to a landing pad clear of the bottom plate -- the bank's one routable top
    terminal, the parallel analogue of :func:`_cap_unit_layout`'s escape pad.

    The via grid is ``top_via_pitch_um`` apart (``0.0`` = twice the drawn via
    side), inset :data:`CAP_PARALLEL_VIA_EDGE_INSET_UM` from the plate edge and
    centred on the plate, so every unit has the same grid and the strap is one
    rectangle over all of them.

    ``cells`` may be a single row or any ``sites`` grid (issue #11775). The
    bottom plate spans the grid's bounding box, vacant positions included, and
    the one strap rectangle spans every via grid, so no row or unit can be left
    open and the top metal has no notches between rows. It also crosses the
    gaps between units over the bottom plate, a small parasitic between the
    same two nets."""
    margin = max(CAP_BOTTOM_PLATE_MARGIN_UM, bottom_plate_margin_min_um)
    via_side = max(CONTACT_SIZE_UM, top_via_min_w_um)
    pad_side = max(via_side + 2 * ENCLOSURE_MARGIN_UM, top_via_metal_min_w_um)
    enc = (pad_side - via_side) / 2.0
    pitch = top_via_pitch_um if top_via_pitch_um > 0.0 else 2.0 * via_side
    room_x = plate_w_um - 2 * CAP_PARALLEL_VIA_EDGE_INSET_UM - via_side
    room_y = plate_h_um - 2 * CAP_PARALLEL_VIA_EDGE_INSET_UM - via_side
    nx = max(1, int(room_x / pitch + 1e-9) + 1)
    ny = max(1, int(room_y / pitch + 1e-9) + 1)

    centres = [
        (c["x0_um"] + unit["total_w_um"] / 2.0, c["y0_um"] + unit["total_h_um"] / 2.0)
        for c in cells
    ]
    bank_w = max(c["x0_um"] for c in cells) + unit["total_w_um"]
    bottom_h = max(c["y0_um"] for c in cells) + unit["total_h_um"]
    cy = bottom_h / 2.0
    half = via_side / 2.0
    vias: list[tuple[float, float, float, float]] = []
    top_plates: list[tuple[float, float, float, float]] = []
    for c, (ucx, ucy) in zip(cells, centres, strict=True):
        top_plates.append(
            (
                c["x0_um"] + margin,
                c["y0_um"] + margin,
                c["x0_um"] + margin + plate_w_um,
                c["y0_um"] + margin + plate_h_um,
            )
        )
        for ix in range(nx):
            for iy in range(ny):
                vx = ucx + (ix - (nx - 1) / 2.0) * pitch
                vy = ucy + (iy - (ny - 1) / 2.0) * pitch
                vias.append(_snap_square_box_um(vx, vy, half, _GRID_DBU_UM))
    xs, ys = zip(*centres, strict=True)
    grid_half_w = ((nx - 1) * pitch) / 2.0 + half + enc
    grid_half_h = ((ny - 1) * pitch) / 2.0 + half + enc
    strap = (
        min(xs) - grid_half_w,
        min(ys) - grid_half_h,
        max(xs) + grid_half_w,
        max(ys) + grid_half_h,
    )

    cxb = bank_w / 2.0
    pad_half = pad_side / 2.0
    escape_clearance = max(CAP_TOP_ESCAPE_CLEARANCE_UM, top_escape_clearance_min_um)
    escape_pad_cy = bottom_h + escape_clearance + pad_half
    escape_pad_box = _snap_square_box_um(cxb, escape_pad_cy, pad_half, _GRID_DBU_UM)
    escape_stub_box = (cxb - pad_half, strap[3], cxb + pad_half, escape_pad_box[1])

    return {
        "boxes_um": {
            "bottom_plate": [(0.0, 0.0, bank_w, bottom_h)],
            "top_plate": top_plates,
            "top_via": vias,
            "top_via_metal": [strap, escape_stub_box, escape_pad_box],
        },
        "total_w_um": bank_w,
        "total_h_um": bottom_h,
        "vias_per_unit": nx * ny,
        "top_via_pitch_um": pitch,
        "top_pad_w_um": pad_side,
        "bot_xy": (margin / 2.0, cy),
        "top_escape_xy": (cxb, escape_pad_cy),
    }
