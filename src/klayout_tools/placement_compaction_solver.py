"""Alternating placement passes, candidate validation and ranking (#11306)."""

from __future__ import annotations

from typing import Any

from .placement_compaction_axis import compact_axis, place_jointly
from .placement_compaction_constraints import (
    AXES,
    AXIS_INDEX,
    PERPENDICULAR,
    Box,
    CompactionProblem,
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
    def centre2(name: str, axis: str) -> int:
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


def span(p: CompactionProblem, pos: Pos) -> tuple[int, int]:
    """The enclosing width and height in internal units."""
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
            n: {ax: float(at * p.unit) for ax, at in zip(AXES, pos[n], strict=True)}
            for n in p.ids
        }
    return PlacementCandidate(
        origins,
        float(width * p.unit),
        float(height * p.unit),
        float(width * height * p.unit * p.unit),
    )


def _rank(p: CompactionProblem, pos: Pos) -> tuple[Any, ...]:
    """Area, then width, height and origins: the candidate order."""
    width, height = span(p, pos)
    return (width * height, width, height, tuple(pos[name] for name in sorted(p.ids)))


def _better(p: CompactionProblem, best: Pos | None, pos: Pos) -> Pos | None:
    """``pos`` when it is valid and ranks ahead of both the baseline's area
    and the incumbent, else the incumbent."""
    rank = _rank(p, pos)
    if (
        rank[0] < _rank(p, p.baseline)[0]
        and (best is None or rank < _rank(p, best))
        and violation(p, pos) is None
    ):
        return pos
    return best


def _run(p: CompactionProblem, first: str, max_passes: int) -> Pos | None:
    """Alternate the two axes from ``first`` until a full round changes
    nothing or a pass is infeasible; return the best improvement seen."""
    best = None
    pos = p.baseline
    stalled = 0
    for n in range(max_passes):
        axis = first if n % 2 == 0 else PERPENDICULAR[first]
        try:
            new = compact_axis(p, axis, pos)
        except Infeasible:
            break
        stalled = stalled + 1 if new == pos else 0
        if stalled >= 2:
            break
        pos = new
        best = _better(p, best, pos)
    return best


def search(p: CompactionProblem, max_passes: int) -> list[Pos]:
    """The distinct improvements on the baseline, smallest first.

    An axis pass holds the other coordinate fixed, so from a baseline that
    breaks a constraint it can miss every legal placement. A joint solve then
    decides, raising :class:`Infeasible` only when there really is none.
    """
    found = [_run(p, first, max_passes) for first in AXES]
    if not any(found) and violation(p, p.baseline):
        found = [_better(p, None, place_jointly(p))]
    ranked = {_rank(p, pos): pos for pos in found if pos is not None}
    return [ranked[rank] for rank in sorted(ranked)]
