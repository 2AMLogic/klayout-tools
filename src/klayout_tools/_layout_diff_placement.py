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
from typing import Any, NamedTuple

Coordinate = int | Fraction
Bounds = tuple[int, int, int, int]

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
        step = element.specific_cplx_trans()
        dx, dy = placement.point(step.disp.x * factor, step.disp.y * factor)
        if step.angle:
            step_angle = _readback_angle(step.angle)
            angle += -step_angle if placement.mirror else step_angle
        if step.mag != 1:
            mag *= _magnification(step.mag)
        cosine, sine = _rotation(angle)
        placement = GridPlacement(
            mag * cosine, mag * sine, placement.mirror ^ step.is_mirror(), dx, dy
        )
    return placement


def _snap(value: Coordinate) -> int:
    """Round half away from zero, retaining Python's integer range."""
    n, d = value.as_integer_ratio()
    rounded = (2 * abs(n) + d) // (2 * d)
    return -rounded if n < 0 else rounded


def placed_polygon(
    shape: Any, placement: GridPlacement, factor: int
) -> tuple[Any, Bounds | None] | None:
    """Return the snapped polygon and its bounds; keep just the bounds on overflow."""
    import klayout.db as kdb

    if shape.is_path():
        # Form the path outline only after its spine, width and extensions
        # share a unit with the other layout, including for diagonal paths.
        outline = shape.path.to_dtype(factor).polygon()
        factor = 1
    else:
        outline = shape.polygon
    if outline is None:
        return None

    def snap_ring(vertices: Any) -> list[tuple[int, int]]:
        ring = []
        for vertex in vertices:
            x, y = vertex.x, vertex.y
            if isinstance(x, float):  # double-coordinate path outline
                x, y = Fraction(x), Fraction(y)
            gx, gy = placement.settled_point(x * factor, y * factor)
            ring.append((_snap(gx), _snap(gy)))
        return ring

    hull = snap_ring(outline.each_point_hull())
    if not hull:
        return kdb.Polygon(), None
    xs, ys = zip(*hull, strict=True)
    bounds = min(xs), min(ys), max(xs), max(ys)
    if not fits_coordinates(bounds):
        return None, bounds
    polygon = kdb.Polygon([kdb.Point(x, y) for x, y in hull])
    for hole in range(outline.holes()):
        ring = snap_ring(outline.each_point_hole(hole))
        polygon.insert_hole([kdb.Point(x, y) for x, y in ring])
    return polygon, bounds
