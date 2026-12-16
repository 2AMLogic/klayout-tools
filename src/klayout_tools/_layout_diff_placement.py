"""Instance placement in common-grid units for a cross-DBU flattened diff."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any, NamedTuple

Coordinate = int | Fraction
Bounds = tuple[int, int, int, int]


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


def _rotation(angle: Fraction) -> tuple[Coordinate, Coordinate]:
    # Use the same coefficients for equivalent rotations of the coordinate
    # axes. A separate trig call in each quadrant can differ by one float step
    # and make equal, unsnapped label positions distinct.
    quadrant, offset = divmod(angle, 90)
    cosine: Coordinate = 1
    sine: Coordinate = 0
    if offset:
        acute = min(offset, 90 - offset)
        radians = math.radians(acute)
        cosine = Fraction(math.cos(radians))
        if acute == 30:
            # sin(30°) = 1/2. Keep it exact through scale and translation.
            sine = Fraction(1, 2)
        elif acute == 45:
            sine = cosine
        else:
            sine = Fraction(math.sin(radians))
        if offset > 45:
            cosine, sine = sine, cosine
    return ((cosine, sine), (-sine, cosine), (-cosine, -sine), (sine, -cosine))[
        quadrant % 4
    ]


class GridPlacement(NamedTuple):
    """A similarity transform whose displacement is in common-grid units."""

    cos_mag: Coordinate = 1
    sin_mag: Coordinate = 0
    mirror: bool = False
    dx: Coordinate = 0
    dy: Coordinate = 0

    def point(self, x: Coordinate, y: Coordinate) -> tuple[Coordinate, Coordinate]:
        if self.mirror:
            y = -y
        return (
            self.dx + self.cos_mag * x - self.sin_mag * y,
            self.dy + self.sin_mag * x + self.cos_mag * y,
        )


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
            gx, gy = placement.point(x * factor, y * factor)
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
