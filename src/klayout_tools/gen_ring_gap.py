"""Ring openings judged as they are drawn: contact keep-outs and tap ports.

Split out of :mod:`klayout_tools.gen_ring_layout` (file-size ratchet).
"""

from __future__ import annotations

from typing import Any

from .gen_snap import _snap_cut_box_dbu


def _boxes_overlap(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> bool:
    """Whether two axis-aligned boxes overlap with non-zero area (a shared
    edge alone is not an overlap)."""
    eps = 1e-9
    return (
        min(a[2], b[2]) - max(a[0], b[0]) > eps
        and min(a[3], b[3]) - max(a[1], b[1]) > eps
    )


def _contacts_clear_of_gap(
    boxes_um: list[tuple[float, float, float, float]],
    gap: dict[str, Any],
    enclosure_um: float,
    dbu: float,
    mfg_grid_um: float,
    fixed_cut_um: float,
    offset_um: tuple[float, float] = (0.0, 0.0),
) -> list[tuple[float, float, float, float]]:
    """Keep contacts with enough tap enclosure at the drawn opening."""
    from .gen import _ring_grid_dbu, _shift_box, _snap_ring_box_um

    snapped_gap = _snap_ring_box_um(
        _shift_box(gap["box_um"], *offset_um), mfg_grid_um, dbu
    )
    left, bottom, right, top = (round(edge / dbu) for edge in snapped_gap)
    enclosure = round(enclosure_um / dbu)
    if gap["side"] in ("N", "S"):
        keepout = (left - enclosure, bottom, right + enclosure, top)
    else:
        keepout = (left, bottom - enclosure, right, top + enclosure)

    fixed_dbu = round(fixed_cut_um / dbu)
    grid_dbu = _ring_grid_dbu(mfg_grid_um, dbu)
    retained = []
    for box in boxes_um:
        x0, y0, x1, y1 = (round(edge / dbu) for edge in _shift_box(box, *offset_um))
        drawn_box = _snap_cut_box_dbu((x0, y0, x1, y1), fixed_dbu, grid_dbu)
        if not _boxes_overlap(drawn_box, keepout):
            retained.append(box)
    return retained


def _drop_covered_tap_port(info: dict[str, Any], mfg_grid_um: float) -> None:
    """Suppress a tap port if the placed, outward-snapped cut reaches it."""
    from .gen import _pcell_library, _shift_box, _snap_ring_box_um

    ring = info["ring"]
    if ring is None or ring["gap"] is None:
        return
    side = ring["gap"]["side"]
    port = ring["ports"].get(side)
    if port is None:
        return
    offset = info["ring_offset_um"]
    drawn = _snap_ring_box_um(
        _shift_box(ring["gap"]["box_um"], *offset),
        mfg_grid_um,
        _pcell_library().layout().dbu,
    )
    axis = 0 if side in ("N", "S") else 1
    along = port[axis] + offset[axis]
    if drawn[axis] - 1e-9 <= along <= drawn[axis + 2] + 1e-9:
        del ring["ports"][side]
