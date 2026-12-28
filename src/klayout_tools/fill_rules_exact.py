"""Exact clearances and areas for ``klt fill --rules`` beside sloped edges.

KLayout's booleans snap the point where a sloped edge is cut to a whole
database unit, and ``Polygon.area`` drops half a square unit. A rectangle can
so be taken as clear although it crosses the drawing (which rectangle depends
on the others tested with it), and a window as emptier than it is. Both are
decided here in integer and rational arithmetic. Rectilinear geometry is
exact in KLayout and is left to it. Headless invariant: only ``klayout.db`` is
used.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from typing import Any

from .fill_rules_enclosure import _HIGHEST, _LOWEST, _breaks
from .fill_rules_union import ExactUnion


def clear_of(
    kdb: Any,
    polygons: Sequence[Any],
    margin: int,
    tiles: list[Any],
    *,
    solid: bool = True,
) -> list[Any]:
    """``tiles`` that no edge of ``polygons`` comes closer to than ``margin``
    database units (with no margin: none runs through), in the order given.
    With ``solid``, a tile inside one of the polygons is dropped too."""
    if not polygons or not tiles:
        return tiles
    edges = kdb.Shapes()
    for polygon in polygons:
        for edge in polygon.each_edge():
            edges.insert(edge)
    squared = Fraction(margin * margin)

    def apart(tile: Any) -> bool:
        near = kdb.Box(
            max(tile.left - margin, _LOWEST),
            max(tile.bottom - margin, _LOWEST),
            min(tile.right + margin, _HIGHEST),
            min(tile.top + margin, _HIGHEST),
        )
        return not any(
            _breaks(
                (shape.edge.x1, shape.edge.y1, shape.edge.x2, shape.edge.y2),
                tile,
                squared,
            )
            for shape in edges.each_touching(kdb.Shapes.SEdges, near)
        )

    kept = [tile for tile in tiles if apart(tile)]
    if not solid:
        return kept
    # With no edge through it, a tile is inside exactly when its centre is.
    held = set(ExactUnion(kdb, polygons).holding_centres(kept))
    return [tile for tile in kept if tile not in held]


def twice_area(region: Any) -> int:
    """Twice the area of ``region``: whole, where the area itself may not be."""
    return sum(polygon.area2() for polygon in region.each_merged())


def covered_areas(kdb: Any, region: Any, windows: Sequence[Any]) -> list[float]:
    """``region``'s area inside each of ``windows`` (each a ``Region``), in
    dbu^2. A sloped shape is cut at a rectilinear window's sides exactly; a
    sloped window (a sloped boundary) is left to KLayout."""
    rectilinear = kdb.Region()
    sloped = kdb.Shapes()
    for polygon in region.each_merged():
        if polygon.is_rectilinear():
            rectilinear.insert(polygon)
        else:
            sloped.insert(polygon)
    out = []
    for window in windows:
        total: int | Fraction = twice_area(rectilinear & window)
        if not sloped.is_empty() and not window.is_empty():
            near = [
                shape.polygon
                for shape in sloped.each_touching(kdb.Shapes.SAll, window.bbox())
            ]
            if all(part.is_rectilinear() for part in window.each_merged()):
                boxes = [
                    part.bbox()
                    for part in window.decompose_trapezoids_to_region().each()
                ]
                total += sum(_twice_area_in(p, box) for p in near for box in boxes)
            else:
                total += sum(twice_area(kdb.Region(p) & window) for p in near)
        out.append(float(total / 2))
    return out


def _twice_area_in(polygon: Any, box: Any) -> Fraction:
    """Twice the area of ``polygon`` inside ``box``. Each contour is cut on its
    own; a hole runs the other way from the hull and so subtracts."""
    contours = [polygon.each_point_hull()]
    contours += [polygon.each_point_hole(i) for i in range(polygon.holes())]
    sides = ((0, box.left, 1), (0, box.right, -1), (1, box.bottom, 1), (1, box.top, -1))
    total = Fraction(0)
    for contour in contours:
        points = [(Fraction(p.x), Fraction(p.y)) for p in contour]
        for axis, bound, side in sides:
            points = _cut(points, axis, bound, side)
        total += sum(
            (
                x1 * y2 - x2 * y1
                for (x1, y1), (x2, y2) in zip(
                    points, points[1:] + points[:1], strict=True
                )
            ),
            Fraction(0),
        )
    return abs(total)


def _cut(
    points: list[tuple[Fraction, Fraction]], axis: int, bound: int, side: int
) -> list[tuple[Fraction, Fraction]]:
    """The closed contour ``points`` cut to where
    ``side * (point[axis] - bound) >= 0``."""
    out: list[tuple[Fraction, Fraction]] = []
    for start, end in zip(points[-1:] + points[:-1], points, strict=True):
        was, now = side * (start[axis] - bound), side * (end[axis] - bound)
        if was * now < 0:
            along = was / (was - now)
            out.append(
                (
                    start[0] + along * (end[0] - start[0]),
                    start[1] + along * (end[1] - start[1]),
                )
            )
        if now >= 0:
            out.append(end)
    return out
