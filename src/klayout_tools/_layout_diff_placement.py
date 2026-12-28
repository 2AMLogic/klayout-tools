"""Instance placement in common-grid units for a cross-DBU flattened diff.

A rotation by an arbitrary angle has irrational coefficients, so equivalent
placements split differently across cells cannot be compared exactly. The
coefficients are computed to 40 decimal places, far finer than the 16 digits of
a float (whose error a ``Fraction`` would preserve exactly), and a placed point
is rounded to ``10**-20`` grid units before it is snapped or used as a label
key. The noise left in a composition is about ``10**-30`` even at the signed
32-bit limit. Two placements that differ at all differ by at least one float
step of the angle, about ``10**-16`` grid units on a one-unit lever arm.
"""

from __future__ import annotations

import math
from decimal import Decimal, localcontext
from fractions import Fraction
from functools import lru_cache
from itertools import pairwise
from typing import Any, NamedTuple

Coordinate = int | Fraction
Bounds = tuple[int, int, int, int]
#: A label of the flattened diff: ``(string, x, y)`` in unsnapped grid
#: coordinates, or in decimal micrometres when there is no grid.
LabelKey = tuple[str, Coordinate | Decimal, Coordinate | Decimal]

#: pi to 80 places; the series below are summed at ``_SERIES_DIGITS``.
_PI = Decimal(
    "3.14159265358979323846264338327950288419716939937510582097494459230781640628620899"
)
_SERIES_DIGITS = 60
_COEFFICIENT_PLACES = 40
_COEFFICIENT_SCALE = 10**_COEFFICIENT_PLACES
_COORDINATE_SCALE = 10**20


def fits_coordinates(bounds: Bounds | None) -> bool:
    """KLayout integer polygons store signed 32-bit coordinates."""
    return bounds is None or all(-(2**31) <= coord < 2**31 for coord in bounds)


def _readback_angle(degrees: float) -> Fraction:
    """Recover a nanodegree decimal within the precision of the angle readback."""
    rounded = round(degrees, 9)
    # KLayout can read 240° as 239.9999999999999° (four float steps).
    if abs(rounded - degrees) <= 4 * math.ulp(degrees):
        return Fraction(str(rounded))
    # Near the horizontal axis, one float step in the cosine spans a larger
    # angle, e.g. 0.1° reads back as 0.09999999999990612°.
    cosine = math.cos(math.radians(degrees))
    candidate = math.cos(math.radians(rounded))
    if abs(candidate - cosine) <= math.ulp(1.0):
        return Fraction(str(rounded))
    return Fraction(str(degrees))


def _magnification(value: float) -> Fraction:
    """Recover simple ratios such as 1/3 only if they give the exact readback."""
    decimal = Fraction(str(value))
    ratio = decimal.limit_denominator()
    return ratio if float(ratio) == value else decimal


def _to_scale(value: Decimal) -> Fraction:
    scaled = value.scaleb(_COEFFICIENT_PLACES).to_integral_value()
    return Fraction(int(scaled), _COEFFICIENT_SCALE)


@lru_cache(maxsize=4096)
def _sin_cos(acute: Fraction) -> tuple[Fraction, Fraction]:
    """``(sin, cos)`` of an angle in degrees from 0 to 45, to 40 decimal places.

    Rounding at 40 places makes the values of the angles with a rational sine or
    cosine exact: sin(30°) is 1/2, not a neighbour of it.
    """
    with localcontext() as context:
        context.prec = _SERIES_DIGITS
        x = _PI * acute.numerator / (180 * acute.denominator)
        square = x * x
        sine_term, cosine_term = x, Decimal(1)
        sine, cosine = sine_term, cosine_term
        # x <= pi/4: the terms are below 10**-70 by the 25th.
        for n in range(1, 30):
            cosine_term = -cosine_term * square / ((2 * n - 1) * (2 * n))
            sine_term = -sine_term * square / ((2 * n) * (2 * n + 1))
            cosine += cosine_term
            sine += sine_term
        return _to_scale(sine), _to_scale(cosine)


def _rotation(angle: Fraction) -> tuple[Coordinate, Coordinate]:
    # Every quadrant takes its coefficients from the same acute angle, so
    # equivalent rotations of the coordinate axes share their values exactly.
    quadrant, offset = divmod(angle, 90)
    cosine: Coordinate = 1
    sine: Coordinate = 0
    if offset:
        sine, cosine = _sin_cos(min(offset, 90 - offset))
        if offset > 45:
            cosine, sine = sine, cosine
    return ((cosine, sine), (-sine, cosine), (-cosine, -sine), (sine, -cosine))[
        quadrant % 4
    ]


def _settle(value: Coordinate) -> Coordinate:
    """Round off what composing the rotation coefficients leaves behind."""
    if isinstance(value, int):
        return value
    return Fraction(round(value * _COORDINATE_SCALE), _COORDINATE_SCALE)


class GridPlacement(NamedTuple):
    """A similarity transform whose displacement is in common-grid units."""

    cos_mag: Coordinate = 1
    sin_mag: Coordinate = 0
    mirror: bool = False
    dx: Coordinate = 0
    dy: Coordinate = 0
    #: The exact magnification; ``cos_mag`` and ``sin_mag`` carry it rounded.
    scale: Coordinate = 1

    def point(self, x: Coordinate, y: Coordinate) -> tuple[Coordinate, Coordinate]:
        """The unrounded image: ``grid_placement`` composes displacements with it."""
        if self.mirror:
            y = -y
        return (
            self.dx + self.cos_mag * x - self.sin_mag * y,
            self.dy + self.sin_mag * x + self.cos_mag * y,
        )

    def settled_point(
        self, x: Coordinate, y: Coordinate
    ) -> tuple[Coordinate, Coordinate]:
        """The image of a shape point, rounded for snapping or as a label key."""
        px, py = self.point(x, y)
        return _settle(px), _settle(py)


def grid_placement(item: Any, factor: int) -> GridPlacement:
    """Compose the array member placements from the root down to the shape."""
    placement = GridPlacement()
    angle = Fraction(0)
    mag: Coordinate = 1
    for element in item.path():
        instance = element.inst()
        step = instance.cplx_trans
        x, y = step.disp.x, step.disp.y
        if instance.is_regular_array():
            # specific_cplx_trans() has already combined this member's pitch
            # and the array origin in signed 32-bit source coordinates.
            ia, ib = element.ia(), element.ib()
            x += ia * instance.a.x + ib * instance.b.x
            y += ia * instance.a.y + ib * instance.b.y
        dx, dy = placement.point(x * factor, y * factor)
        if step.angle:
            step_angle = _readback_angle(step.angle)
            angle += -step_angle if placement.mirror else step_angle
        if step.mag != 1:
            mag *= _magnification(step.mag)
        cosine, sine = _rotation(angle)
        placement = GridPlacement(
            mag * cosine, mag * sine, placement.mirror ^ step.is_mirror(), dx, dy, mag
        )
    return placement


def _snap(value: Coordinate) -> int:
    """Round half away from zero, retaining Python's integer range."""
    n, d = value.as_integer_ratio()
    rounded = (2 * abs(n) + d) // (2 * d)
    return -rounded if n < 0 else rounded


class _PathEdge(NamedTuple):
    ux: Fraction
    uy: Fraction
    length: Fraction

    @classmethod
    def between(cls, start: tuple[int, int], end: tuple[int, int]) -> _PathEdge:
        dx, dy = end[0] - start[0], end[1] - start[1]
        square = dx * dx + dy * dy
        root = math.isqrt(square)
        length = Fraction(root)
        if root * root != square:
            with localcontext() as context:
                context.prec = _SERIES_DIGITS
                length = Fraction(Decimal(square).sqrt())
        return cls(dx / length, dy / length, length)

    def offset(
        self, point: tuple[int, int], along: Coordinate, left: Coordinate
    ) -> tuple[Coordinate, Coordinate]:
        return (
            point[0] + self.ux * along - self.uy * left,
            point[1] + self.uy * along + self.ux * left,
        )


def _path_spine(path: Any) -> list[tuple[int, int]]:
    """Keep the endpoints of each straight run, including any turnbacks."""
    points: list[tuple[int, int]] = []
    for p in path.each_point():
        point = (p.x, p.y)
        if points and point == points[-1]:
            continue
        if len(points) >= 2:
            ax, ay = points[-2]
            bx, by = points[-1]
            dx, dy = bx - ax, by - ay
            ex, ey = p.x - bx, p.y - by
            if dx * ey == dy * ex and dx * ex + dy * ey > 0:
                points.pop()
        points.append(point)
    return points


def _path_join(
    corner: tuple[int, int], incoming: _PathEdge, outgoing: _PathEdge, left: Fraction
) -> list[tuple[Coordinate, Coordinate]]:
    """Intersect the offset edges, clipping long miters as KLayout does."""
    cross = incoming.ux * outgoing.uy - incoming.uy * outgoing.ux
    dot = incoming.ux * outgoing.ux + incoming.uy * outgoing.uy
    half_width = abs(left)
    if cross:
        # tan(turn / 2), using the well-conditioned form in each quadrant.
        tangent = cross / (1 + dot) if dot >= 0 else (1 - dot) / cross
        along = -left * tangent
        if along < -min(incoming.length, outgoing.length) - half_width:
            # Short inside edges do not meet. Both offsets return to the spine.
            return [
                incoming.offset(corner, 0, left),
                corner,
                outgoing.offset(corner, 0, left),
            ]
        if along <= half_width:
            return [incoming.offset(corner, along, left)]
    # At a turnback or clipped outside corner each edge extends half a width.
    return [
        incoming.offset(corner, half_width, left),
        outgoing.offset(corner, -half_width, left),
    ]


@lru_cache(maxsize=1)
def _round_cap_profile() -> tuple[tuple[Fraction, Fraction], ...]:
    """KLayout's circumscribed semicircle in the endpoint's tangent frame."""
    import klayout.db as kdb

    unit_circle = kdb.DPath([kdb.DPoint(0, 0)], 2, 1, 1, True).polygon()
    count = unit_circle.num_points_hull() // 2
    half_step = Fraction(90, count)
    radius_divisor, _ = _rotation(half_step)
    profile = []
    for i in range(count):
        cosine, sine = _rotation(90 - (2 * i + 1) * half_step)
        profile.append(
            (Fraction(cosine, radius_divisor), Fraction(sine, radius_divisor))
        )
    return tuple(profile)


def _placed_path_hull(
    path: Any, placement: GridPlacement, factor: int, implicit_caps: tuple[bool, bool]
) -> list[tuple[int, int]]:
    """Build the offset outline in the source frame, then place and snap once."""
    points = _path_spine(path)
    if not points:
        return []
    half_width = Fraction(path.width, 2)
    begin = half_width if implicit_caps[0] else path.bgn_ext
    end = half_width if implicit_caps[1] else path.end_ext
    edges = [_PathEdge.between(a, b) for a, b in pairwise(points)]
    if not edges:
        # KLayout treats a point path as a zero-length horizontal segment.
        edges = [_PathEdge(Fraction(1), Fraction(0), Fraction(0))]
        if path.round:
            # Its round cap has no spine direction. Orient the facets on the
            # comparison axes as for a point path drawn at the placed center.
            dx, dy = placement.point(points[0][0] * factor, points[0][1] * factor)
            placement = GridPlacement(cos_mag=placement.scale, dx=dx, dy=dy)
            points = [(0, 0)]

    cap = _round_cap_profile() if path.round else ((1, 1), (1, -1))
    hull = [edges[0].offset(points[0], -begin * u, -half_width * v) for u, v in cap]
    right = []
    for point, (incoming, outgoing) in zip(points[1:-1], pairwise(edges), strict=True):
        hull.extend(_path_join(point, incoming, outgoing, half_width))
        right.extend(_path_join(point, incoming, outgoing, -half_width))
    hull.extend(edges[-1].offset(points[-1], end * u, half_width * v) for u, v in cap)
    hull.extend(reversed(right))
    return [
        (_snap(x), _snap(y))
        for x, y in (
            placement.settled_point(px * factor, py * factor) for px, py in hull
        )
    ]


def placed_polygon(
    shape: Any,
    placement: GridPlacement,
    factor: int,
    implicit_caps: tuple[bool, bool] = (False, False),
) -> tuple[Any, Bounds | None] | None:
    """Return the snapped polygon and its bounds; keep just the bounds on overflow."""
    import klayout.db as kdb

    def snap_ring(vertices: Any) -> list[tuple[int, int]]:
        ring = []
        for vertex in vertices:
            gx, gy = placement.settled_point(vertex.x * factor, vertex.y * factor)
            ring.append((_snap(gx), _snap(gy)))
        return ring

    if shape.is_path():
        outline = None
        hull = _placed_path_hull(shape.path, placement, factor, implicit_caps)
    else:
        outline = shape.polygon
        if outline is None:
            return None
        hull = snap_ring(outline.each_point_hull())
    if not hull:
        return kdb.Polygon(), None
    xs, ys = zip(*hull, strict=True)
    bounds = min(xs), min(ys), max(xs), max(ys)
    if not fits_coordinates(bounds):
        return None, bounds
    polygon = kdb.Polygon([kdb.Point(x, y) for x, y in hull])
    if outline is not None:
        for hole in range(outline.holes()):
            ring = snap_ring(outline.each_point_hole(hole))
            polygon.insert_hole([kdb.Point(x, y) for x, y in ring])
    return polygon, bounds
