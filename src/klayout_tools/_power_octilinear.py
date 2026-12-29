"""Octilinear (0/45/90/135 degree) resistor model for ``klt power`` (issue
#11992).

A merged polygon with diagonal edges has no decomposition into axis-aligned
rectangles, so :mod:`klayout_tools.resistor_mesh` cannot model it. This module
models it as a **centreline graph** instead:

1. every straight, constant-width *segment* -- a rectangle, in one of the four
   octilinear directions, whose two long sides are both polygon boundary -- is
   found by a trapezoidal sweep of the polygon in that direction;
2. what the segments do not cover (mitre wedges, T and cross junctions, tapers,
   chamfered ends) is lumped into one node per junction, placed where the
   adjoining centrelines meet;
3. each segment becomes two resistors along its centreline, node to centre to
   node: ``sheet_resistance * length / perpendicular width``.

For a constant-width mitred path this is exactly the centreline estimate. A
polygon the model cannot cover (:func:`plan_octilinear`'s ``reason``) is
refused, never approximated by a bounding box.

Step 1 lives in :mod:`klayout_tools._power_octilinear_segments`; this module
does the rest. All geometry is in database units, and ``klayout.db`` is
imported lazily.
"""

from __future__ import annotations

import itertools
import math
from typing import TYPE_CHECKING, NamedTuple

from ._power_octilinear_segments import (
    AXES,
    GROW,
    PROBE,
    TOL,
    Arm,
    Edge,
    Point,
    angle_reason,
    convex_overlap,
    find_segments,
    kdb_polygon,
    outline,
    ring_edges,
    rings_of,
)
from ._unionfind import UnionFind

if TYPE_CHECKING:
    import klayout.db as kdb

# A junction may reach this many (widest adjoining) widths from its node.
_MAX_REACH = 1.5
# At a junction the metal may not narrow below this fraction of the narrower of
# two segments meeting there: no edge would carry that waist.
_MIN_WAIST = 0.9


class Plan(NamedTuple):
    """Node positions (dbu), and segments as ``(node index, node index,
    length_dbu, width_dbu)``."""

    nodes: list[Point]
    segments: list[tuple[int, int, float, float]]


def has_diagonal_edges(polygon: kdb.Polygon) -> bool:
    """Whether any edge of ``polygon`` (hull or hole) is not axis-aligned."""
    return any(edge.dx() != 0 and edge.dy() != 0 for edge in polygon.each_edge())


# --- junctions ----------------------------------------------------------------


def _leftovers(polygon: kdb.Polygon, arms: list[Arm]) -> list[kdb.Polygon]:
    """The connected pieces of ``polygon`` no segment covers, rounding slivers
    (mean thickness below ``GROW``) dropped."""
    import klayout.db as kdb

    covered = kdb.Region()
    for arm in arms:
        covered.insert(kdb_polygon(arm.corners(GROW)))
    rest = (kdb.Region(polygon) - covered).merged()
    return [p for p in rest.each() if 2 * p.area() > GROW * p.perimeter()]


class _Joint(NamedTuple):
    """What shares one node: segment ends ``(arm index, 0|1)`` and the
    uncovered pieces between them."""

    ends: list[tuple[int, int]]
    pieces: list[kdb.Polygon]


def _joints(arms: list[Arm], pieces: list[kdb.Polygon]) -> list[_Joint]:
    """Group segment ends and uncovered pieces by what touches what."""
    import klayout.db as kdb

    first_piece = 2 * len(arms)
    groups = UnionFind(range(first_piece + len(pieces)))
    regions = [kdb.Region(piece) for piece in pieces]
    boxes = [piece.bbox() for piece in pieces]
    outlines = [outline(arm.corners(), arm.k) for arm in arms]
    for index, arm in enumerate(arms):
        for end in (0, 1):
            probe = outline(arm.probe(end), arm.k)
            shape = kdb_polygon(probe.points)
            probe_region, probe_box = kdb.Region(shape), shape.bbox()
            for number, region in enumerate(regions):
                if (
                    boxes[number].touches(probe_box)
                    and not (probe_region & region).is_empty()
                ):
                    groups.union(2 * index + end, first_piece + number)
            for number, other in enumerate(outlines):
                if number != index and convex_overlap(probe, other):
                    near = _nearer_end(arms[number], arm.end_point(end))
                    groups.union(2 * index + end, 2 * number + near)
    joints: dict[int, _Joint] = {}
    for item in range(first_piece + len(pieces)):
        joint = joints.setdefault(groups.find(item), _Joint([], []))
        if item < first_piece:
            joint.ends.append(divmod(item, 2))
        else:
            joint.pieces.append(pieces[item - first_piece])
    return list(joints.values())


def _nearer_end(arm: Arm, point: Point) -> int:
    return min((0, 1), key=lambda end: math.dist(arm.end_point(end), point))


def _meeting_point(joint: _Joint, arms: list[Arm], polygon: kdb.Polygon) -> Point:
    """Where a joint's node sits. A lone end (a chamfered or slanted cap) is
    carried on by the cap's area over its width. Otherwise it is the point
    closest to every adjoining centreline (least squares), which for parallel
    centrelines (a step or taper) is midway between their ends -- as is the
    result when that point falls outside the metal."""
    import klayout.db as kdb

    points = [arms[i].end_point(end) for i, end in joint.ends]
    if len(joint.ends) == 1:
        index, end = joint.ends[0]
        arm = arms[index]
        reach = sum(piece.area() for piece in joint.pieces) / arm.width
        sign = 1.0 if end else -1.0
        ax, ay = AXES[arm.k]
        return (points[0][0] + sign * reach * ax, points[0][1] + sign * reach * ay)
    mx = sum(p[0] for p in points) / len(points)
    my = sum(p[1] for p in points) / len(points)
    # A small pull towards the mean settles the direction parallel lines leave
    # free.
    a = c = 1e-6
    b = x = y = 0.0
    for (index, _), (px, py) in zip(joint.ends, points, strict=True):
        ax, ay = AXES[arms[index].k]
        pxx, pxy, pyy = 1 - ax * ax, -ax * ay, 1 - ay * ay
        a, b, c = a + pxx, b + pxy, c + pyy
        x += pxx * (px - mx) + pxy * (py - my)
        y += pxy * (px - mx) + pyy * (py - my)
    det = a * c - b * b
    qx, qy = mx + (c * x - b * y) / det, my + (a * y - b * x) / det
    if polygon.inside(kdb.Point(round(qx), round(qy))):
        return (qx, qy)
    return (mx, my)


def _is_compact(joint: _Joint, arms: list[Arm], node: Point) -> bool:
    """Whether a joint is small enough to be lumped into one node."""
    widest = max(arms[i].width for i, _ in joint.ends)
    centre = arms[joint.ends[0][0]].end_point(joint.ends[0][1])
    if len(joint.ends) > 1:
        centre = node
    reach = [arms[i].end_point(end) for i, end in joint.ends]
    for piece in joint.pieces:
        reach.extend(point for ring in rings_of(piece) for point in ring)
    limit = _MAX_REACH * widest + PROBE
    return all(math.dist(point, centre) <= limit for point in reach)


# --- waists -------------------------------------------------------------------


def _centreline(arm: Arm) -> kdb.Region:
    import klayout.db as kdb

    middle = (arm.v0 + arm.v1) / 2
    line = arm._replace(v0=middle - TOL, v1=middle + TOL)
    return kdb.Region(kdb_polygon(line.corners()))


def _waist_reason(
    polygon: kdb.Polygon, joint: _Joint, arms: list[Arm], dbu: float
) -> str | None:
    """Refuse a junction that necks: for every two segments meeting there, a
    disc ``_MIN_WAIST`` of the narrower one's width must be able to pass from
    one to the other (the polygon shrunk by its radius keeps them connected).
    A narrower way through would be carried by no edge, so neither its
    resistance nor its EM limit would be seen."""
    import klayout.db as kdb

    widest = max(arms[i].width for i, _ in joint.ends)
    spots = [arms[i].end_point(end) for i, end in joint.ends]
    for piece in joint.pieces:
        spots.extend(point for ring in rings_of(piece) for point in ring)
    xs, ys = [x for x, _ in spots], [y for _, y in spots]
    # Wide enough that shrinking from the window's own edges stays clear.
    window = kdb.Box(
        round(min(xs) - 2 * widest),
        round(min(ys) - 2 * widest),
        round(max(xs) + 2 * widest),
        round(max(ys) + 2 * widest),
    )
    local = kdb.Region(polygon) & kdb.Region(window)
    lines = [_centreline(arms[i]) for i, _ in joint.ends]
    for a, b in itertools.combinations(range(len(joint.ends)), 2):
        narrower = min(arms[joint.ends[n][0]].width for n in (a, b))
        radius = int(_MIN_WAIST * narrower / 2 - 2 * TOL)
        if radius <= 0:
            continue
        # Sizing mode 1 cuts corners at 45 degrees, close to a disc's sweep.
        shrunk = local.sized(-radius, 1).merged()
        parts = [kdb.Region(part) for part in shrunk.each()]
        reached = [
            {n for n, part in enumerate(parts) if not (part & lines[end]).is_empty()}
            for end in (a, b)
        ]
        # A stub too short to survive the shrinking cannot be judged.
        if all(reached) and not reached[0] & reached[1]:
            return (
                f"it necks, at a junction, below {_MIN_WAIST * narrower * dbu:.3f} "
                f"um between segments at least {narrower * dbu:.3f} um wide, which "
                "no segment models"
            )
    return None


# --- the plan -----------------------------------------------------------------


def _segments(arms: list[Arm], node_of: dict[tuple[int, int], int], plan: Plan) -> None:
    """Each arm as two half edges about a centre node (as the Manhattan mesh
    gives every rectangle one, so a pad or a load part-way along can attach
    there). Its length is the node-to-node distance along the arm's own axis --
    the centreline length when the nodes lie on the centreline."""
    for index, arm in enumerate(arms):
        a, b = node_of[index, 0], node_of[index, 1]
        if a == b:
            continue  # both ends at one junction: lumped with it
        ax, ay = AXES[arm.k]
        (x0, y0), (x1, y1) = plan.nodes[a], plan.nodes[b]
        length = abs((x1 - x0) * ax + (y1 - y0) * ay)
        centre = len(plan.nodes)
        plan.nodes.append(((x0 + x1) / 2, (y0 + y1) / 2))
        plan.segments.append((a, centre, length / 2, arm.width))
        plan.segments.append((centre, b, length / 2, arm.width))


def _build(
    polygon: kdb.Polygon, edges: list[Edge], dbu: float
) -> tuple[Plan | None, str | None]:
    arms = find_segments(edges)
    if not arms:
        return None, "it has no straight constant-width segment"
    plan = Plan([], [])
    node_of: dict[tuple[int, int], int] = {}
    for joint in _joints(arms, _leftovers(polygon, arms)):
        if not joint.ends:
            return None, "part of it is not reached by any straight segment"
        node = _meeting_point(joint, arms, polygon)
        if not _is_compact(joint, arms, node):
            return None, (
                f"it has a region near ({node[0] * dbu:.3f}, {node[1] * dbu:.3f}) "
                "um too large, for the widths meeting there, to lump into one node"
            )
        reason = _waist_reason(polygon, joint, arms, dbu)
        if reason is not None:
            return None, reason
        for end in joint.ends:
            node_of[end] = len(plan.nodes)
        plan.nodes.append(node)
    _segments(arms, node_of, plan)
    return plan, None


def plan_octilinear(
    polygon: kdb.Polygon, max_cells: int, dbu: float
) -> tuple[Plan | None, str | None]:
    """``(plan, None)`` for a merged polygon with diagonal edges, or ``(None,
    reason)`` when the centreline model cannot cover it. ``max_cells`` caps
    the polygon's vertex count, which bounds the sweep as it does the Manhattan
    grid."""
    rings = rings_of(polygon)
    vertices = sum(len(ring) for ring in rings)
    if vertices > max_cells:
        return None, (
            f"modelling its {vertices} vertices is over this build's "
            f"{max_cells}-mesh-cell cap (MAX_DECOMPOSITION_CELLS)"
        )
    edges = ring_edges(rings)
    reason = angle_reason(edges)
    plan = None
    if reason is None:
        plan, reason = _build(polygon, edges, dbu)
    if plan is None:
        reason = (
            "it is not axis-aligned (Manhattan) and the octilinear model cannot "
            f"cover it: {reason}"
        )
    return plan, reason
