"""``cap_array``'s unit-capacitor geometry (issues #1117, #11782).

Split out of :mod:`klayout_tools.gen` (file-size ratchet) when issue #11782
added sg13g2's reference ``cmim`` top-contact array; ``gen`` re-exports
:func:`_cap_unit_layout`, so ``from klayout_tools.gen import
_cap_unit_layout`` keeps working. Sibling of
:mod:`klayout_tools.gen_cap_parallel`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, NamedTuple

from .gen_base import CONTACT_SIZE_UM, ENCLOSURE_MARGIN_UM
from .gen_layer_tables import CAP_BOTTOM_PLATE_MARGIN_UM, CAP_TOP_ESCAPE_CLEARANCE_UM
from .gen_snap import _GRID_DBU_UM, _snap_square_box_um

Box = tuple[float, float, float, float]


class CapTopContactArray(NamedTuple):
    """A family's multi-cut top-plate contact (um)."""

    cut_um: float  # side of each square top-plate via cut
    space_um: float  # cut-to-cut space, both axes
    mim_enclosure_um: float  # minimum top-plate edge allowance around the cuts
    metal_enclosure_um: float  # landing-metal enclosure of the outer cuts
    metal_space_um: float  # minimum landing-metal space between units
    grid_um: float  # drawing grid the array origin is floored onto


#: Families that draw the PDK PCell's own contact array instead of one cut.
#:
#: ``sg13g2``: IHP-Open-PDK v0.3.0's ``cmim`` PCell
#: (``sg13g2_pycell_lib/ihp/cmim_code.py``, ``generateVias``) with its
#: ``sg13g2_tech.json`` values ``TV1_a``, the PCell's ``cont_dist``,
#: ``Mim_d``, ``TV1_d``, ``TM1_b`` and ``grid``. Re-authored here as numbers
#: so it needs neither the PDK's Python nor its ``cni`` shim.
_PDK_CAP_TOP_CONTACT_ARRAY: dict[str, CapTopContactArray] = {
    "sg13g2": CapTopContactArray(
        cut_um=0.42,
        space_um=0.84,
        mim_enclosure_um=0.36,
        metal_enclosure_um=0.42,
        metal_space_um=1.64,
        grid_um=0.005,
    ),
}


def cap_top_contact_array(family: str) -> list[float]:
    """``family``'s :class:`CapTopContactArray` as a plain list (the shape a
    hidden PCell param can carry), or ``[]`` for a single-cut family."""
    return list(_PDK_CAP_TOP_CONTACT_ARRAY.get(family, ()))


def _min_plate_um(spec: CapTopContactArray) -> float:
    """The smallest plate side that holds one cut (sg13g2: 1.14um, ``MIM.a``)."""
    return round(spec.cut_um + 2 * spec.mim_enclosure_um, 6)


def cap_top_contact_warnings(
    family: str, plate_w_um: float, plate_h_um: float
) -> list[str]:
    """Say so when a plate is too small for the family's contact array and
    :func:`_cap_unit_layout` falls back to the single cut."""
    spec = _PDK_CAP_TOP_CONTACT_ARRAY.get(family)
    if spec is None or min(plate_w_um, plate_h_um) >= _min_plate_um(spec) - 1e-9:
        return []
    return [
        f"a unit plate side is below {_min_plate_um(spec)}um (the PDK's MIM.a "
        f"minimum), so the {spec.cut_um}um top-contact array cannot fit: drew "
        f"one {CONTACT_SIZE_UM}um top-plate cut instead, which is not a "
        "foundry-legal contact"
    ]


def _contact_axis(
    spec: CapTopContactArray, plate_um: float, margin_um: float, min_cover_um: float
) -> tuple[list[float], float, float] | None:
    """One axis of the contact array: ``(cut origins, cover lo, cover hi)``,
    or ``None`` when not even one cut fits.

    The cut count and the grid-floored centring offset are ``cmim_code.py``'s
    own. The landing metal encloses the outer cuts and is widened about their
    centre to ``min_cover_um`` when that enclosure is narrower (a single
    column or row)."""
    pitch = spec.cut_um + spec.space_um
    room = plate_um - 2 * spec.mim_enclosure_um + spec.space_um
    count = math.floor(room / pitch + 1e-9)
    if count < 1:
        return None
    span = count * pitch - spec.space_um
    offset = math.floor((plate_um - span) / 2.0 / spec.grid_um + 1e-6)
    first = margin_um + offset * spec.grid_um
    width = max(span + 2 * spec.metal_enclosure_um, min_cover_um)
    lo = first + span / 2.0 - width / 2.0
    return [first + i * pitch for i in range(count)], lo, lo + width


def _cap_unit_layout(
    plate_w_um: float,
    plate_h_um: float,
    top_via_metal_min_w_um: float = 0.0,
    top_via_min_w_um: float = 0.0,
    bottom_plate_margin_min_um: float = 0.0,
    top_escape_clearance_min_um: float = 0.0,
    top_contact_array: Sequence[float] = (),
) -> dict[str, Any]:
    """Draw one MiM capacitor with a top-plate mark over a larger bottom
    conductor, a top-plate via contact and a metal landing pad.

    Each geometry dimension uses the greater of its generic value and the
    family floor from :func:`_cap_geometry_min_um`. The bottom-plate margin
    encloses the mark (including gf180mcu's virtual bottom plate). The via
    metal encloses the actual via cut, even when the family widens that cut.

    ``top_contact_array`` (:func:`cap_top_contact_array`, issue #11782)
    replaces the single centred cut with a centred grid of cuts under one
    landing-metal rectangle. A plate too small for one such cut keeps the
    single cut. ``min_spacing_um`` is then the unit spacing that keeps
    neighbouring landing metal legally apart (``0.0`` without an array).

    A stub on the via metal runs north to a second pad. Its near edge clears
    the bottom conductor by at least :data:`CAP_TOP_ESCAPE_CLEARANCE_UM`.
    A ladder at ``top_escape_xy`` can descend past the plate. The centred
    ``top_xy`` is retained for reference only (issues #1494 and #8914).
    """
    margin = max(CAP_BOTTOM_PLATE_MARGIN_UM, bottom_plate_margin_min_um)
    bottom_w = plate_w_um + 2 * margin
    bottom_h = plate_h_um + 2 * margin
    cx, cy = bottom_w / 2.0, bottom_h / 2.0

    via_side = max(CONTACT_SIZE_UM, top_via_min_w_um)
    via_half = via_side / 2.0
    # The landing pad keeps its `ENCLOSURE_MARGIN_UM` clearance around
    # whatever via was actually drawn -- so a family whose via floor widened
    # the cut (gf180mcu's `Via4`) widens the pad with it, rather than
    # silently eating into the enclosure. Identical to the pre-#1555
    # expression on every family whose via is the generic `CONTACT_SIZE_UM`.
    pad_side = max(via_side + 2 * ENCLOSURE_MARGIN_UM, top_via_metal_min_w_um)
    pad_half = pad_side / 2.0
    top_via_boxes: list[Box] = [_snap_square_box_um(cx, cy, via_half, _GRID_DBU_UM)]
    cover_box = _snap_square_box_um(cx, cy, pad_half, _GRID_DBU_UM)
    escape_cx = cx

    spec = CapTopContactArray(*top_contact_array) if top_contact_array else None
    if spec is not None:
        x_axis = _contact_axis(spec, plate_w_um, margin, pad_side)
        y_axis = _contact_axis(spec, plate_h_um, margin, pad_side)
        if x_axis is not None and y_axis is not None:
            xs, x0, x1 = x_axis
            ys, y0, y1 = y_axis
            cut = spec.cut_um
            top_via_boxes = [(x, y, x + cut, y + cut) for y in ys for x in xs]
            cover_box = (x0, y0, x1, y1)
    min_spacing_um = 0.0
    if spec is not None:
        # Centre the escape on the snapped cover, not the plate: from a
        # half-dbu centre the stub rounds 1 dbu narrower than TM1.a.
        escape_cx = (cover_box[0] + cover_box[2]) / 2.0
        gap = spec.metal_space_um + (cover_box[2] - cover_box[0]) - bottom_w
        min_spacing_um = max(0.0, math.ceil(gap / spec.grid_um - 1e-6) * spec.grid_um)

    # Escape stub + landing pad (issue #1494): same layer as the cover box and
    # the single-cut pad's width (so it inherits that pad's own
    # family-specific minimum-width compliance, e.g. sg13g2's `TopMetal1`),
    # running straight north from the cover's top edge to a landing pad
    # entirely beyond `bottom_h` -- i.e. entirely outside the bottom plate's
    # own bounding box, not merely touching it.
    escape_clearance = max(CAP_TOP_ESCAPE_CLEARANCE_UM, top_escape_clearance_min_um)
    escape_pad_cy = bottom_h + escape_clearance + pad_half
    escape_pad_box = _snap_square_box_um(
        escape_cx, escape_pad_cy, pad_half, _GRID_DBU_UM
    )
    escape_stub_box = (
        escape_cx - pad_half,
        cover_box[3],
        escape_cx + pad_half,
        escape_pad_box[1],
    )

    boxes: dict[str, list[Box]] = {
        "bottom_plate": [(0.0, 0.0, bottom_w, bottom_h)],
        "top_plate": [(margin, margin, margin + plate_w_um, margin + plate_h_um)],
        "top_via": top_via_boxes,
        "top_via_metal": [cover_box, escape_stub_box, escape_pad_box],
    }
    return {
        "total_w_um": bottom_w,
        "total_h_um": bottom_h,
        "boxes_um": boxes,
        "min_spacing_um": min_spacing_um,
        # The landing-pad side actually used above -- read back by
        # `_cap_array_describe` for its `C<i>_TOP` port width instead of that
        # function recomputing the sizing rule, so the reported width can
        # never drift from the drawn pad as more per-family floors land
        # (issue #1555; the value is unchanged for sky130/sg13g2).
        "top_pad_w_um": pad_side,
        # Bottom-plate port: inset into the conductor's own left margin by
        # half of it (issue #8616: centred on the edge, a via-drop landing
        # pad half hangs outside the plate, which the PDK's wide-metal
        # spacing rule flags). Legacy top-plate centre: the via/landing-pad
        # centre -- the same point `top_via`/the original `top_via_metal`
        # pad are drawn at (issue #1494: unroutable, kept only for internal
        # reference). Escape top-plate port: past the bottom plate's bbox.
        "bot_xy": (margin / 2.0, cy),
        "top_xy": (cx, cy),
        "top_escape_xy": (escape_cx, escape_pad_cy),
    }
