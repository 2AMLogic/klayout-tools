"""Where a narrow part of a conductor polygon opens into a wider one (issue
#10694).

:func:`klayout_tools.extract_graph_mesh.port_mesh_lines` grades the
resistance-graph mesh at each such junction. The mesh otherwise has lines only
at the polygon's corners, so a wire meeting a wide shape meets one large piece
and the graph overstates the resistance where the current spreads out.

:func:`junction_sizes` finds them. At each corner the outline turns inwards
at, the metal beside both edges is measured; where it is wider along one edge
than across the other, current entering the wider part spreads out, and the
corner's coordinates take the narrower width as their wanted piece size, so
the first piece next to the corner is as wide as the narrower part. A bend or
a T between parts of one width adds nothing.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING

from ._time_budget import checked

if TYPE_CHECKING:
    import klayout.db as kdb


def _inward_corners(polygon: kdb.Polygon) -> Iterator[tuple[kdb.Point, int, int]]:
    """Every corner at which ``polygon`` turns inwards, so that the outside
    lies in the quadrant between its two edges: ``(point, sx, sy)`` with that
    quadrant beyond ``point.x`` in the direction ``sx`` and beyond ``point.y``
    in the direction ``sy``. A vertex on a straight stretch is no corner, and
    neither is one on a diagonal edge."""
    loops = [(list(polygon.each_point_hull()), 1)]
    loops += [(list(polygon.each_point_hole(h)), -1) for h in range(polygon.holes())]
    for points, loop in loops:
        coords = [(p.x, p.y) for p in points]
        count = len(coords)
        # Twice the signed area: positive when the loop runs counter-clockwise.
        # A hole's inside is the polygon's outside, hence its sign.
        area = sum(
            coords[i][0] * coords[(i + 1) % count][1]
            - coords[(i + 1) % count][0] * coords[i][1]
            for i in range(count)
        )
        for i in checked(range(count)):
            (ax, ay), (px, py), (bx, by) = (
                coords[i - 1],
                coords[i],
                coords[(i + 1) % count],
            )
            in_x, in_y, out_x, out_y = px - ax, py - ay, bx - px, by - py
            if (in_x and in_y) or (out_x and out_y):
                continue
            turn = in_x * out_y - in_y * out_x
            if area * turn * loop >= 0:
                continue
            if in_y:
                yield points[i], _sign(out_x), -_sign(in_y)
            else:
                yield points[i], -_sign(in_x), _sign(out_y)


def _sign(value: int) -> int:
    return (value > 0) - (value < 0)


def _spans(
    metal: kdb.Region, lines: Sequence[int], vertical: bool
) -> list[list[tuple[int, int]]]:
    """For each gap between consecutive ``lines``, the sorted spans of
    ``metal`` across it: in ``y`` for ``x`` lines (the columns of the grid),
    in ``x`` for ``y`` lines (its rows). An empty list when the metal has a
    diagonal edge."""
    import klayout.db as kdb

    bbox = metal.bbox()
    gaps = list(zip(lines, lines[1:], strict=False))
    out: list[list[tuple[int, int]]] = [[] for _ in gaps]
    # One database unit short, so neighbouring gaps stay apart in the result.
    strips = kdb.Region(
        [
            kdb.Polygon(
                kdb.Box(a, bbox.bottom, b - 1, bbox.top)
                if vertical
                else kdb.Box(bbox.left, a, bbox.right, b - 1)
            )
            for a, b in gaps
        ]
    )
    for part in (strips & metal).merged().each():
        if not part.is_box():
            return []
        box = part.bbox()
        at = box.left if vertical else box.bottom
        out[bisect_right(lines, at) - 1].append(
            (box.bottom, box.top) if vertical else (box.left, box.right)
        )
    for spans in out:
        spans.sort()
    return out


def _beyond(lines: Sequence[int], at: int, direction: int) -> int:
    """The index of the gap between consecutive ``lines`` that lies beyond
    the line ``at`` in ``direction``."""
    return bisect_left(lines, at) - (direction < 0)


def _across(spans: Sequence[tuple[int, int]], at: int) -> int | None:
    """The length of the one span in ``spans`` (sorted, disjoint) that
    reaches ``at``."""
    index = bisect_right(spans, (at,)) - 1
    if index >= 0 and at <= spans[index][1]:
        return spans[index][1] - spans[index][0]
    return None


def junction_sizes(
    polygon: kdb.Polygon,
    x_lines: Sequence[int],
    y_lines: Sequence[int],
    metal: kdb.Region,
) -> Iterator[tuple[int, int, int]]:
    """``(x, y, size)`` for each corner of ``polygon`` at which a narrow part
    opens into a wider one: the piece size wanted at the corner's coordinates
    on both axes. ``metal`` is ``polygon`` as a region, cut by ``x_lines`` and
    ``y_lines`` into columns and rows to measure it beside each corner."""
    corners = list(_inward_corners(polygon))
    if not corners:
        return
    columns = _spans(metal, x_lines, True)
    rows = _spans(metal, y_lines, False)
    if not columns or not rows:
        return
    for point, sx, sy in checked(corners):
        column = _beyond(x_lines, point.x, sx)
        row = _beyond(y_lines, point.y, sy)
        under = _across(columns[column], point.y - sy)
        beside = _across(rows[row], point.x - sx)
        if under is None or beside is None or under == beside:
            continue
        yield point.x, point.y, min(under, beside)
