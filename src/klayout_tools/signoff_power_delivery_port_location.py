"""T1 item 11's location check: which edge-accessible GDS ports a cited
`klt lef-abstract` ``PIN`` reaches with its ``PORT`` geometry.

Split out of ``signoff_power_delivery.py`` (issue #10897) following the
precedent of ``signoff_power_delivery_substrate.py`` (#5346) and
``signoff_power_delivery_supply_pairing.py`` (#9563): the parent is an
oversized file the per-file size ratchet (``scripts/README.md``) does not
let grow. :func:`_ports_touching_lef_rects` moved here with its behaviour,
together with the extension that issue gives it: a pin matched to metal
with no exact rectangular decomposition (45-degree edges) is emitted as one
``PORT`` ``POLYGON`` and reported in the additive ``polygons_um`` field, and
that drawn outline -- not its bounding box, which covers metal that is not
there -- is what must reach the port.

Every name here is private, as in the parent; only
:func:`_ports_touching_lef_rects` is imported back.
"""

from __future__ import annotations

from typing import Any


def _rects_touch(a: list[float], b: dict[str, float]) -> bool:
    """Whether LEF rectangle ``a`` (``[x0, y0, x1, y1]``) and box ``b``
    (``{x0, y0, x1, y1}``) overlap or touch."""
    tol = 1e-6
    return not (
        a[2] < b["x0"] - tol
        or b["x1"] < a[0] - tol
        or a[3] < b["y0"] - tol
        or b["y1"] < a[1] - tol
    )


def _polygon_touches_rect(points: Any, rect: list[float]) -> bool:
    """Whether a LEF ``PORT`` ``POLYGON`` (``[[x, y], ...]``, macro-local
    micrometres) overlaps or touches rectangle ``rect``. The drawn outline is
    tested, not its bounding box: a non-rectilinear PORT whose bbox covers a
    port but whose metal does not reach it is not a location match. A point
    list that is not at least three numeric pairs is not geometry and does
    not touch."""
    try:
        outline_um = [(float(x), float(y)) for x, y in points]
    except (TypeError, ValueError):
        return False
    if len(outline_um) < 3:
        return False
    import klayout.db as kdb

    polygon = kdb.DPolygon([kdb.DPoint(x, y) for x, y in outline_um])
    return polygon.touches(kdb.DBox(*rect))


def _ports_touching_lef_rects(
    lef_pin: dict[str, Any], ports: list[dict[str, Any]], outline: dict[str, Any]
) -> list[dict[str, Any]]:
    """The ports some LEF ``PORT`` rectangle (``rects_um``) or polygon
    (``polygons_um``, issue #10897) -- macro-local, origin at the outline's
    lower-left -- overlaps or touches."""
    rects = [
        rect
        for rect in lef_pin.get("rects_um") or []
        if isinstance(rect, list) and len(rect) == 4
    ]
    polygons = [
        polygon
        for polygon in lef_pin.get("polygons_um") or []
        if isinstance(polygon, list)
    ]
    origin_x = outline.get("x0", 0.0)
    origin_y = outline.get("y0", 0.0)
    touching = []
    for port in ports:
        bbox = port.get("bbox_um") or {}
        local = {
            "x0": bbox.get("x0", 0.0) - origin_x,
            "y0": bbox.get("y0", 0.0) - origin_y,
            "x1": bbox.get("x1", 0.0) - origin_x,
            "y1": bbox.get("y1", 0.0) - origin_y,
        }
        local_rect = [local["x0"], local["y0"], local["x1"], local["y1"]]
        if any(_rects_touch(rect, local) for rect in rects) or any(
            _polygon_touches_rect(polygon, local_rect) for polygon in polygons
        ):
            touching.append(port)
    return touching
