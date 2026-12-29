"""Octilinear (0/45/90/135 degree) resistor model for ``klt power`` (issue
#11992).

A merged polygon with diagonal edges has no decomposition into axis-aligned
rectangles, so :mod:`klayout_tools.resistor_mesh` cannot model it. This module
models it as a **centreline graph**, for one class of conductor only:

- unbranched (an open path or a closed ring);
- bending only by 45 degrees, as a mitre, at constant width;
- changing width only at a square, symmetric step on a straight stretch;
- every straight run long enough for the centreline estimate to hold.

Every straight *run* -- a rectangle, in one of the four octilinear directions,
whose two long sides are both polygon boundary -- is found by
:mod:`klayout_tools._power_octilinear_segments`. The runs are joined end to
end, the outline of the conductor they describe is rebuilt, and it must match
the polygon to within ``_MATCH`` database units everywhere. That one comparison
refuses every taper, notch, sliver, tab or cut end the runs do not account for.
Each run then becomes two resistors, node to centre to node:
``sheet_resistance * length / perpendicular width``.

A polygon outside the class (:func:`plan_octilinear`'s ``reason``) is refused,
never approximated. All geometry is in database units, and ``klayout.db`` is
imported lazily.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, NamedTuple

from ._power_octilinear_segments import (
    AXES,
    GROW,
    SKEW,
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

# Shortest run, in its own widths: between two bends, or with no bend at all
# (where a shorter one has no evident direction of flow) ...
_MIN_RUN = 1.6
# ... ending in a cap after one bend ...
_MIN_END_RUN = 1.0
# ... and beside a width step, in widths of the wider side.
_MIN_STEP_RUN = 2.0
# How far, in dbu, the metal may differ from the outline of the modelled
# conductor: vertex rounding, as for ``SKEW``.
_MATCH = SKEW + 2


class Plan(NamedTuple):
    """Node positions (dbu), and segments as ``(node index, node index,
    length_dbu, width_dbu)``."""

    nodes: list[Point]
    segments: list[tuple[int, int, float, float]]


def has_diagonal_edges(polygon: kdb.Polygon) -> bool:
    """Whether any edge of ``polygon`` (hull or hole) is not axis-aligned."""
    return any(edge.dx() != 0 and edge.dy() != 0 for edge in polygon.each_edge())


# --- joining the runs -----------------------------------------------------------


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


class _End(NamedTuple):
    """One end of a run: its node, the turn there in degrees (``None`` at a
    cap), and the width of the run it joins."""

    node: int
    turn: int | None
    other_width: float


def _turn(a: Arm, end_a: int, b: Arm, end_b: int) -> int:
    """How far, in degrees, a conductor turns going out of one run's end and
    into another's."""
    leaving = a.k * 45 + (0 if end_a else 180)
    entering = b.k * 45 + (180 if end_b else 0)
    turn = (entering - leaving) % 360
    return min(turn, 360 - turn)


def _crossing(a: Arm, b: Arm) -> Point:
    """Where two runs' centrelines, which are not parallel, cross."""
    (ax, ay), (bx, by) = AXES[a.k], AXES[b.k]
    ca, cb = (a.v0 + a.v1) / 2, (b.v0 + b.v1) / 2
    det = ax * by - ay * bx
    return ((ca * bx - cb * ax) / det, (ca * by - cb * ay) / det)


def _cap(joint: _Joint, arms: list[Arm]) -> Point:
    """A run's free end, carried on by any uncovered metal's area over its
    width (rounding can leave the run a little short of the cap)."""
    index, end = joint.ends[0]
    arm = arms[index]
    reach = sum(piece.area() for piece in joint.pieces) / arm.width
    sign = 1.0 if end else -1.0
    (ax, ay), (x, y) = AXES[arm.k], arm.end_point(end)
    return (x + sign * reach * ax, y + sign * reach * ay)


def _link(joint: _Joint, arms: list[Arm], dbu: float) -> tuple[Point, int | None, str]:
    """``(node, turn, "")`` for two run ends meeting, or a reason not to."""
    (i, end_i), (j, end_j) = joint.ends
    a, b = arms[i], arms[j]
    turn = _turn(a, end_i, b, end_j)
    (x0, y0), (x1, y1) = a.end_point(end_i), b.end_point(end_j)
    node = ((x0 + x1) / 2, (y0 + y1) / 2)
    where = f"near ({node[0] * dbu:.3f}, {node[1] * dbu:.3f}) um"
    if turn == 45:
        if abs(a.width - b.width) > 2 * TOL:
            return node, turn, f"it changes width at a bend {where}"
        return _crossing(a, b), turn, ""
    if turn != 0:
        return (
            node,
            turn,
            (
                f"it turns by {turn} degrees {where}, and only 45-degree bends are "
                "modelled"
            ),
        )
    if abs((a.v0 + a.v1) - (b.v0 + b.v1)) > 2 * _MATCH:
        return node, turn, f"it has a one-sided step or a jog {where}"
    return node, turn, ""


def _chain(
    arms: list[Arm], joints: list[_Joint], dbu: float
) -> tuple[list[Point], dict[tuple[int, int], _End], str]:
    """The node of every joint, and what each run end meets there."""
    nodes: list[Point] = []
    ends: dict[tuple[int, int], _End] = {}
    for joint in joints:
        if not joint.ends:
            return nodes, ends, "part of it is not reached by any straight run"
        if len(joint.ends) > 2:
            x, y = arms[joint.ends[0][0]].end_point(joint.ends[0][1])
            return (
                nodes,
                ends,
                (
                    f"it branches near ({x * dbu:.3f}, {y * dbu:.3f}) um, and "
                    "junctions are not modelled"
                ),
            )
        if len(joint.ends) == 1:
            end = joint.ends[0]
            ends[end] = _End(len(nodes), None, arms[end[0]].width)
            nodes.append(_cap(joint, arms))
            continue
        node, turn, reason = _link(joint, arms, dbu)
        if reason:
            return nodes, ends, reason
        first, second = joint.ends
        ends[first] = _End(len(nodes), turn, arms[second[0]].width)
        ends[second] = _End(len(nodes), turn, arms[first[0]].width)
        nodes.append(node)
    return nodes, ends, ""


def _is_connected(count: int, ends: dict[tuple[int, int], _End]) -> bool:
    groups = UnionFind(range(count))
    for (index, end), link in ends.items():
        if end == 0:
            groups.union(link.node, ends[index, 1].node)
    return len({groups.find(node) for node in range(count)}) == 1


def _outline_matches(
    polygon: kdb.Polygon,
    arms: list[Arm],
    nodes: list[Point],
    ends: dict[tuple[int, int], _End],
) -> bool:
    """Whether the conductor the runs describe -- each drawn node to node on its
    own centreline, with a mitre at each bend -- is the polygon."""
    import klayout.db as kdb

    built = kdb.Region()

    def draw(points: list[Point], width: float) -> None:
        line = [kdb.Point(round(x), round(y)) for x, y in points]
        built.insert(kdb.Path(line, round(width)).polygon())

    halves: dict[int, list[tuple[Point, float]]] = {}
    for index, arm in enumerate(arms):
        ax, ay = AXES[arm.k]
        line = []
        for end in (0, 1):
            x, y = nodes[ends[index, end].node]
            line.append(arm.point(x * ax + y * ay, (arm.v0 + arm.v1) / 2))
        draw(line, arm.width)
        middle = ((line[0][0] + line[1][0]) / 2, (line[0][1] + line[1][1]) / 2)
        for end in (0, 1):
            if ends[index, end].turn == 45:
                halves.setdefault(ends[index, end].node, []).append((middle, arm.width))
    for node, ((before, width), (after, _)) in halves.items():
        draw([before, nodes[node], after], width)
    built.merge()
    metal = kdb.Region(polygon)
    return (built.sized(-int(_MATCH)) - metal).is_empty() and (
        metal.sized(-int(_MATCH)) - built
    ).is_empty()


def _short_run_reason(
    arms: list[Arm],
    nodes: list[Point],
    ends: dict[tuple[int, int], _End],
    dbu: float,
) -> str | None:
    for index, arm in enumerate(arms):
        first, last = ends[index, 0], ends[index, 1]
        ax, ay = AXES[arm.k]
        (x0, y0), (x1, y1) = nodes[first.node], nodes[last.node]
        length = abs((x1 - x0) * ax + (y1 - y0) * ay)
        bends = [first.turn, last.turn].count(45)
        needed = arm.width * (_MIN_END_RUN if bends == 1 else _MIN_RUN)
        for end in (first, last):
            if end.turn == 0:
                needed = max(needed, _MIN_STEP_RUN * max(arm.width, end.other_width))
        if length < needed - _MATCH:
            return (
                f"a straight run {length * dbu:.3f} um long and "
                f"{arm.width * dbu:.3f} um wide is shorter than the "
                f"{needed * dbu:.3f} um its ends need for the centreline estimate"
            )
    return None


# --- the plan -----------------------------------------------------------------


def _segments(arms: list[Arm], ends: dict[tuple[int, int], _End], plan: Plan) -> None:
    """Each arm as two half edges about a centre node (as the Manhattan mesh
    gives every rectangle one, so a pad or a load part-way along can attach
    there). Its length is the node-to-node distance along the arm's own axis --
    the centreline length when the nodes lie on the centreline."""
    for index, arm in enumerate(arms):
        a, b = ends[index, 0].node, ends[index, 1].node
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
    joints = _joints(arms, _leftovers(polygon, arms))
    nodes, ends, reason = _chain(arms, joints, dbu)
    if reason:
        return None, reason
    if not _is_connected(len(nodes), ends):
        return None, (
            "its straight runs do not join into one conductor (the metal between "
            "them is too thin or irregular to model)"
        )
    if not _outline_matches(polygon, arms, nodes, ends):
        return None, (
            "its outline is not that of its straight runs joined by 45-degree "
            "mitres and square steps (a taper, notch, tab, or chamfered or "
            "slanted end)"
        )
    short = _short_run_reason(arms, nodes, ends, dbu)
    if short is not None:
        return None, short
    plan = Plan(nodes, [])
    _segments(arms, ends, plan)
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
