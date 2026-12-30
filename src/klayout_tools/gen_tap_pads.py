"""The tap pads a ring-less ``mos_array``/``diff_pair`` draws on a family with a
tap-distance rule (issue #3648): their layout, their per-family side (issue
#10166) and the ``TAP_PAD<k>`` ports reported for them.

Split out of :mod:`klayout_tools.gen` and :mod:`klayout_tools.gen_describe`
(file-size ratchet); both re-export the names they hosted, so
``gen._tap_pad_layout`` and the describe paths' imports keep working -- the
:mod:`klayout_tools.gen_snap` pattern. This module imports nothing from
``gen``.

It also holds gf180mcu's family-resolved ``PL.5a`` clearances (issue #12046),
here as a leaf both the layer-params and describe paths can import.
"""

from __future__ import annotations

import math
from typing import Any

from .gen_base import CONTACT_SIZE_UM
from .gen_layer_tables import GUARD_RING_DEFAULT_WIDTH_UM
from .gen_snap import _GRID_DBU_UM, _snap_square_box_um

#: Side (um) of the square tap pads, per PDK family. A family absent here
#: keeps :data:`GUARD_RING_DEFAULT_WIDTH_UM` -- the ring band's width, which
#: the pads borrowed until issue #10166 -- so no geometry moves elsewhere.
#:
#: ``gf180mcu`` only: 0.45um, the smallest 0.005um-grid square at or above the
#: native ``gf180mcu.drc`` runset's ``DF.9`` minimum COMP area
#: (``comp.not(otp_mk).with_area(nil, 0.2025.um)``, DRM 7.5; 0.45 * 0.45 ==
#: 0.2025, and the deck flags "less than", so exactly the threshold passes --
#: ``tests/test_gen_tap_pads_native.py`` pins both). The ring band's 0.42um is
#: 0.1764um2, one ``DF.9`` marker per pad on every ring-less ``mos_array``/
#: ``diff_pair``; the curated deck does not transcribe ``DF.9``, so only the
#: PDK's own deck reports it.
_PDK_TAP_PAD_UM: dict[str, float] = {"gf180mcu": 0.45}


def _tap_pad_um(family: str) -> float:
    """Return ``family``'s tap-pad side (see :data:`_PDK_TAP_PAD_UM`), or
    :data:`GUARD_RING_DEFAULT_WIDTH_UM` for a family that declares none."""
    return _PDK_TAP_PAD_UM.get(family, GUARD_RING_DEFAULT_WIDTH_UM)


#: Least field-Poly2 to ring or tap-pad COMP space (um), per family: gf180mcu's
#: ``PL.5a_MV`` (issue #12046; applied with or without ``Dualgate``).
_PDK_TAP_POLY_SPACE_UM: dict[str, float] = {"gf180mcu": 0.3}
#: ``esd_device``'s gate pad stand-off from its diffusion, so the pad is not
#: field Poly2 abutting ``Comp`` (``PL.5a``, issue #12046).
_PDK_ESD_GATE_PAD_CLEARANCE_UM: dict[str, float] = {"gf180mcu": 0.35}


def _ring_clearance_params(family: str) -> dict[str, float]:
    """``mos_array``/``diff_pair``'s family-resolved ``PL.5a`` clearance; 0.0 is
    none."""
    return {"tap_poly_space_um": _PDK_TAP_POLY_SPACE_UM.get(family, 0.0)}


def _esd_clearance_params(family: str) -> dict[str, float]:
    """``esd_device``'s: the ring clearance plus its gate pad stand-off."""
    return {
        **_ring_clearance_params(family),
        "gate_pad_clearance_um": _PDK_ESD_GATE_PAD_CLEARANCE_UM.get(family, 0.0),
    }


def _tap_side_paddings(
    unit: dict[str, Any],
    box_y0: float,
    box_y1: float,
    padding_um: float,
    poly_space_um: float,
    cells: list[dict[str, Any]] | None = None,
) -> tuple[float, float]:
    """``(below, above)``: how far under ``box_y0`` and over ``box_y1`` the
    ring or tap pads start. Each is ``padding_um``, or more where the Poly2 of
    ``cells`` (copies of ``unit``; one at y = 0 if ``None``) would be closer
    than ``poly_space_um``; a widened side lands outward on the pads' 0.01um
    grid."""
    if poly_space_um <= 0.0:
        return padding_um, padding_um
    ys = [y for box in unit["boxes_um"]["poly"] for y in (box[1], box[3])]
    y0s = [c["y0_um"] for c in cells] if cells else [0.0]
    low = min(y0s) + min(ys) - poly_space_um
    high = max(y0s) + max(ys) + poly_space_um
    return (
        max(padding_um, box_y0 - math.floor(low / 0.01 + 1e-6) * 0.01),
        max(padding_um, math.ceil(high / 0.01 - 1e-6) * 0.01 - box_y1),
    )


def _tap_pad_layout(
    inner_box_um: tuple[float, float, float, float],
    pad_um: float,
    reach_um: float,
) -> dict[str, Any]:
    """Tap pads for a family with a tap-distance rule (issue #3648), placed in
    the band :func:`_ring_layout` would draw around ``inner_box_um`` -- so each
    pad sits exactly where a ring segment is already DRC-clean against the
    enclosed devices -- but as separate ``pad_um``-square pads with one contact
    each, leaving the band open for routing.

    The bottom and top sides carry ``ceil(width / reach_um) + 1`` pads evenly
    spread *including both ends*, so the pads sit over the footprint's corners
    rather than its side midpoints, where a routing stub leaves the block
    (a poly stub crossing a pad's tap ``Comp`` would draw a parasitic gate).
    The left and right sides carry only the interior pads their height needs
    (none up to ``reach_um``). Every point of the footprint is then within
    about ``reach_um / 2`` along its side of a pad; a device deeper than
    ``sqrt(reach_um**2 - (reach_um / 2)**2)`` from every side is out of reach
    (the same limit the ring has). Pad origins are snapped to 0.01um so the
    pad, its contact and its implant all stay on the 0.005um grid.

    Returns ``{"pads": [{"box_um", "contact_um"}, ...], "outer_box_um"}``;
    ``outer_box_um`` is the box a ring would span (what a pfet well encloses).
    """
    x0, y0, x1, y1 = inner_box_um
    contact_half = CONTACT_SIZE_UM / 2.0
    grid_um = 0.01

    def _snap(v: float) -> float:
        return round(v / grid_um) * grid_um

    def _stops(lo: float, hi: float) -> list[float]:
        n = max(1, math.ceil((hi - lo) / reach_um - 1e-9))
        return [lo + i * (hi - lo) / n for i in range(n + 1)]

    origins: list[tuple[float, float]] = []
    for cx in _stops(x0, x1):
        px = _snap(cx - pad_um / 2.0)
        origins.append((px, _snap(y0 - pad_um)))  # bottom
        origins.append((px, _snap(y1)))  # top
    for cy in _stops(y0, y1)[1:-1]:
        py = _snap(cy - pad_um / 2.0)
        origins.append((_snap(x0 - pad_um), py))  # left
        origins.append((_snap(x1), py))  # right

    pads = []
    for ox, oy in origins:
        cx, cy = ox + pad_um / 2.0, oy + pad_um / 2.0
        pads.append(
            {
                "box_um": (ox, oy, ox + pad_um, oy + pad_um),
                "contact_um": _snap_square_box_um(cx, cy, contact_half, _GRID_DBU_UM),
            }
        )
    return {
        "pads": pads,
        "outer_box_um": (x0 - pad_um, y0 - pad_um, x1 + pad_um, y1 + pad_um),
    }


def _optional_tap_pads(
    add_guard_ring: bool,
    tap_reach_um: float,
    inner_box_um: tuple[float, float, float, float],
    padding_um: float,
    pad_um: float = GUARD_RING_DEFAULT_WIDTH_UM,
    sides_um: tuple[float, float] | None = None,
) -> dict[str, Any] | None:
    """:func:`_tap_pad_layout` of ``pad_um``-square pads around ``inner_box_um``
    grown by ``padding_um`` (the box a ring would enclose), or ``None`` when a
    ring is drawn or ``tap_reach_um`` is ``0.0`` -- see ``_mos_array_layout``.
    ``sides_um``, when given, is the ``(below, above)`` growth that replaces
    ``padding_um`` there, as the ring's does (:func:`_tap_side_paddings`)."""
    if add_guard_ring or tap_reach_um <= 0.0:
        return None
    x0, y0, x1, y1 = inner_box_um
    below, above = sides_um or (padding_um, padding_um)
    return _tap_pad_layout(
        (x0 - padding_um, y0 - below, x1 + padding_um, y1 + above),
        pad_um,
        tap_reach_um,
    )


def _tap_pad_ports(
    tap_pads: dict[str, Any] | None, layer: dict[str, Any]
) -> list[dict[str, Any]]:
    """Reported ``TAP_PAD<k>`` ports for the contacted tap pads a ring-less
    gf180mcu ``mos_array``/``diff_pair`` draws (issue #4143), in drawn order.

    Like ring tap ports they carry ``net: null``; ``x_um``/``y_um`` is the pad
    centre, ``width_um`` its side and ``direction_deg`` the outward normal of
    the footprint side it sits on. Empty when no pads are drawn."""
    if tap_pads is None:
        return []
    ox0, oy0, ox1, oy1 = tap_pads["outer_box_um"]
    tol = 0.02  # pad origins are snapped to 0.01um
    ports = []
    for k, pad in enumerate(tap_pads["pads"]):
        x0, y0, x1, y1 = pad["box_um"]
        if abs(y0 - oy0) <= tol:
            direction = 270
        elif abs(y1 - oy1) <= tol:
            direction = 90
        elif abs(x0 - ox0) <= tol:
            direction = 180
        else:
            direction = 0
        ports.append(
            {
                "name": f"TAP_PAD{k}",
                "net": None,
                "layer": layer,
                "x_um": (x0 + x1) / 2.0,
                "y_um": (y0 + y1) / 2.0,
                "width_um": x1 - x0,
                "direction_deg": direction,
            }
        )
    return ports
