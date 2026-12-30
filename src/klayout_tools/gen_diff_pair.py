"""``diff_pair`` layout (issue #5557).

Split out of ``gen.py`` (file-size ratchet), which re-exports the moved
name so ``from .gen import _diff_pair_layout`` keeps working -- the
``gen_snap.py`` pattern. ``gen``-side dependencies are imported lazily
inside function bodies so ``gen`` can import this module at top level
without an import cycle. The ``strap_splits`` geometry (in-cell met1/mcon
straps tying each device's splits into one port triple per device) lives
in :mod:`klayout_tools.gen_diff_pair_strap` -- see that module's
docstring for the track/lane plan and its DRC-safety argument.
"""

from __future__ import annotations

import math
from typing import Any

from .gen_diff_pair_strap import (
    _STRAP_GATE_PAD_GROWTH_UM,
    _STRAP_MARGIN_LEFT_UM,
    _STRAP_MARGIN_RIGHT_UM,
    _strap_layout_um,
    _strap_sd_channel_um,
)
from .gen_layer_tables import GUARD_RING_DEFAULT_WIDTH_UM

# Strapped pairs are supported on SKY130, whose poly.space.1 rule applies
# between the lower row's gate landing pad and the upper row's gate endcap.
_SKY130_POLY_SPACE_UM = 0.210


def _diff_pair_row_poly_space_um(family: str) -> float:
    """Poly2 spacing on GF180MCU (PL.3a)."""
    return 0.24 if family == "gf180mcu" else 0.0


def _min_row_pitch_um(
    unit: dict[str, Any],
    poly_space_um: float,
    poly_comp_space_um: float,
    grid_um: float,
) -> float:
    """Pitch that clears the facing Poly2 and COMP edges of adjacent rows."""
    poly = unit["boxes_um"]["poly"]
    active = unit["boxes_um"]["active"]
    poly_bottom = min(box[1] for box in poly)
    poly_top = max(box[3] for box in poly)
    active_bottom = min(box[1] for box in active)
    active_top = max(box[3] for box in active)
    pitch = max(
        poly_top - poly_bottom + poly_space_um,
        poly_top - active_bottom + poly_comp_space_um,
        active_top - poly_bottom + poly_comp_space_um,
    )
    if grid_um > 0.0:
        pitch = math.ceil(pitch / grid_um - 1e-9) * grid_um
    return pitch


def _diff_pair_layout(
    w_um: float,
    l_um: float,
    splits: int,
    add_guard_ring: bool,
    ring_gap_side: str = "",
    ring_gap_um: float = 0.0,
    ring_gap_offset_um: float = 0.0,
    ring_padding_um: float | None = None,
    row_spacing_um: float | None = None,
    gate_contact: bool = False,
    gate_pad_clearance_um: float = 0.0,
    contact_gate_offset_um: float = 0.0,
    bottom_endcap_um: float = 0.0,
    sd_implant_margin_um: float = 0.0,
    pitch_x_um: float = 0.0,
    top_endcap_um: float = 0.0,
    tap_reach_um: float = 0.0,
    strap_splits: bool = False,
    strap_grid_um: float = 0.0,
    dummy: int = 0,
    tap_pad_um: float = GUARD_RING_DEFAULT_WIDTH_UM,
    tap_poly_space_um: float = 0.0,
    row_poly_space_um: float = 0.0,
) -> dict[str, Any]:
    """Two matched devices (``"A"``/``"B"``), each split into ``splits``
    unit sub-instances, interleaved in a true common-centroid cross-quad
    checkerboard over a 2-row x ``splits``-col grid: ``label(row, col) = "A"
    if (row + col) is even else "B"`` -- for ``splits=2`` this is exactly the
    classic differential-pair "A B / B A" layout; it generalises the same
    way for any ``splits``, each column always holding one A and one B.

    Both rows place their unit device at the same ``x0_um = col *
    col_pitch``, so the two legs **share one x column per terminal** (issue
    #1495) -- separating the legs in x would shift one leg's x centroid and
    destroy exactly the gradient cancellation this layout exists to provide
    (and no uniform-pitch ordering exists for odd ``splits``: partitioning
    ``2 * splits`` positions into equal-x-centroid halves needs the sum
    ``splits * (2 * splits - 1)`` to be even, which fails for every odd
    ``splits``). The caller-facing caveat is documented in
    ``docs/cli/gen.md`` and surfaced in ``klt gen --list``.

    ``ring_padding_um``/``row_spacing_um`` (issue #484) are the ring-to-core
    padding and the device-row-to-device-row gap, both fixed at their
    present-day values by default. On GF180MCU, the pitch reserves the
    required Poly2-to-Poly2 and Poly2-to-COMP spacing between rows even when
    a smaller gap is requested. A caller that needs more room to route both
    matched devices' gate nets out of the block can grow either parameter.
    ``pitch_x_um`` (issue #5764) overrides the within-row column pitch
    (the room a ``gen-compose`` route needs between adjacent units); like
    ``mos_array``'s #3299 knob it is clamped up to the legal minimum and
    ``0.0`` (default) is a strict no-op, uniform so common-centroid holds.

    ``gate_contact`` (issue #492) and ``gate_pad_clearance_um`` (issue
    #1450) are forwarded to :func:`_mos_unit_layout`; both grow each unit's
    ``bbox_height_um``, so the row pitch and the auto-sized guard ring
    follow without further arithmetic here. ``contact_gate_offset_um``/
    ``bottom_endcap_um``/``sd_implant_margin_um`` (issue #1577) and
    ``tap_reach_um``/``tap_pad_um`` (issues #3648, #10166) behave as in
    ``mos_array`` -- see :func:`_mos_unit_layout`'s and
    :func:`_mos_array_layout`'s own docstrings.

    ``strap_splits`` (issue #5557) ties each device's sub-instances together
    in-cell on the family's second routing plane, shifts the checkerboard
    right by the trunk margin, and reports its geometry under ``"strap"``;
    see :mod:`klayout_tools.gen_diff_pair_strap` for the geometry and
    :func:`_strap_layout_um` for the box computation. Requires
    ``gate_contact`` (the gate strap lands on the gate pads' local metal);
    ``_diff_pair_validate`` enforces it, and
    ``_diff_pair_layer_params`` rejects every family but the verified one
    before any geometry is drawn. Below :data:`STRAP_MIN_W_UM` the four
    S/D tracks cannot sit inside the pads, so they ride a channel under
    each row's pads instead (issue #8610, :func:`_strap_sd_channel_um`):
    the checkerboard is lifted by the channel height and the row pitch
    grows by it, so the guard ring, tap pads and well box follow the grown
    core through the same arithmetic. ``strap_grid_um`` is the family's
    manufacturing grid for the strap tracks and the GF180MCU row pitch
    floor. The harness and report path supply the deck-resolved grid.

    ``dummy`` (issue #8609) flanks each of the two rows with ``dummy``
    extra unit devices on each side at the resolved column pitch -- the
    ``mos_array`` dummy-column convention. They are returned separately
    under ``"dummy_cells"`` (``row``/``col``/``x0_um``/``y0_um``, ``col``
    negative on the left and ``>= splits`` on the right) so only the active
    ``"cells"`` reach the checkerboard numbering and the strap. The active
    cells shift right by the left flank so the core box keeps its origin at
    ``(0, 0)``, and the core widens to enclose the flanks -- the guard ring,
    well, marker and tap-pad geometry all follow from the core box. Under
    ``strap_splits`` each side's extent is the larger of the dummy flank and
    the strap trunk margin: the met1 trunks may pass over a dummy's li1 pads
    (met1 only joins li1 through an mcon, and none lands on a dummy), so the
    dummies keep the column pitch. ``0`` (default) is a strict no-op.
    """

    from klayout_tools.gen import (
        CONTACT_SIZE_UM,
        ENCLOSURE_MARGIN_UM,
        GUARD_RING_DEFAULT_CONTACTS_PER_SIDE,
        GUARD_RING_DEFAULT_PADDING_UM,
        GUARD_RING_DEFAULT_WIDTH_UM,
        MIN_SAME_LAYER_SPACING_UM,
        _clamp_pitch_override,
        _mos_unit_layout,
        _optional_tap_pads,
        _ring_layout,
        _snap_offset_um,
        _tap_side_paddings,
    )

    if ring_padding_um is None:
        ring_padding_um = GUARD_RING_DEFAULT_PADDING_UM
    if row_spacing_um is None:
        row_spacing_um = MIN_SAME_LAYER_SPACING_UM
    gate_pad_growth_um = _STRAP_GATE_PAD_GROWTH_UM if strap_splits else 0.0
    unit = _mos_unit_layout(
        w_um,
        l_um,
        1,
        gate_contact,
        gate_pad_clearance_um=gate_pad_clearance_um,
        contact_gate_offset_um=contact_gate_offset_um,
        bottom_endcap_um=bottom_endcap_um,
        sd_implant_margin_um=sd_implant_margin_um,
        top_endcap_um=top_endcap_um,
        gate_pad_growth_um=gate_pad_growth_um,
    )
    min_col_pitch = unit["total_len_um"] + MIN_SAME_LAYER_SPACING_UM
    # The S/D channel (issue #8610) is 0.0 unless strapped and narrower than
    # STRAP_MIN_W_UM: it lifts the checkerboard and grows the row pitch by
    # the same amount, so row 1's channel lands in the inter-row band.
    sd_channel_um = _strap_sd_channel_um(w_um, strap_splits)
    row_pitch = unit["bbox_height_um"] + row_spacing_um + sd_channel_um
    col_pitch, pitch_x_clamped = _clamp_pitch_override(pitch_x_um, min_col_pitch)

    if strap_splits:
        poly = unit["boxes_um"]["poly"]
        poly_height_um = max(box[3] for box in poly) - min(box[1] for box in poly)
        row_pitch = max(row_pitch, poly_height_um + _SKY130_POLY_SPACE_UM)

    if row_poly_space_um > 0.0:
        row_pitch = max(
            row_pitch,
            _min_row_pitch_um(
                unit, row_poly_space_um, tap_poly_space_um, strap_grid_um
            ),
        )

    dummy_ext_um = dummy * col_pitch
    left_ext_um = max(dummy_ext_um, _STRAP_MARGIN_LEFT_UM if strap_splits else 0.0)
    right_ext_um = max(dummy_ext_um, _STRAP_MARGIN_RIGHT_UM if strap_splits else 0.0)

    counts = {"A": 0, "B": 0}
    cells = []
    strap_shift_um = left_ext_um
    dummy_cells = []
    dummy_cols = [*range(-dummy, 0), *range(splits, splits + dummy)]
    for row in range(2):
        row_y0_um = sd_channel_um + row * row_pitch
        for col in range(splits):
            label = "A" if (row + col) % 2 == 0 else "B"
            counts[label] += 1
            cells.append(
                {
                    "row": row,
                    "col": col,
                    "label": label,
                    "n": counts[label],
                    "x0_um": col * col_pitch + strap_shift_um,
                    "y0_um": row_y0_um,
                }
            )

        # Dummy ports are numbered row-major, left to right.
        for col in dummy_cols:
            dummy_cells.append(
                {
                    "row": row,
                    "col": col,
                    "x0_um": col * col_pitch + strap_shift_um,
                    "y0_um": row_y0_um,
                }
            )

    # True units' footprint at any pitch (#5764): the old shortcut only
    # equals this at the default pitch (`col_pitch == min_col_pitch`).
    core_w = (splits - 1) * col_pitch + unit["total_len_um"]
    core_h = cells[-1]["y0_um"] + unit["bbox_height_um"]
    core_w += left_ext_um + right_ext_um

    strap = None
    if strap_splits:
        pad_half_um = (CONTACT_SIZE_UM + 2 * ENCLOSURE_MARGIN_UM) / 2
        g_cy = unit["g_xy"][1]
        strap = _strap_layout_um(
            unit,
            cells,
            g_cy - pad_half_um - gate_pad_growth_um / 2,
            g_cy + pad_half_um + gate_pad_growth_um / 2,
            strap_grid_um,
            sd_channel_um,
            # The S/D stubs are the pads' own width (issue #8610).
            pad_half_um,
        )

    sides = _tap_side_paddings(
        unit, 0.0, core_h, ring_padding_um, tap_poly_space_um, cells + dummy_cells
    )

    ring = None
    ring_offset = (0.0, 0.0)
    if add_guard_ring:
        padding = ring_padding_um
        ring_w = GUARD_RING_DEFAULT_WIDTH_UM
        below, above = sides
        ring = _ring_layout(
            core_w + 2 * padding,
            core_h + above + below,
            ring_w,
            GUARD_RING_DEFAULT_CONTACTS_PER_SIDE,
            ring_gap_side,
            ring_gap_um,
            ring_gap_offset_um,
        )
        ring_offset = _snap_offset_um(-(ring_w + padding), -(ring_w + below))

    tap_pads = _optional_tap_pads(
        add_guard_ring,
        tap_reach_um,
        (0.0, 0.0, core_w, core_h),
        ring_padding_um,
        tap_pad_um,
        sides,
    )

    return {
        "unit": unit,
        "cells": cells,
        "dummy_cells": dummy_cells,
        "col_pitch_um": col_pitch,
        "min_col_pitch_um": min_col_pitch,
        "pitch_x_clamped": pitch_x_clamped,
        "row_pitch_um": row_pitch,
        "core_w_um": core_w,
        "core_h_um": core_h,
        "strap_sd_channel_um": sd_channel_um,
        "ring": ring,
        "ring_offset_um": ring_offset,
        "tap_pads": tap_pads,
        "strap": strap,
    }
