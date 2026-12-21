"""Pure geometry for the ``spiral_inductor`` generator (issues #10068, #10069).

A single-ended planar spiral on the resolved PDK family's top metal: a
constant-width winding running from the ``PLUS`` terminal inward, whose
inner end lands on a multi-cut via to the ``MINUS`` underpass one metal
below, which leaves straight down under the winding to the ``MINUS``
terminal. Both terminals end on the cell's bottom edge (``y = 0``), so the
cell's bounding box is exactly ``outer_diameter_um`` square.

The centreline is an inward-wound square spiral -- nested squares inset by
``width + spacing`` a turn -- starting at the bottom-left corner and heading
north; the ``octagonal`` shape cuts every corner with a 45-degree leg of one
uniform size. A cut corner fills in the inner side of its turn, so an
octagonal winding's innermost leg is shortened just enough to keep
``spacing`` from the enclosing turn's corner (:func:`innermost_trim`);
otherwise the innermost end would sit closer than ``spacing`` to it. The
winding is one closed outline, built here in micrometres with every vertex on
the manufacturing grid and every edge on a multiple of 45 degrees, which is
the single constant-width trace ``klt mom``'s PEEC path reads as drawn
(``docs/cli/mom.md``, "Windings with 45-degree segments"). A 45-degree leg's
two sides are lines ``x - y = c`` whose intercepts can only be put on grid by
rounding, so its width differs from an axis leg's by at most one grid step.

Everything here is plain Python: no ``klayout`` and no ``gen`` import, so the
PCell and the describe/validate callbacks share one implementation. Only the
functions that raise reach into ``gen_base`` for :class:`GenError`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

Point = tuple[float, float]
Box = tuple[float, float, float, float]
Line = tuple[float, float, float]

SHAPES = ("square", "octagonal")

#: ``turns`` resolution: one leg of the underlying square spiral is a
#: quarter turn, so any quarter-turn count puts the inner end on a leg.
TURNS_STEP = 0.25
MIN_TURNS = 1.0
MAX_TURNS = 16.0

#: Most via cuts per side of the underpass landing.
MAX_VIA_CUTS_PER_SIDE = 8

_SQRT2 = math.sqrt(2.0)

#: The nested square's leg directions from the ``PLUS`` terminal: north
#: up the left side, then clockwise inward.
_DIRECTIONS = ((0.0, 1.0), (1.0, 0.0), (0.0, -1.0), (-1.0, 0.0))


@dataclass(frozen=True)
class SpiralRules:
    """Deck-derived layers and constants (um) one spiral is drawn with."""

    winding: tuple[int, int]
    underpass: tuple[int, int]
    via: tuple[int, int]
    via_cut_um: float
    via_space_um: float
    via_enclosure_um: float
    grid_um: float


def _sub(a: Point, b: Point) -> Point:
    return (a[0] - b[0], a[1] - b[1])


def _unit(d: Point) -> Point:
    n = math.hypot(*d)
    return (d[0] / n, d[1] / n)


def snap_up(value: float, grid: float) -> float:
    """``value`` rounded up to a multiple of ``grid`` (a float-safe ceil)."""
    return math.ceil(value / grid - 1e-9) * grid


def snap_down(value: float, grid: float) -> float:
    return math.floor(value / grid + 1e-9) * grid


def on_grid(value: float, grid: float) -> bool:
    count = value / grid
    return abs(count - round(count)) <= 1e-9


def square_centreline(lengths: list[float], start: Point) -> list[Point]:
    """Follow the decreasing, positive leg lengths clockwise from PLUS."""
    x, y = start
    points = [start]
    for i, length in enumerate(lengths):
        dx, dy = _DIRECTIONS[i % 4]
        x, y = x + dx * length, y + dy * length
        points.append((x, y))
    return points


def chamfer(points: list[Point], cut_um: float) -> list[Point]:
    """``points`` with every interior corner cut by a 45-degree leg whose
    axis-aligned legs are ``cut_um`` long."""
    out = [points[0]]
    for i in range(1, len(points) - 1):
        d_in = _unit(_sub(points[i], points[i - 1]))
        d_out = _unit(_sub(points[i + 1], points[i]))
        out.append((points[i][0] - cut_um * d_in[0], points[i][1] - cut_um * d_in[1]))
        out.append((points[i][0] + cut_um * d_out[0], points[i][1] + cut_um * d_out[1]))
    out.append(points[-1])
    return out


def corner_cut(lengths: list[float], width_um: float, grid_um: float) -> float:
    """One 45-degree corner cut for every corner of an octagonal winding: a
    regular octagon's share (``1 - 1/sqrt(2)``) of its shortest leg, capped so
    every straight leg stays at least a width long. The cut is the same at
    every corner because consecutive turns' diagonals then sit ``pitch *
    sqrt(2)`` apart; cuts shrinking with the turn would bring them closer
    (``(2 * pitch - cut difference) / sqrt(2)``)."""
    share = 1.0 - 1.0 / _SQRT2
    cut = min(share * min(lengths[1:]), (min(lengths[1:-1]) - width_um) / 2.0)
    return snap_down(cut, grid_um)


def polyline_length(points: list[Point]) -> float:
    return sum(math.dist(a, b) for a, b in zip(points[:-1], points[1:], strict=True))


def _is_axis(d: Point) -> bool:
    return d[0] == 0.0 or d[1] == 0.0


def _side_line(p: Point, d: Point, offset: float) -> Line:
    """The line ``nx * x + ny * y = c`` offset ``offset`` to the left of the
    leg of direction ``d`` through ``p``."""
    nx, ny = -d[1], d[0]
    return (nx, ny, nx * p[0] + ny * p[1] + offset)


def _intersect(a: Line, b: Line) -> Point:
    det = a[0] * b[1] - a[1] * b[0]
    return (
        (a[2] * b[1] - a[1] * b[2]) / det,
        (a[0] * b[2] - a[2] * b[0]) / det,
    )


def _signed_area(polygon: list[Point]) -> float:
    return (
        sum(
            a[0] * b[1] - b[0] * a[1]
            for a, b in zip(polygon, polygon[1:] + polygon[:1], strict=True)
        )
        / 2.0
    )


def _on_grid_point(p: Point, grid: float) -> Point:
    return (round(p[0] / grid) * grid, round(p[1] / grid) * grid)


def trace_outline(points: list[Point], half_um: float, grid_um: float) -> list[Point]:
    """Closed, counter-clockwise outline of the constant-width trace along
    ``points`` with square-cut ends: each leg offset ``half_um`` to both
    sides with mitered joins. A 45-degree leg's offset is rounded so its
    side lines' intercepts are multiples of ``grid_um``."""
    last = len(points) - 1
    dirs = [_unit(_sub(points[i + 1], points[i])) for i in range(last)]
    offsets = [
        half_um if _is_axis(d) else snap_up(half_um * _SQRT2, grid_um) / _SQRT2
        for d in dirs
    ]
    normals = [(-d[1], d[0]) for d in dirs]

    def side(sign: float) -> list[Point]:
        lines = [_side_line(points[i], dirs[i], sign * offsets[i]) for i in range(last)]
        out: list[Point] = []
        p, n, o = points[0], normals[0], offsets[0]
        out.append((p[0] + sign * o * n[0], p[1] + sign * o * n[1]))
        out.extend(_intersect(lines[i - 1], lines[i]) for i in range(1, last))
        p, n, o = points[last], normals[last - 1], offsets[last - 1]
        out.append((p[0] + sign * o * n[0], p[1] + sign * o * n[1]))
        return out

    polygon = [_on_grid_point(p, grid_um) for p in side(1.0) + side(-1.0)[::-1]]
    return polygon if _signed_area(polygon) > 0.0 else polygon[::-1]


def polygon_area(polygon: list[Point]) -> float:
    return abs(_signed_area(polygon))


def via_array_extent(cuts_per_side: int, rules: SpiralRules) -> float:
    """Half the side of an ``n x n`` via array."""
    count = cuts_per_side
    return (count * rules.via_cut_um + (count - 1) * rules.via_space_um) / 2.0


def via_cuts_per_side(rules: SpiralRules, width_um: float, last_leg_um: float) -> int:
    """The most cuts a side of a square via array may hold inside the last
    leg of the winding: every cut enclosed by ``via_enclosure_um`` on all
    four sides, with the array centred half a width from the leg's end. ``0``
    when a multi-cut landing (at least 2x2) cannot fit."""
    for count in range(MAX_VIA_CUTS_PER_SIDE, 1, -1):
        half = via_array_extent(count, rules)
        if (
            half + rules.via_enclosure_um <= width_um / 2.0 + 1e-9
            and last_leg_um + 1e-9 >= width_um + half
        ):
            return count
    return 0


def via_array(centre: Point, cuts_per_side: int, rules: SpiralRules) -> list[Box]:
    """``n x n`` via cuts centred on ``centre``, the lower-left cut snapped to
    the grid so every cut edge is on grid."""
    cut, pitch = rules.via_cut_um, rules.via_cut_um + rules.via_space_um
    half = via_array_extent(cuts_per_side, rules)
    x0 = snap_up(centre[0] - half, rules.grid_um)
    y0 = snap_up(centre[1] - half, rules.grid_um)
    return [
        (x0 + i * pitch, y0 + j * pitch, x0 + i * pitch + cut, y0 + j * pitch + cut)
        for j in range(cuts_per_side)
        for i in range(cuts_per_side)
    ]


def _turn(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _foot(p: Point, e0: Point, e1: Point) -> Point:
    ex, ey = e1[0] - e0[0], e1[1] - e0[1]
    span = ex * ex + ey * ey
    t = (
        0.0
        if span == 0.0
        else max(0.0, min(1.0, ((p[0] - e0[0]) * ex + (p[1] - e0[1]) * ey) / span))
    )
    return (e0[0] + t * ex, e0[1] + t * ey)


def _closest_approach(a: Point, b: Point, c: Point, d: Point) -> tuple[Point, Point]:
    candidates = (
        (a, _foot(a, c, d)),
        (b, _foot(b, c, d)),
        (_foot(c, a, b), c),
        (_foot(d, a, b), d),
    )
    return min(candidates, key=lambda pq: math.dist(*pq))


def _on_boundary(point: Point, edges: list[tuple[Point, Point]]) -> bool:
    return any(math.dist(point, _foot(point, a, b)) <= 1e-9 for a, b in edges)


def _inside(point: Point, polygon: list[Point]) -> bool:
    x, y = point
    crossings = 0
    for (x0, y0), (x1, y1) in zip(polygon, polygon[1:] + polygon[:1], strict=True):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            crossings += 1
    return crossings % 2 == 1


def min_facing_gap(polygon: list[Point], only: tuple[int, ...] | None = None) -> float:
    """Narrowest gap of empty space between two non-adjacent edges of a
    closed outline -- what a same-layer spacing check measures across a notch
    -- or ``-1.0`` if two edges cross or touch. Edges whose closest approach runs
    through the outline itself (across a convex corner) do not face. ``only``
    restricts the first edge of each pair to those indices."""
    n = len(polygon)
    edges = list(zip(polygon, polygon[1:] + polygon[:1], strict=True))
    boxes = [
        (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
        for a, b in edges
    ]
    best = math.inf
    for i in only if only is not None else range(n):
        x0, y0, x1, y1 = boxes[i]
        for j in range(n):
            if only is None and j <= i:
                continue
            if abs(i - j) == 1 or (i, j) in ((0, n - 1), (n - 1, 0)):
                continue
            u0, v0, u1, v1 = boxes[j]
            if x1 + best <= u0 or u1 + best <= x0 or y1 + best <= v0 or v1 + best <= y0:
                continue
            a, b, c, d = *edges[i], *edges[j]
            if (
                _turn(a, b, c) * _turn(a, b, d) < 0.0
                and _turn(c, d, a) * _turn(c, d, b) < 0.0
            ):
                return -1.0
            p, q = _closest_approach(a, b, c, d)
            if math.dist(p, q) <= 1e-9 and not {a, b} & {c, d}:
                return -1.0  # edges that share no vertex touch
            mid = ((p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0)
            if (
                math.dist(p, q) < best
                and not _on_boundary(mid, edges)
                and not _inside(mid, polygon)
            ):
                best = math.dist(p, q)
    return -1.0 if best == math.inf else best


def shorten_last_leg(points: list[Point], by_um: float) -> list[Point]:
    """``points`` with its last vertex moved back along the last leg."""
    back = _unit(_sub(points[-2], points[-1]))
    return points[:-1] + [
        (points[-1][0] + back[0] * by_um, points[-1][1] + back[1] * by_um)
    ]


def innermost_trim(
    square: list[Point], cut_um: float, params: dict[str, Any], rules: SpiralRules
) -> float:
    """How far to shorten an octagonal winding's last leg so its end keeps
    ``spacing_um`` of empty space from the enclosing turn's 45-degree corner:
    the smallest grid multiple that does, ``0.0`` if none is needed, or
    ``-1.0`` if even leaving only a width of leg cannot."""
    half = params["width_um"] / 2.0
    grid = rules.grid_um
    room = math.dist(square[-2], square[-1]) - cut_um - params["width_um"]

    if room < -1e-9:
        return -1.0

    def gap(steps: int) -> float:
        points = chamfer(shorten_last_leg(square, steps * grid), cut_um)
        cap = len(points) - 1
        return min_facing_gap(
            trace_outline(points, half, grid), only=(cap - 1, cap, cap + 1)
        )

    low, high = 0, int(math.floor(room / grid + 1e-9))
    wanted = params["spacing_um"] - 1e-9
    if gap(low) >= wanted:
        return 0.0
    if gap(high) < wanted:
        return -1.0
    while high - low > 1:
        mid = (low + high) // 2
        if gap(mid) >= wanted:
            high = mid
        else:
            low = mid
    return high * grid


def landing_cuts(params: dict[str, Any], rules: SpiralRules, usable_um: float) -> int:
    """Cuts per side of the via landing in a winding leg ``usable_um`` long;
    raises :class:`GenError` when not even a multi-cut 2x2 array fits, saying
    whether the width or the leg is too short."""
    from .gen_base import GenError

    width = params["width_um"]
    count = via_cuts_per_side(rules, width, usable_um)
    if count:
        return count
    half_array = via_array_extent(2, rules)
    min_width = 2 * (half_array + rules.via_enclosure_um)
    if width + 1e-9 < min_width:
        raise GenError(
            f"generator 'spiral_inductor': params.width_um {width:g} cannot "
            "enclose a 2x2 underpass via; use a width of at least "
            f"{snap_up(min_width, 2 * rules.grid_um):g} um"
        )
    raise GenError(
        f"generator 'spiral_inductor': params.turns {params['turns']:g} leaves the "
        f"innermost leg {usable_um:g} um long, too short for the underpass via "
        f"(2x2 cuts need a leg at least {width + half_array:g} um); use fewer "
        "turns or a larger outer_diameter_um"
    )


def octagonal_centreline(
    square: list[Point],
    lengths: list[float],
    params: dict[str, Any],
    rules: SpiralRules,
) -> tuple[list[Point], float, float, float]:
    """A winding's octagonal centreline -- ``square`` with every corner cut --
    with its corner cut, innermost trim and the usable length of its last
    leg; raises :class:`GenError` when there is no room for 45-degree corners
    or the innermost end cannot keep ``spacing_um`` from the enclosing turn."""
    from .gen_base import GenError

    width, grid = params["width_um"], rules.grid_um
    corner = corner_cut(lengths, width, grid)
    if corner <= 0.0:
        raise GenError(
            "generator 'spiral_inductor': shape 'octagonal' has no room for "
            f"45-degree corners at turns {params['turns']} and "
            f"outer_diameter_um {params['outer_diameter_um']:g} (every leg would "
            "be shorter than width_um); use fewer turns, a larger "
            "outer_diameter_um or shape 'square'"
        )
    trim = innermost_trim(square, corner, params, rules)
    if trim < 0.0:
        raise GenError(
            "generator 'spiral_inductor': shape 'octagonal' cannot keep "
            f"spacing_um {params['spacing_um']:g} between the innermost leg and "
            f"the enclosing turn at turns {params['turns']} and "
            f"outer_diameter_um {params['outer_diameter_um']:g}; use fewer turns, "
            "a larger outer_diameter_um or shape 'square'"
        )
    return (
        chamfer(shorten_last_leg(square, trim), corner),
        corner,
        trim,
        (lengths[-1] - corner - trim),
    )


def landing_centre(points: list[Point], half_um: float) -> Point:
    """The centre of a via landing a half width back from ``points``' end."""
    back = _unit(_sub(points[-2], points[-1]))
    return (points[-1][0] + back[0] * half_um, points[-1][1] + back[1] * half_um)


def spiral_inductor_layout(
    params: dict[str, Any], rules: SpiralRules
) -> dict[str, Any]:
    """Draw one spiral in micrometres with its bounding box at the origin.

    ``topology`` ``single`` (the default) draws the single-ended winding and
    returns the winding outline, the underpass outline, the via cut boxes,
    the winding centreline (all in um), the via count a side, the corner cut,
    the innermost leg's trim and the two terminals, ``(x, y)`` each.
    ``symmetric_ct`` (:mod:`.gen_spiral_inductor_symmetric`) returns the same
    reading for two mirror-image half-windings and their centre tap. Either
    raises :class:`GenError` when a winding or multi-cut via landing cannot
    fit, or an octagonal winding has no room for 45-degree corners or for
    ``spacing_um`` at its innermost end.
    """
    if params.get("topology", "single") != "single":
        from .gen_spiral_inductor_symmetric import symmetric_layout

        return symmetric_layout(params, rules)

    from .gen_base import GenError

    width = float(params["width_um"])
    grid = rules.grid_um
    diameter = round(params["outer_diameter_um"] / grid)
    width_steps = round(width / grid)
    pitch = width_steps + round(params["spacing_um"] / grid)
    side = diameter - width_steps
    turns = float(params["turns"])
    inner = diameter - 2 * (width_steps + (turns - 1) * pitch)
    legs = round(turns * 4)
    lengths = [(side - pitch * (i // 2)) * grid for i in range(legs)]
    # lengths[-2] is the centreline gap between the last leg and the turn
    # across the opening, which must be a full pitch to keep spacing_um.
    if inner <= 0 or lengths[-1] <= 0 or lengths[-2] < pitch * grid - 1e-9:
        raise GenError(
            f"generator 'spiral_inductor': params.turns {turns:g} leaves no room "
            "for the inner opening or final leg (the innermost leg must keep "
            "spacing_um from the turn across the opening); use fewer turns or a "
            "larger outer_diameter_um"
        )
    lead = width / 2.0
    lengths[0] += lead
    square = square_centreline(lengths, (lead, 0.0))
    centreline, corner, trim, usable = square, 0.0, 0.0, lengths[-1]
    if params["shape"] == "octagonal":
        centreline, corner, trim, usable = octagonal_centreline(
            square, lengths, params, rules
        )
    count = landing_cuts(params, rules, usable)
    via_centre = landing_centre(centreline, lead)
    cuts_boxes = via_array(via_centre, count, rules)
    top = snap_up(
        max(box[3] for box in cuts_boxes) + rules.via_enclosure_um, rules.grid_um
    )
    half = width / 2.0
    return {
        "winding": trace_outline(centreline, half, rules.grid_um),
        "underpass": [
            (via_centre[0] - half, 0.0),
            (via_centre[0] + half, 0.0),
            (via_centre[0] + half, top),
            (via_centre[0] - half, top),
        ],
        "via": cuts_boxes,
        "via_centre": via_centre,
        "centreline": centreline,
        "via_cuts_per_side": count,
        "inner_diameter_um": inner * grid,
        "corner_cut_um": corner,
        "innermost_trim_um": trim,
        "plus": centreline[0],
        "minus": (via_centre[0], 0.0),
    }
