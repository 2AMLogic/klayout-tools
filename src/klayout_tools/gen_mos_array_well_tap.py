"""``mos_array``'s well-tie tap pad: its margins and its placement.

Split out of ``gen.py`` (file-size ratchet, issue #12103).
"""

from __future__ import annotations

from typing import Any

from .gen_base import (
    CONTACT_SIZE_UM,
    ENCLOSURE_MARGIN_UM,
    MIN_SAME_LAYER_SPACING_UM,
    WELL_ENCLOSURE_MARGIN_UM,
)

#: Margin (um) the well keeps around a ``mos_array`` well-tie tap pad
#: (:func:`_mos_array_well_tap_layout`) -- exceeds sg13cmos5l's
#: ``nwell.enclosing.nactiv.1`` (NW.e, 0.24um), which the generic
#: :data:`WELL_ENCLOSURE_MARGIN_UM` does not clear (issue #3573).
WELL_TAP_ENCLOSURE_MARGIN_UM = 0.25

#: Minimum gap (um) between the devices' source/drain implant and the
#: ``mos_array`` well-tie pad's ``nSD``: sg13cmos5l's ``pSD.d1`` (0.03um).
WELL_TAP_IMPLANT_CLEARANCE_UM = 0.03

#: Minimum gap (um) between a widened ``voltage_flavor`` marker and a tie pad
#: it does not enclose: sg13cmos5l's ``TGO.b`` (ThickGateOx to outside Activ).
WELL_TAP_MARK_CLEARANCE_UM = 0.27


def _mos_array_well_tap_layout(
    min_y0_um: float,
    max_x1_um: float,
    sd_implant_margin_um: float = 0.0,
    mark_margin_um: float = 0.0,
) -> dict[str, Any]:
    """Well-tie tap pad for ``mos_array``'s ``flavor='pfet'`` well, on a PDK
    family whose curated deck derives a well tie from an implant-covered
    ``"active"`` shape inside the well rather than a distinct tap mask (issue
    #1473 -- see the ``"well_tap_implant"`` role in :data:`PDK_ROLE_LAYERS`,
    e.g. ``sg13cmos5l``'s ``nSD``/``EXTRACTION_DECK.tap_nplus``).

    One pad ties the *entire* shared well: :func:`_mos_array_layout`'s own
    ``well_box_um`` already merges every unit device's well enclosure into a
    single shape, and the curated deck's own tie derivation
    (``tap_nplus_region & active & nwell``) connects that single ``nwell``
    conductor -- and therefore every PMOS body terminal sitting in it -- to
    whatever this one pad's contact/metal reach. So this is drawn once per
    array, never once per unit device, mirroring the "one net biases the
    whole tub" fact the derivation itself relies on.

    Placed :data:`MIN_SAME_LAYER_SPACING_UM` clear of the right edge
    (``max_x1_um``) of the array's own active bounding box, bottom-aligned
    with it (``min_y0_um``) -- the same box :func:`_mos_array_layout` margins
    into ``well_box_um`` -- on the
    *same* shared ``"active"`` role every unit device's own source/drain
    diffusion uses -- comfortably inside a curated deck's own same-layer
    spacing floor (e.g. sg13cmos5l's ``activ.space.1``, 0.21um), so the
    differently-implanted tap pad never collides with a real unit device's
    diffusion under DRC.

    ``sd_implant_margin_um`` (issue #12103) widens that gap when the devices'
    own implant would otherwise come within
    :data:`WELL_TAP_IMPLANT_CLEARANCE_UM` of the pad. ``mark_margin_um``
    widens it too when a ``voltage_flavor`` marker grown past the default
    margin would end within :data:`WELL_TAP_MARK_CLEARANCE_UM` of the pad
    without enclosing it."""
    contact_region_um = CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM
    gap_um = max(
        MIN_SAME_LAYER_SPACING_UM,
        sd_implant_margin_um + WELL_TAP_IMPLANT_CLEARANCE_UM,
    )
    if WELL_ENCLOSURE_MARGIN_UM < mark_margin_um < gap_um + contact_region_um:
        gap_um = max(gap_um, mark_margin_um + WELL_TAP_MARK_CLEARANCE_UM)
    x0 = max_x1_um + gap_um
    y0 = min_y0_um
    x1 = x0 + contact_region_um
    y1 = y0 + contact_region_um
    contact_half = CONTACT_SIZE_UM / 2.0
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0
    return {
        "active": (x0, y0, x1, y1),
        "contact": (
            cx - contact_half,
            cy - contact_half,
            cx + contact_half,
            cy + contact_half,
        ),
        "metal": (x0, y0, x1, y1),
        "width_um": contact_region_um,
        "xy": (cx, cy),
    }
