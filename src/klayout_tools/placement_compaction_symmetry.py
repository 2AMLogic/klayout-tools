"""Symmetry groups as one rigid node of a compaction pass (issue #11306).

Parallel to its axis, a :class:`SymmetryGroup` is a single node: every member
sits at a fixed offset from the shared axis, so a mirror pair can never drift
apart and the longest path in :mod:`klayout_tools.placement_compaction_solver`
moves the whole group as one footprint. :func:`group_offsets` finds the
smallest on-grid offsets that keep every ordering constraint between the
members, widening a pair's separation to make room for a centred member.
"""

from __future__ import annotations

from .placement_compaction_constraints import (
    CompactionProblem,
    Infeasible,
    Pair,
    Pos,
    Symmetry,
    active,
    cdiv,
    extent,
    high,
    key,
    low,
    snap_up,
)


def _path_weight(
    p: CompactionProblem,
    axis: str,
    pos: Pos,
    src: str,
    dst: str,
    members: frozenset[str],
) -> int:
    """Longest ordering-chain weight from ``src`` to ``dst`` through footprints
    outside ``members`` -- what a symmetric pair has to make room for."""
    rank, order = p.rank[axis], p.order[axis]
    chain = [src, *(n for n in order[rank[src] + 1 : rank[dst]] if n not in members)]
    best = {src: 0}
    for k, name in enumerate(chain):
        if name not in best:
            continue
        for other in [*chain[k + 1 :], dst]:
            if active(p, axis, pos, name, other):
                cand = (
                    best[name]
                    + high(p.boxes[name], axis)
                    + p.floor[key(name, other)]
                    - low(p.boxes[other], axis)
                )
                best[other] = max(best.get(other, cand), cand)
    return best.get(dst, -1)


def _pair_separation(
    p: CompactionProblem, axis: str, pos: Pos, pair: Pair, members: frozenset[str]
) -> int:
    """Smallest centre-to-centre distance of a symmetric pair on its own axis."""
    lower, upper = pair
    span = max(
        high(p.boxes[lower], axis)
        + p.floor[key(lower, upper)]
        - low(p.boxes[upper], axis),
        _path_weight(p, axis, pos, lower, upper, members),
    )
    centre = (
        low(p.boxes[upper], axis)
        + high(p.boxes[upper], axis)
        - low(p.boxes[lower], axis)
        - high(p.boxes[lower], axis)
    )
    return span + cdiv(centre, 2)


def _member_offsets(
    p: CompactionProblem, axis: str, pairs: dict[Pair, int], centered: tuple[str, ...]
) -> dict[str, int]:
    """Each member's origin offset from the group node: on the grid, and never
    nearer the axis than the pair separation demands."""
    grid = p.grid
    offs: dict[str, int] = {}
    for (lower, upper), span in pairs.items():
        exact = -cdiv(low(p.boxes[lower], axis) + high(p.boxes[lower], axis) + span, 2)
        offs[lower] = exact // grid * grid
        exact = cdiv(span - low(p.boxes[upper], axis) - high(p.boxes[upper], axis), 2)
        offs[upper] = -((-exact) // grid) * grid
    for name in centered:
        exact = -cdiv(low(p.boxes[name], axis) + high(p.boxes[name], axis), 2)
        offs[name] = (exact + grid // 2) // grid * grid
    return offs


def _member_violation(
    p: CompactionProblem, axis: str, pos: Pos, g: Symmetry, offs: dict[str, int]
) -> tuple[Pair, int] | None:
    """The first ordering constraint inside ``g`` that the offsets break, with
    how far short of it they fall."""
    order = p.order[axis]
    for n, u in enumerate(order):
        for v in order[n + 1 :]:
            if u not in g.members or v not in g.members:
                continue
            declared = key(u, v) in g.declared
            need = high(p.boxes[u], axis) + p.floor[key(u, v)] - low(p.boxes[v], axis)
            short = need - (offs[v] - offs[u])
            if (declared or active(p, axis, pos, u, v)) and short > 0:
                return (u, v), short
    return None


def _spanning(pairs: dict[Pair, int], offs: dict[str, int], bad: Pair) -> list[Pair]:
    return [
        pr
        for pr in pairs
        if offs[pr[0]] <= offs[bad[0]] and offs[bad[1]] <= offs[pr[1]]
    ]


def group_offsets(
    g: Symmetry, p: CompactionProblem, axis: str, pos: Pos
) -> dict[str, int]:
    """Widen the pairs that enclose each broken ordering constraint inside the
    group until all of them hold; a constraint no pair encloses, or unbounded
    growth, is infeasible."""

    def side(name: str) -> tuple[int, int]:
        return extent(p, pos, name, axis)[0], p.rank[axis][name]

    pairs: dict[Pair, int] = {}
    for declared in g.pairs:
        lower, upper = sorted(declared, key=side)
        pairs[(lower, upper)] = _pair_separation(
            p, axis, pos, (lower, upper), g.members
        )
    for _ in range(4 * len(g.members) + 4):
        offs = _member_offsets(p, axis, pairs, g.centered)
        found = _member_violation(p, axis, pos, g, offs)
        if found is None:
            return offs
        bad, short = found
        grow = _spanning(pairs, offs, bad)
        if not grow:
            raise Infeasible(
                f"symmetry group on the {axis} axis contradicts the {axis} ordering "
                f"({bad[0]!r} before {bad[1]!r})"
            )
        for pr in grow:
            pairs[pr] += snap_up(short, p.grid)
    raise Infeasible(f"symmetry group on the {axis} axis cannot satisfy its ordering")
