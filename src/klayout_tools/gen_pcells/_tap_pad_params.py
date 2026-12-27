"""Declare the hidden ``tap_pad_um`` param the two tap-pad PCells share.

``mos_array`` and ``diff_pair`` both draw
:func:`~klayout_tools.gen_tap_pads._tap_pad_layout`'s pads when no guard
ring is drawn on a family with a tap-distance rule (issue #3648), so both
carry the harness-resolved side of those pads (issue #10166). This lives
beside ``_common_params.py`` so that module stays under the 500-line
file-size limit.
"""

from __future__ import annotations

from typing import Any


def declare_tap_pad_param(pcell: Any, default_pad_um: float) -> None:
    """Declare ``tap_pad_um``; the default is the ring band's width, passed in
    like :func:`~klayout_tools.gen_pcells._common_params.declare_ring_well_margin`
    so this module never imports ``gen`` at scope."""
    pcell.param(
        "tap_pad_um",
        pcell.TypeDouble,
        "Harness-resolved side (um) of the square tap pads drawn when "
        "add_guard_ring is false on a family with a tap-distance rule "
        "(see _PDK_TAP_PAD_UM)",
        default=default_pad_um,
        hidden=True,
    )
