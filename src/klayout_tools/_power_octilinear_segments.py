"""Straight-segment finding for the octilinear (0/45/90/135 degree) resistor
model of ``klt power`` (issue #11992, :mod:`klayout_tools._power_octilinear`).

A *segment* (:class:`Arm`) is a rectangle, in one of the four octilinear
directions, whose two long sides are both polygon boundary.
:func:`find_segments` finds them by a trapezoidal sweep of the polygon in each
direction and keeps a non-overlapping set.

All geometry here is in database units. Vertices are rounded to the database
grid (a mitre join is generally off-grid), so a direction is matched to within
``SKEW`` and nothing relies on exact collinearity. ``klayout.db`` is imported
lazily.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    import klayout.db as kdb

Point = tuple[float, float]
Edge = tuple[Point, Point]

# How far, in dbu, an edge's ends may be off a multiple of 45 degrees. A short
# wide path run turns a 1 dbu centreline rounding into several at its end cap.
SKEW = 4.0
# Coordinates closer than this, in dbu, are the same up to rounding.
TOL = 2.0
# Lateral growth of a segment before subtracting it, so rounding leaves no
# slivers along its sides.
GROW = 3.0
# How far past a segment's end to look for what it connects to.
PROBE = 8.0

_HALF = math.sqrt(0.5)
# Unit axis of direction index k (k * 45 degrees).
AXES: tuple[Point, ...] = ((1.0, 0.0), (_HALF, _HALF), (0.0, 1.0), (-_HALF, _HALF))


class Arm(NamedTuple):
    """One straight segment: direction ``k``, spanning ``u0..u1`` along that
    axis and ``v0..v1`` across it (the normal is the axis turned +90)."""

    k: int
    u0: float
    u1: float
    v0: float
    v1: float

    @property
    def width(self) -> float:
        return self.v1 - self.v0

    @property
    def length(self) -> float:
        return self.u1 - self.u0

    def point(self, u: float, v: float) -> Point:
        ax, ay = AXES[self.k]
        return (u * ax - v * ay, u * ay + v * ax)

    def corners(self, grow: float = 0.0) -> list[Point]:
        v0, v1 = self.v0 - grow, self.v1 + grow
        return [
            self.point(self.u0, v0),
            self.point(self.u1, v0),
            self.point(self.u1, v1),
            self.point(self.u0, v1),
        ]

    def end_point(self, end: int) -> Point:
        return self.point(self.u1 if end else self.u0, (self.v0 + self.v1) / 2)

    def probe(self, end: int) -> list[Point]:
        """A thin rectangle just beyond one end."""
        near = self.u1 if end else self.u0
        far = near + (PROBE if end else -PROBE)
        v0, v1 = self.v0 + GROW + 1, self.v1 - GROW - 1
        return [
            self.point(near, v0),
            self.point(far, v0),
            self.point(far, v1),
            self.point(near, v1),
        ]


def kdb_polygon(points: list[Point]) -> kdb.Polygon:
    import klayout.db as kdb

    return kdb.Polygon([kdb.Point(round(x), round(y)) for x, y in points])


def direction(dx: float, dy: float) -> int | None:
    """The octilinear direction index of an edge vector, or ``None``."""
    if abs(dy) <= SKEW:
        return 0
    if abs(dx) <= SKEW:
        return 2
    if abs(abs(dx) - abs(dy)) <= SKEW:
        return 1 if dx * dy > 0 else 3
    return None


def rings_of(polygon: kdb.Polygon) -> list[list[Point]]:
    """Hull then holes. KLayout orients them so that the polygon's interior is
    on the right of every directed edge."""
    hull = [polygon.each_point_hull()]
    holes = [polygon.each_point_hole(hole) for hole in range(polygon.holes())]
    return [[(float(p.x), float(p.y)) for p in ring] for ring in hull + holes]


def ring_edges(rings: list[list[Point]]) -> list[Edge]:
    return [(ring[i - 1], ring[i]) for ring in rings for i in range(len(ring))]


def angle_reason(edges: list[Edge]) -> str | None:
    for (ax, ay), (bx, by) in edges:
        dx, dy = bx - ax, by - ay
        if max(abs(dx), abs(dy)) > 2 * SKEW and direction(dx, dy) is None:
            angle = math.degrees(math.atan2(dy, dx)) % 180
            return (
                f"it has an edge at {angle:.1f} degrees, and only multiples of 45 "
                "degrees are modelled"
            )
    return None


# --- straight segments --------------------------------------------------------


class _Side(NamedTuple):
    """One boundary edge in a direction's rotated frame."""

    ua: float
    ub: float
    va: float
    vb: float
    parallel: bool

    def at(self, u: float) -> float:
        return self.va + (self.vb - self.va) * (u - self.ua) / (self.ub - self.ua)


def _sides(edges: list[Edge], k: int) -> list[_Side]:
    ax, ay = AXES[k]
    sides = []
    for p, q in edges:
        ends = sorted((x * ax + y * ay, y * ax - x * ay) for x, y in (p, q))
        parallel = direction(q[0] - p[0], q[1] - p[1]) == k
        sides.append(_Side(ends[0][0], ends[1][0], ends[0][1], ends[1][1], parallel))
    return sorted(sides)


def _extend(arms: list[Arm], piece: Arm) -> None:
    """Append ``piece``, or lengthen the arm it continues with the same sides.

    This can join over a narrowing shorter than ``PROBE``; the planner's
    whole-outline comparison is what refuses such a polygon."""
    for index in range(len(arms) - 1, -1, -1):
        arm = arms[index]
        if (
            abs(piece.u0 - arm.u1) <= PROBE
            and abs(piece.v0 - arm.v0) <= 2 * TOL
            and abs(piece.v1 - arm.v1) <= 2 * TOL
        ):
            arms[index] = arm._replace(u1=piece.u1)
            return
    arms.append(piece)


def _rectangles(edges: list[Edge], k: int) -> list[Arm]:
    """Every maximal rectangle of direction ``k`` bounded on both long sides by
    boundary edges: slice the polygon at each vertex, keep the slices whose two
    sides are both parallel to the axis, and join neighbouring slices."""
    sides = _sides(edges, k)
    marks = sorted({u for side in sides for u in (side.ua, side.ub)})
    arms: list[Arm] = []
    active: list[_Side] = []
    pending = 0
    for u0, u1 in zip(marks, marks[1:], strict=False):
        mid = (u0 + u1) / 2
        while pending < len(sides) and sides[pending].ua < mid:
            active.append(sides[pending])
            pending += 1
        active = [side for side in active if side.ub > mid]
        if u1 - u0 <= 3 * TOL:
            continue  # two vertices that differ only by rounding
        cut = sorted(active, key=lambda side: side.at(mid))
        for lower, upper in zip(cut[::2], cut[1::2], strict=False):
            if lower.parallel and upper.parallel:
                v0, v1 = (lower.va + lower.vb) / 2, (upper.va + upper.vb) / 2
                _extend(arms, Arm(k, u0, u1, v0, v1))
    return [a for a in arms if a.length > 2 * PROBE and a.width > 2 * PROBE]


class Outline(NamedTuple):
    """A convex outline with its axes and bounding box, so that the many
    far-apart pairs are rejected without projecting anything."""

    points: list[Point]
    k: int
    box: tuple[float, float, float, float]


def outline(points: list[Point], k: int) -> Outline:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return Outline(points, k, (min(xs), min(ys), max(xs), max(ys)))


def _boxes_meet(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def convex_overlap(a: Outline, b: Outline) -> bool:
    """Separating-axis test: whether two convex polygons overlap by more than
    rounding along every one of their rectangles' axes."""
    if not _boxes_meet(a.box, b.box):
        return False
    for ax, ay in {AXES[k] for k in (a.k, (a.k + 2) % 4, b.k, (b.k + 2) % 4)}:
        pa = [x * ax + y * ay for x, y in a.points]
        pb = [x * ax + y * ay for x, y in b.points]
        if min(max(pa), max(pb)) - max(min(pa), min(pb)) <= 2 * TOL:
            return False
    return True


def _continues(arm: Arm, other: Arm) -> bool:
    """Whether ``arm`` carries straight on from one end of ``other``."""
    return (
        arm.k == other.k
        and min(abs(arm.u0 - other.u1), abs(arm.u1 - other.u0)) <= PROBE
        and min(arm.v1, other.v1) - max(arm.v0, other.v0) > 2 * TOL
    )


def _crosses_a_wire(
    index: int, behind: float, arms: list[Arm], outlines: list[Outline]
) -> bool:
    """Whether candidate ``index`` lies across a narrower one that is a real
    conductor -- at least as long as it is wide, or no wider than the segment
    (width ``behind``) being carried straight on -- which carrying on must not
    displace."""
    arm = arms[index]
    return any(
        c.width < arm.width - 2 * TOL
        and c.k != arm.k
        and (c.length >= c.width or c.width <= behind + 2 * TOL)
        and convex_overlap(outlines[index], outlines[number])
        for number, c in enumerate(arms)
    )


def _select(candidates: list[Arm]) -> list[Arm]:
    """Non-overlapping segments, narrowest first (current runs along a
    conductor's narrow cross-section). Each pick is followed at once by the
    candidates carrying straight on from it, so a short wide piece next to a
    neck takes the neck's direction."""
    arms = sorted(candidates, key=lambda a: (a.width, -a.length, a))
    outlines = [outline(arm.corners(), arm.k) for arm in arms]
    chosen: list[int] = []
    for seed in range(len(arms)):
        queue = [seed]
        while queue:
            index = queue.pop()
            if any(convex_overlap(outlines[index], outlines[o]) for o in chosen):
                continue
            chosen.append(index)
            arm = arms[index]
            queue.extend(
                number
                for number, c in enumerate(arms)
                if _continues(c, arm)
                and not _crosses_a_wire(number, arm.width, arms, outlines)
            )
    return [arms[index] for index in chosen]


def find_segments(edges: list[Edge]) -> list[Arm]:
    """The non-overlapping straight segments of a polygon's boundary ``edges``."""
    return _select([arm for k in range(4) for arm in _rectangles(edges, k)])
