"""Declare the ring-geometry params the frame-shaped PCells share.

``guard_ring`` and ``well_island`` both draw a tap ring around an inner area
through :func:`~klayout_tools.gen_pcells._ring_shapes._draw_ring_shapes`, so
they declare the same nine geometry params in the same order (issue #8410).
Names, types, defaults and order are part of the ``klt gen --list`` JSON
contract; the two wording knobs reproduce each generator's existing
descriptions exactly. This lives beside ``_common_params.py`` rather than in
it so that module stays under the 500-line file-size limit.

The last three params -- the routing opening cut through the ring -- come
from :func:`declare_ring_gap_params`, which ``mos_array``, ``diff_pair``,
``bjt_array`` and ``esd_device`` also call directly (issue #8885).
"""

from __future__ import annotations

from typing import Any


def declare_ring_frame_params(
    pcell: Any, *, inner_area_adj: str, ring_noun: str
) -> None:
    """Declare the inner-area, ring-width, contact-count and ring-gap params.

    ``inner_area_adj`` describes the inner area (``"protected"`` for
    ``guard_ring``, ``"enclosed"`` for ``well_island``). ``ring_noun`` names
    the ring the gap is cut through (``"ring"`` / ``"tap ring"``).
    """
    pcell.param(
        "inner_width_um",
        pcell.TypeDouble,
        f"Width of the {inner_area_adj} inner area (um)",
        default=3.0,
    )
    pcell.param(
        "inner_height_um",
        pcell.TypeDouble,
        f"Height of the {inner_area_adj} inner area (um)",
        default=3.0,
    )
    pcell.param(
        "ring_width_um",
        pcell.TypeDouble,
        "Tap ring thickness (um)",
        default=0.42,
    )
    pcell.param(
        "contacts_per_side",
        pcell.TypeInt,
        "Tap contacts evenly spaced along each ring side -- applied "
        "uniformly to all four sides unless overridden per-axis by "
        "contacts_per_side_ns/contacts_per_side_ew",
        default=4,
    )
    pcell.param(
        "contacts_per_side_ns",
        pcell.TypeInt,
        "Tap contacts on the N/S (top/bottom) sides, spaced along "
        "inner_width_um -- 0 (default) inherits contacts_per_side",
        default=0,
    )
    pcell.param(
        "contacts_per_side_ew",
        pcell.TypeInt,
        "Tap contacts on the E/W (left/right) sides, spaced along "
        "inner_height_um -- 0 (default) inherits contacts_per_side",
        default=0,
    )
    declare_ring_gap_params(pcell, ring_noun=ring_noun, opening_noun="ring opening")


def declare_ring_gap_params(pcell: Any, *, ring_noun: str, opening_noun: str) -> None:
    """Declare the ``ring_gap_side``/``ring_gap_um``/``ring_gap_offset_um`` params.

    ``ring_noun`` names the ring the opening is cut through (``"guard ring"``,
    ``"collector ring"``, ``"tap ring"`` or ``"ring"``); ``opening_noun``
    names the opening itself in the length and offset descriptions
    (``"guard-ring opening"`` ... ``"ring opening"``).
    """
    pcell.param(
        "ring_gap_side",
        pcell.TypeString,
        f"Cut one routing opening through the {ring_noun} on this side: "
        "'' (default, closed ring), 'N', 'S', 'E' or 'W'",
        default="",
    )
    pcell.param(
        "ring_gap_um",
        pcell.TypeDouble,
        f"Length of the {opening_noun} along its side (um), when ring_gap_side is set",
        default=0.0,
    )
    pcell.param(
        "ring_gap_offset_um",
        pcell.TypeDouble,
        f"Shift of the {opening_noun} from its side's midpoint (um): "
        "+x on 'N'/'S', +y on 'E'/'W'",
        default=0.0,
    )
