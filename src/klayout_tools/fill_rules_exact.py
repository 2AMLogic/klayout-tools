"""Exact clearances, areas and marker contact for ``klt fill --rules``.

KLayout's booleans snap the point where a sloped edge is cut to a whole
database unit, and ``Polygon.area`` drops half a square unit. A rectangle can
so be taken as clear although it crosses the drawing (which rectangle depends
on the others tested with it), and a window as emptier than it is. Both are
decided here in integer and rational arithmetic, from the shapes as drawn:
merging them first would round the points where they cross. The same
precision decides where a marker touches a window clipped to the boundary,
including contact along an edge or at a single point.
"""

from __future__ import annotations

from collections.abc import Sequence
from fractions import Fraction
from math import ceil
from typing import Any

from .fill_rules_enclosure import _HIGHEST, _LOWEST, _breaks, _corners, _meets
from .fill_rules_union import ExactUnion, _cuts, _Edge, _winding, areas_in


def clear_of(
    kdb: Any,
    polygons: Sequence[Any],
    margin: Fraction,
    tiles: list[Any],
) -> list[Any]:
    """``tiles`` that no edge of ``polygons`` comes closer to than ``margin``
    database units (with no margin: none runs through), in the order given.
    A tile inside one of the polygons is dropped too."""
    if not polygons or not tiles:
        return tiles
    edges = kdb.Shapes()
    for polygon in polygons:
        for edge in polygon.each_edge():
            edges.insert(edge)
    squared = margin * margin
    reach = ceil(margin)

    def apart(tile: Any) -> bool:
        near = kdb.Box(
            max(tile.left - reach, _LOWEST),
            max(tile.bottom - reach, _LOWEST),
            min(tile.right + reach, _HIGHEST),
            min(tile.top + reach, _HIGHEST),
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
    # With no edge through it, a tile is inside exactly when its centre is.
    held = set(ExactUnion(kdb, polygons).holding_centres(kept))
    return [tile for tile in kept if tile not in held]


def covered_areas(
    kdb: Any,
    polygons: Sequence[Any],
    outline: Sequence[Any],
    windows: Sequence[Any],
) -> list[Fraction]:
    """The area of ``polygons``' union inside the boundary ``outline`` and each
    of the ``windows`` boxes, in dbu^2. Both are taken as drawn; what they
    share is what the two cover apart, less what they cover together. The
    windows lie within the boundary's bounding box."""
    alone = areas_in(kdb, polygons, windows)
    if len(outline) == 1 and outline[0].is_box():
        return alone
    bounds = areas_in(kdb, outline, windows)
    both = areas_in(kdb, [*polygons, *outline], windows)
    return [a + b - c for a, b, c in zip(alone, bounds, both, strict=True)]


def _edges(polygon: Any) -> list[_Edge]:
    return [(e.x1, e.y1, e.x2, e.y2) for e in polygon.each_edge()]


def _covers_point(edges: Sequence[_Edge], x: Fraction, y: Fraction) -> bool:
    """Closed polygon membership, including the edges of holes."""
    return any(
        min(ax, bx) <= x <= max(ax, bx)
        and min(ay, by) <= y <= max(ay, by)
        and (x - ax) * (by - ay) == (y - ay) * (bx - ax)
        for ax, ay, bx, by in edges
    ) or bool(_winding(edges, x, y, 0, 0))


def _contact_on_edges(
    edges: Sequence[_Edge], other: Sequence[_Edge], frame: Any, sides: Sequence[_Edge]
) -> bool:
    """Whether an edge shares a point with both the other polygon and the box.
    A closed interval of contact starts at an endpoint or a contour crossing.
    Testing the cuts also detects an isolated point."""
    cutters = [*sides, *(e for e in other if _meets(e, frame, interior=False))]
    for edge in edges:
        if not _meets(edge, frame, interior=False):
            continue
        ax, ay, bx, by = edge
        for t in _cuts(edge, cutters):
            x, y = ax + t * (bx - ax), ay + t * (by - ay)
            if frame.left <= x <= frame.right and frame.bottom <= y <= frame.top:
                if _covers_point(other, x, y):
                    return True
    return False


def _touch_in_box(kdb: Any, a: Any, b: Any, window: Any) -> bool:
    """The two drawn polygons and window share at least one point. The
    spatial queries have already established overlap of their bounding boxes."""
    frame = window & a.bbox() & b.bbox()
    # With a rectangular operand, only the other polygon needs testing
    # against the common box (which may be just a line or a point).
    if a.is_box() or b.is_box():
        polygon = b if a.is_box() else a
        return (
            polygon.is_box()
            or polygon.inside(frame.p1)
            or any(_meets(e, frame, interior=False) for e in _edges(polygon))
        )

    # The intersection either covers a corner of the box, or reaches an
    # edge of one of the polygons within it. Keep even zero-length contacts.
    if any(
        a.inside(kdb.Point(x, y)) and b.inside(kdb.Point(x, y))
        for x, y in _corners(frame)
    ):
        return True
    sides = _edges(kdb.Polygon(frame))
    a_edges, b_edges = _edges(a), _edges(b)
    return _contact_on_edges(a_edges, b_edges, frame, sides) or _contact_on_edges(
        b_edges, a_edges, frame, sides
    )


def touching_windows(
    kdb: Any, markers: Sequence[Any], outline: Sequence[Any], windows: Sequence[Any]
) -> list[bool]:
    """Closed contact of each window with the marker and boundary as drawn."""
    if not markers:
        return [False] * len(windows)
    marker_index, boundary_index = kdb.Shapes(), kdb.Shapes()
    for marker in markers:
        marker_index.insert(marker)
    for polygon in outline:
        boundary_index.insert(polygon)
    return [
        any(
            _touch_in_box(kdb, marker.polygon, boundary.polygon, window)
            for marker in marker_index.each_touching(kdb.Shapes.SAll, window)
            for boundary in boundary_index.each_touching(
                kdb.Shapes.SAll, window & marker.bbox()
            )
        )
        for window in windows
    ]
