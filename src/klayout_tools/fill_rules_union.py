"""The union of polygons as drawn, evaluated exactly: its outline, what it
holds and its area inside a box.

KLayout's booleans snap the point where two edges cross to a whole database
unit, which moves the union's outline wherever a sloped edge is crossed
between whole units. Only rectilinear polygons are merged with them, since
their edges cross at whole units; the rest of the union is worked out here in
integer and rational arithmetic, which also cannot overflow on coordinates
near the limits of the layout's 32-bit range.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from fractions import Fraction
from itertools import pairwise
from math import ceil, floor
from typing import Any

#: The highest layout coordinate.
_TOP = 2**31 - 1

#: A directed straight piece, ``(x1, y1, x2, y2)``, in database units.
Segment = tuple[int | Fraction, int | Fraction, int | Fraction, int | Fraction]
#: A polygon's edge, which has whole coordinates.
_Edge = tuple[int, int, int, int]


def local_origin(box: Any) -> tuple[int, int]:
    """Centre a box with an offset representable in both directions."""
    return (box.left + box.right + 1) // 2, (box.bottom + box.top + 1) // 2


def areas_in(kdb: Any, polygons: Sequence[Any], boxes: Sequence[Any]) -> list[Fraction]:
    """The area of ``polygons``' union inside each of ``boxes``, in dbu^2."""
    rectilinear, sloped = kdb.Region(), kdb.Shapes()
    mixed = []
    for polygon in polygons:
        if polygon.is_rectilinear():
            rectilinear.insert(polygon)
        else:
            mixed.append(polygon)
            sloped.insert(polygon)
    rectilinear.merge()
    # A merged rectilinear polygon that no sloped one reaches is exact in
    # KLayout. The rest is integrated along its own outline.
    plain = kdb.Region()
    for polygon in rectilinear.each():
        if any(sloped.each_touching(kdb.Shapes.SAll, polygon.bbox())):
            mixed.append(polygon.dup())
        else:
            plain.insert(polygon)
    pieces = ExactUnion(kdb, mixed).outline() if mixed else {}
    index = kdb.Shapes()
    for frame in pieces:
        index.insert(frame)
    out = []
    for box in boxes:
        twice: int | Fraction = _twice_area(plain & kdb.Region(box))
        # What is above the box counts too: each piece is measured down to
        # the box's bottom.
        column = kdb.Box(box.left, box.bottom, box.right, _TOP)
        for shape in index.each_touching(kdb.Shapes.SEdges, column):
            # Two polygons sharing a side of the union give it twice.
            for piece in set(pieces[shape.edge]):
                twice += _twice_under(piece, box)
        out.append(Fraction(twice) / 2)
    return out


def _twice_area(region: Any) -> int:
    """Twice the merged area of a rectilinear or clipped ``region``, in dbu^2."""
    box = region.bbox()
    if 2 * (box.right - box.left) * (box.top - box.bottom) < 2**63:
        return sum(polygon.area2() for polygon in region.each_merged())
    # KLayout's area2 uses 64-bit arithmetic. Use Python integers for an
    # unusually wide region. Polygon edges wind oppositely around holes.
    return sum(
        abs(sum(e.p1.x * e.p2.y - e.p1.y * e.p2.x for e in polygon.each_edge()))
        for polygon in region.each_merged()
    )


class ExactUnion:
    """The union of ``polygons``, which may overlap or abut."""

    def __init__(self, kdb: Any, polygons: Sequence[Any]) -> None:
        self._kdb = kdb
        rectilinear = kdb.Region()
        self._sloped = kdb.Shapes()
        sloped = []
        for polygon in polygons:
            if polygon.is_rectilinear():
                rectilinear.insert(polygon)
            else:
                sloped.append(polygon)
                self._sloped.insert(polygon)
        rectilinear.merge()
        self._merged = [polygon.dup() for polygon in rectilinear.each()]
        self._polygons = [*self._merged, *sloped]
        self._contours = [
            [(e.x1, e.y1, e.x2, e.y2) for e in polygon.each_edge()]
            for polygon in self._polygons
        ]

    def extent(self) -> tuple[int, int]:
        """The width and height of the bounding box, ``(0, 0)`` if empty."""
        boxes = [polygon.bbox() for polygon in self._polygons]
        if not boxes:
            return 0, 0
        return (
            max(b.right for b in boxes) - min(b.left for b in boxes),
            max(b.top for b in boxes) - min(b.bottom for b in boxes),
        )

    def outline(self) -> dict[Any, list[Segment]]:
        """The pieces of the polygons' edges that bound the union, each keyed
        by the diagonal of its bounding box in whole units, a ``kdb.Edge`` to
        index it by. A long edge's pieces are so found where each one is."""
        out: dict[Any, list[Segment]] = {}
        for piece in self._pieces():
            x1, y1, x2, y2 = piece
            frame = self._kdb.Edge(
                floor(min(x1, x2)),
                floor(min(y1, y2)),
                ceil(max(x1, x2)),
                ceil(max(y1, y2)),
            )
            out.setdefault(frame, []).append(piece)
        return out

    def _pieces(self) -> Iterator[Segment]:
        if self._sloped.is_empty():
            for contour in self._contours:
                yield from contour
            return
        kdb = self._kdb
        edges, polygons = kdb.Shapes(), kdb.Shapes()
        contour_of = {}
        for polygon, contour in zip(self._polygons, self._contours, strict=True):
            polygons.insert(polygon)
            contour_of[polygon] = contour
            for edge in contour:
                edges.insert(kdb.Edge(*edge))

        def covered(x: Fraction, y: Fraction, nx: int, ny: int) -> bool:
            """Whether the union holds the points just off ``(x, y)`` towards
            ``(nx, ny)``."""
            near = kdb.Box(floor(x), floor(y), ceil(x), ceil(y))
            return any(
                _winding(contour_of[shape.polygon], x, y, nx, ny)
                for shape in polygons.each_touching(kdb.Shapes.SAll, near)
            )

        for number, contour in enumerate(self._contours):
            for edge in contour:
                ax, ay, bx, by = edge
                box = kdb.Edge(*edge).bbox()
                # No other merged polygon reaches a merged polygon's edge.
                if number < len(self._merged) and not any(
                    self._sloped.each_touching(kdb.Shapes.SAll, box)
                ):
                    yield edge
                    continue
                others = [
                    (e.x1, e.y1, e.x2, e.y2)
                    for e in (
                        s.edge for s in edges.each_touching(kdb.Shapes.SEdges, box)
                    )
                ]
                yield from _bounding(edge, others, covered)

    def holding_centres(self, tiles: Sequence[Any]) -> list[Any]:
        """``tiles`` whose centre is in the union, in the order given."""
        # Doubled coordinates make every centre whole.
        rows: dict[int, list[tuple[int, int]]] = {}
        for index, tile in enumerate(tiles):
            row = rows.setdefault(tile.bottom + tile.top, [])
            row.append((tile.left + tile.right, index))
        kept = []
        for y, spans in self._spans(sorted(rows)):
            starts = [start for start, _end in spans]
            for x, index in rows[y]:
                at = bisect_right(starts, x) - 1
                if at >= 0 and x < spans[at][1]:
                    kept.append(index)
        return [tiles[index] for index in sorted(kept)]

    def _spans(self, heights: list[int]) -> Iterator[tuple[int, list[Any]]]:
        """For each doubled height, the disjoint doubled ``x`` intervals the
        union covers there, left to right."""
        # height -> polygon -> the (x, direction) of each edge crossing it.
        crossings: dict[int, dict[int, list[Any]]] = {y: {} for y in heights}
        for number, contour in enumerate(self._contours):
            for ax, ay, bx, by in contour:
                low, high = sorted((2 * ay, 2 * by))
                first, last = bisect_left(heights, low), bisect_left(heights, high)
                for y in heights[first:last]:
                    x: int | Fraction = 2 * ax
                    if bx != ax:
                        x += Fraction((y - 2 * ay) * (bx - ax), by - ay)
                    found = crossings[y].setdefault(number, [])
                    found.append((x, 1 if by > ay else -1))
        for y in heights:
            yield y, _covered_spans(crossings[y].values())


def _covered_spans(polygons: Iterable[list[Any]]) -> list[Any]:
    """The disjoint intervals, left to right, inside any of the polygons, each
    given as the ``(x, direction)`` of its edges crossing one height."""
    inside = []
    for found in polygons:
        winding = 0
        for x, step in sorted(found):
            if not winding:
                start = x
            winding += step
            if not winding:
                inside.append((start, x))
    spans: list[Any] = []
    for start, end in sorted(inside):
        if spans and start <= spans[-1][1]:
            spans[-1][1] = max(spans[-1][1], end)
        else:
            spans.append([start, end])
    return spans


def _bounding(
    edge: _Edge,
    others: Sequence[_Edge],
    covered: Callable[[Fraction, Fraction, int, int], bool],
) -> Iterator[Segment]:
    """The pieces of ``edge`` with the union on at most one side, each run so
    that the union is on its right, as on a ``kdb.Polygon``'s own edges."""
    ax, ay, bx, by = edge
    dx, dy = bx - ax, by - ay
    for start, end in pairwise(_cuts(edge, others)):
        # Nothing crosses the piece between two cuts, so its middle speaks
        # for all of it.
        middle = (start + end) / 2
        x, y = ax + middle * dx, ay + middle * dy
        left, right = covered(x, y, -dy, dx), covered(x, y, dy, -dx)
        if not (left and right):
            head = ax + start * dx, ay + start * dy
            tail = ax + end * dx, ay + end * dy
            yield (*tail, *head) if left else (*head, *tail)


def _twice_under(piece: Segment, box: Any) -> int | Fraction:
    """Twice the area within ``box`` under an outline ``piece``, signed by the
    way it runs. Summed over an outline that has its area on the right, this is
    twice the area inside the box."""
    x1, y1, x2, y2 = piece
    low, high = max(min(x1, x2), box.left), min(max(x1, x2), box.right)
    if low >= high:
        return 0
    slope = Fraction(y2 - y1, x2 - x1)

    def height(x: int | Fraction) -> int | Fraction:
        return min(max(y1 + (x - x1) * slope, box.bottom), box.top) - box.bottom

    stops = {low, high}
    if slope:
        for level in (box.bottom, box.top):
            x = x1 + (level - y1) / slope
            if low < x < high:
                stops.add(x)
    twice = sum((height(a) + height(b)) * (b - a) for a, b in pairwise(sorted(stops)))
    return twice if x2 > x1 else -twice


def _cuts(edge: _Edge, others: Sequence[_Edge]) -> list[Fraction]:
    """The parameters along ``edge``, its ends included, at which one of
    ``others`` crosses it, touches it, or starts or stops running along it."""
    ax, ay, bx, by = edge
    dx, dy = bx - ax, by - ay
    cuts = {Fraction(0), Fraction(1)}
    for cx, cy, ex, ey in others:
        sx, sy = ex - cx, ey - cy
        rx, ry = cx - ax, cy - ay
        turn = dx * sy - dy * sx
        if turn:
            if 0 <= Fraction(rx * dy - ry * dx, turn) <= 1:
                cuts.add(Fraction(rx * sy - ry * sx, turn))
        elif rx * dy == ry * dx:
            for px, py in ((cx, cy), (ex, ey)):
                along = (px - ax) * dx + (py - ay) * dy
                cuts.add(Fraction(along, dx * dx + dy * dy))
    return sorted(cut for cut in cuts if 0 <= cut <= 1)


def _winding(
    contour: Sequence[_Edge], x: Fraction, y: Fraction, nx: int, ny: int
) -> int:
    """The winding number of ``contour`` round the point an infinitesimal step
    from ``(x, y)`` towards ``(nx, ny)``, which is on none of its edges."""
    winding = 0
    for ax, ay, bx, by in contour:
        a_below = ay < y or (ay == y and ny >= 0)
        b_below = by < y or (by == y and ny >= 0)
        if a_below == b_below or (ax < x and bx < x):
            continue
        # How far to the right the edge crosses the point's height, and how
        # that changes with the step.
        slope = Fraction(bx - ax, by - ay)
        ahead = ax - x + (y - ay) * slope
        if ahead > 0 or (ahead == 0 and ny * slope > nx):
            winding += 1 if a_below else -1
    return winding
