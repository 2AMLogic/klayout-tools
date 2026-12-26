"""Alternating placement passes, candidate validation and ranking (#11306)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .placement_compaction_axis import compact_axis
from .placement_compaction_constraints import (
    AXES,
    AXIS_INDEX,
    PERPENDICULAR,
    Box,
    CompactionProblem,
    Coordinate,
    Infeasible,
    PlacementCandidate,
    Pos,
    Symmetry,
    extent,
    high,
    key,
    low,
    separation,
)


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


def lattice_conflict(p: CompactionProblem) -> str | None:
    """Detect incompatible exact inputs even when the pass budget is one."""
    for name, pin in p.pins.items():
        if any(value % p.grid for value in pin):
            return f"pinned {name!r} is off grid"
    for axis, items in p.equalities.items():
        for a, b, delta in items:
            if delta % p.grid:
                return f"exact {axis} offset between {a!r} and {b!r} is off grid"
    return None


def _fixed_violation(p: CompactionProblem, pos: Pos) -> str | None:
    for axis, items in p.equalities.items():
        for a, b, weight in items:
            if pos[b][AXIS_INDEX[axis]] - pos[a][AXIS_INDEX[axis]] != weight:
                return f"{b!r} is not fixed to {a!r} on the {axis} axis"
    for axis, abutments in p.abutments.items():
        for a, b, gap in abutments:
            physical = extent(p, pos, b, axis)[0] - extent(p, pos, a, axis)[1]
            if not gap <= physical < gap + p.grid:
                return f"{b!r} does not abut {a!r} on the {axis} axis"
    return None


def _symmetry_violation(p: CompactionProblem, pos: Pos, g: Symmetry) -> bool:
    def centre2(name: str, axis: str) -> Coordinate:
        return sum(extent(p, pos, name, axis))

    perp = PERPENDICULAR[g.axis]
    axes4 = {2 * centre2(name, g.axis) for name in g.centered}
    for a, b in g.pairs:
        ca, cb = centre2(a, g.axis), centre2(b, g.axis)
        if ca > cb or centre2(a, perp) != centre2(b, perp):
            return True
        axes4.add(ca + cb)
    return len(axes4) > 1


def _footprint_violation(p: CompactionProblem, pos: Pos, name: str) -> str | None:
    point = pos[name]
    if name in p.pins and point != p.pins[name]:
        return f"pinned {name!r} moved"
    if any(value % p.grid for value in point):
        return f"{name!r} is off grid"
    if any(extent(p, pos, name, ax)[0] < p.anchor[ax] for ax in AXES):
        return f"{name!r} extends below the frame"
    for box, clearance in p.obstacles:
        if _obstacle_violation(p, pos, name, box, clearance):
            return f"{name!r} is too close to an obstacle"
    return None


def violation(p: CompactionProblem, pos: Pos) -> str | None:
    """Why ``pos`` breaks a constraint, or ``None`` when it keeps them all."""
    if found := _fixed_violation(p, pos):
        return found
    if any(_symmetry_violation(p, pos, g) for g in p.groups):
        return "symmetry group lost its mirror axis"
    for a, b in p.floor:
        if found := _pair_violation(p, pos, a, b):
            return found
    for name in p.ids:
        if found := _footprint_violation(p, pos, name):
            return found
    return None


def span(p: CompactionProblem, pos: Pos) -> tuple[Coordinate, Coordinate]:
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


def _better(
    best: Run, p: CompactionProblem, pos: Pos, baseline_area: Coordinate
) -> Run:
    """``pos`` as the new best state when it is valid and smaller than both
    the baseline and the incumbent; ties go to the lesser ordering key."""
    width, height = span(p, pos)
    rank = (width * height, width, height, tuple(pos[name] for name in sorted(p.ids)))
    if (
        rank[0] < baseline_area
        and (best.key is None or rank < best.key)
        and violation(p, pos) is None
    ):
        return Run(rank, pos, "")
    return best


def run(
    p: CompactionProblem, first: str, max_passes: int, baseline_area: Coordinate
) -> Run:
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
