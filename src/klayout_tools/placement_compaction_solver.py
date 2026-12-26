"""The per-axis longest-path compaction and the alternating X/Y search that
drives it (issue #11306).

:func:`compact_axis` turns one axis of a :class:`CompactionProblem` into a
difference-constraint graph and takes the longest path from the anchor; the
public entry point in :mod:`klayout_tools.placement_compaction` alternates the
two axes through :func:`run`. Split from the entry point to keep each module
under the file-size ceiling.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .placement_compaction_constraints import (
    AXES,
    AXIS_INDEX,
    PERPENDICULAR,
    Box,
    CompactionProblem,
    Infeasible,
    PlacementCandidate,
    Pos,
    active,
    extent,
    high,
    key,
    low,
    separation,
    snap_up,
)
from .placement_compaction_symmetry import group_offsets

_Edge = tuple[int, int, int, str]


class Graph:
    """The difference-constraint graph of one axis pass. Node 0 is the
    anchor; a symmetry group is one node and its members carry offsets."""

    def __init__(self, problem: CompactionProblem, axis: str, pos: Pos) -> None:
        self.p = problem
        self.axis = axis
        self.i = AXIS_INDEX[axis]
        self.pos = pos
        self.anchor = problem.anchor[axis]
        self.node = {name: n + 1 for n, name in enumerate(problem.ids)}
        self.offset = dict.fromkeys(problem.ids, 0)
        self.members: set[str] = set()
        self.edges: list[_Edge] = []
        self.size = len(problem.ids) + 1

    def new_node(self) -> int:
        self.size += 1
        return self.size - 1

    def up(self, value: int) -> int:
        """``value`` rounded away from the gap, onto the grid."""
        return snap_up(value, self.p.grid)

    def emit(self, u: int, v: int, weight: int, label: str) -> None:
        self.edges.append((u, v, self.up(weight), label))

    def link(self, u: int, v: int, weight: int, label: str) -> None:
        self.edges.append((u, v, weight, label))
        self.edges.append((v, u, -weight, label))


def _add_groups(graph: Graph) -> None:
    """A group parallel to this axis is one node; a pinned member pins it."""
    p = graph.p
    for g in p.groups:
        if g.axis != graph.axis:
            continue
        offs = group_offsets(g, p, graph.axis, graph.pos)
        node = graph.new_node()
        label = f"symmetry group on the {graph.axis} axis"
        for name in p.ids:
            if name in g.members:
                graph.node[name] = node
                graph.offset[name] = offs[name]
                graph.members.add(name)
        pins = [
            p.pins[name][graph.i] - offs[name]
            for name in p.ids
            if name in g.members and name in p.pins
        ]
        for value in pins:
            graph.link(0, node, value - graph.anchor, label)
        if not pins:
            graph.emit(
                0,
                node,
                max(-low(p.boxes[m], graph.axis) - offs[m] for m in g.members),
                label,
            )


def _add_anchors(graph: Graph) -> None:
    """Every other footprint starts no lower than the anchor, or stays pinned."""
    p = graph.p
    for name in p.ids:
        if name in graph.members:
            continue
        if name in p.pins:
            graph.link(
                0,
                graph.node[name],
                p.pins[name][graph.i] - graph.anchor,
                f"pinned {name!r}",
            )
        else:
            graph.emit(
                0, graph.node[name], -low(p.boxes[name], graph.axis), f"anchor {name!r}"
            )


def _obstacle_edges(graph: Graph, name: str, box: Box, gap: int) -> None:
    """Keep ``name`` on its current side of ``box`` when the two share the
    perpendicular axis."""
    p, axis = graph.p, graph.axis
    i = AXIS_INDEX[PERPENDICULAR[axis]]
    placed = (
        p.boxes[name][i] + graph.pos[name][i],
        p.boxes[name][i + 2] + graph.pos[name][i],
    )
    if separation(placed, (box[i], box[i + 2])) >= gap:
        return
    centre = (
        2 * graph.pos[name][graph.i]
        + low(p.boxes[name], axis)
        + high(p.boxes[name], axis)
    )
    left = centre < low(box, axis) + high(box, axis)
    label = f"obstacle {'left' if left else 'right'} of {name!r}"
    if left:
        # An upper bound: the anchor node must stay above this edge's end.
        bound = low(box, axis) - gap - high(p.boxes[name], axis)
        graph.emit(
            graph.node[name],
            0,
            graph.anchor - bound + graph.offset[name],
            label,
        )
    else:
        bound = high(box, axis) + gap - low(p.boxes[name], axis)
        graph.emit(
            0,
            graph.node[name],
            bound - graph.offset[name] - graph.anchor,
            label,
        )


def _add_obstacles(graph: Graph) -> None:
    for name in graph.p.ids:
        for box, clearance in graph.p.obstacles:
            _obstacle_edges(graph, name, box, max(clearance, graph.p.clearance[name]))


def _add_ordering(graph: Graph) -> None:
    """``u`` before ``v`` in the fixed order, when the two interact."""
    p, order = graph.p, graph.p.order[graph.axis]
    for n, u in enumerate(order):
        for v in order[n + 1 :]:
            if key(u, v) in p.linked or graph.node[u] == graph.node[v]:
                continue
            if active(p, graph.axis, graph.pos, u, v):
                weight = (
                    high(p.boxes[u], graph.axis)
                    + p.floor[key(u, v)]
                    - low(p.boxes[v], graph.axis)
                )
                label = f"{u!r} before {v!r} on the {graph.axis} axis"
                graph.emit(
                    graph.node[u],
                    graph.node[v],
                    graph.offset[u] + weight - graph.offset[v],
                    label,
                )


def _add_equalities(graph: Graph) -> None:
    for a, b, weight in graph.p.equalities[graph.axis]:
        if graph.node[a] == graph.node[b]:
            if graph.offset[b] - graph.offset[a] != graph.up(weight):
                raise Infeasible(
                    f"{a!r} and {b!r} are fixed together but sit in one symmetry group"
                )
            continue
        label = f"{b!r} fixed to {a!r} on the {graph.axis} axis"
        graph.link(
            graph.node[a],
            graph.node[b],
            graph.up(weight) + graph.offset[a] - graph.offset[b],
            label,
        )


def _longest_path(graph: Graph) -> list[int]:
    """Bellman-Ford longest paths from the anchor; a path still improving
    after ``size`` rounds, or one that would push the anchor, is a cycle."""
    dist: list[int | None] = [None] * graph.size
    dist[0] = graph.anchor
    for _ in range(graph.size):
        changed = False
        for u, v, weight, label in graph.edges:
            if (start := dist[u]) is None:
                continue
            cand = start + weight
            if v == 0:
                if cand > graph.anchor:
                    raise Infeasible(label)
            elif (current := dist[v]) is None or cand > current:
                dist[v] = cand
                changed = True
        if not changed:
            return [graph.anchor if d is None else d for d in dist]
    raise Infeasible(f"constraint cycle on the {graph.axis} axis")


def compact_axis(p: CompactionProblem, axis: str, pos: Pos) -> Pos:
    """The smallest feasible placement on ``axis`` for the footprints'
    current positions on the other axis. Raises :class:`Infeasible`."""
    graph = Graph(p, axis, pos)
    for add in (
        _add_groups,
        _add_anchors,
        _add_obstacles,
        _add_ordering,
        _add_equalities,
    ):
        add(graph)
    dist = _longest_path(graph)
    return {
        name: _place(pos[name], graph.i, dist[graph.node[name]] + graph.offset[name])
        for name in p.ids
    }


def _place(pos: tuple[int, int], i: int, value: int) -> tuple[int, int]:
    """``pos`` with coordinate ``i`` replaced by ``value``."""
    return (value, pos[1]) if i == 0 else (pos[0], value)


def _pair_violation(p: CompactionProblem, pos: Pos, a: str, b: str) -> str | None:
    floor = p.floor[key(a, b)]
    gaps = {ax: separation(extent(p, pos, a, ax), extent(p, pos, b, ax)) for ax in AXES}
    if max(gaps.values()) < floor:
        return f"{a!r} and {b!r} are closer than their floor"
    for ax in AXES:
        if gaps[PERPENDICULAR[ax]] < floor:
            first, second = (a, b) if p.rank[ax][a] < p.rank[ax][b] else (b, a)
            if extent(p, pos, second, ax)[0] < extent(p, pos, first, ax)[1]:
                return f"{second!r} is not after {first!r} on the {ax} axis"
    return None


def _obstacle_violation(
    p: CompactionProblem, pos: Pos, name: str, box: Box, clearance: int
) -> bool:
    gap = max(clearance, p.clearance[name])
    return all(
        separation(extent(p, pos, name, ax), (low(box, ax), high(box, ax))) < gap
        for ax in AXES
    )


def _fixed_violation(p: CompactionProblem, pos: Pos) -> str | None:
    for name, pin in p.pins.items():
        if pos[name] != pin:
            return f"pinned {name!r} moved"
    for axis, items in p.equalities.items():
        for a, b, weight in items:
            if pos[b][AXIS_INDEX[axis]] - pos[a][AXIS_INDEX[axis]] != snap_up(
                weight, p.grid
            ):
                return f"{b!r} is not fixed to {a!r} on the {axis} axis"
    return None


def violation(p: CompactionProblem, pos: Pos) -> str | None:
    """Why ``pos`` breaks a constraint, or ``None`` when it keeps them all."""
    if found := _fixed_violation(p, pos):
        return found
    for n, a in enumerate(p.ids):
        for b in p.ids[n + 1 :]:
            if key(a, b) not in p.linked and (found := _pair_violation(p, pos, a, b)):
                return found
        for box, clearance in p.obstacles:
            if _obstacle_violation(p, pos, a, box, clearance):
                return f"{a!r} is too close to an obstacle"
    return None


def span(p: CompactionProblem, pos: Pos) -> tuple[int, int]:
    """The enclosing width and height in database units."""
    spans = []
    for ax in AXES:
        extents = [extent(p, pos, n, ax) for n in p.ids]
        spans.append(max(hi for _, hi in extents) - min(lo for lo, _ in extents))
    return spans[0], spans[1]


def candidate(
    p: CompactionProblem,
    pos: Pos,
    origins: dict[str, Any] | None = None,
) -> PlacementCandidate:
    """``pos`` as a :class:`PlacementCandidate` in micrometres."""
    width, height = span(p, pos)
    if origins is None:
        origins = {
            n: {ax: float(at * p.dbu) for ax, at in zip(AXES, pos[n], strict=True)}
            for n in p.ids
        }
    return PlacementCandidate(
        origins,
        float(width * p.dbu),
        float(height * p.dbu),
        float(width * height * p.dbu * p.dbu),
    )


@dataclass(frozen=True)
class Run:
    """One alternating run: its best valid state, if any smaller than the
    baseline, and the infeasible pass that stopped it, if one did."""

    key: tuple[Any, ...] | None
    pos: Pos | None
    failure: str


def _better(best: Run, p: CompactionProblem, pos: Pos, baseline_area: int) -> Run:
    """``pos`` as the new best state when it is valid and smaller than both
    the baseline and the incumbent; ties go to the lesser ordering key."""
    width, height = span(p, pos)
    rank = (width * height, width, height, tuple((name, *pos[name]) for name in p.ids))
    if (
        rank[0] < baseline_area
        and (best.key is None or rank < best.key)
        and violation(p, pos) is None
    ):
        return Run(rank, pos, "")
    return best


def run(p: CompactionProblem, first: str, max_passes: int, baseline_area: int) -> Run:
    """Alternate the two axes from ``first`` until a full round changes
    nothing, keeping the smallest valid state; return it with its key."""
    best = Run(None, None, "")
    pos = p.baseline
    stalled = 0
    for n in range(max_passes):
        axis = first if n % 2 == 0 else PERPENDICULAR[first]
        try:
            new = compact_axis(p, axis, pos)
        except Infeasible as exc:
            return Run(best.key, best.pos, f"{axis} pass {n + 1}: {exc}")
        stalled = stalled + 1 if new == pos else 0
        if stalled >= 2:
            break
        pos = new
        best = _better(best, p, pos, baseline_area)
    return best
