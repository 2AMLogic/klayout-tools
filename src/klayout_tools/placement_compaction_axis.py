"""Exact placement of one axis, or of both, on the common placement lattice.

One model mirrors ``placement_compaction_solver.violation``. An axis pass
frees one coordinate per footprint and holds the other constant; the joint
solve frees both.
"""

from __future__ import annotations

from math import gcd
from types import ModuleType
from typing import Any

from .placement_compaction_constraints import (
    AXES,
    AXIS_INDEX,
    CompactionProblem,
    Infeasible,
    Pos,
    Symmetry,
    high,
    low,
)


def _backend() -> ModuleType:
    try:
        import z3
    except ModuleNotFoundError as exc:
        if exc.name != "z3":
            raise
        raise RuntimeError(
            "Placement compaction requires klayout-tools[compaction]"
        ) from exc
    return z3


def _common_factor(p: CompactionProblem, pos: Pos) -> int:
    """The largest step dividing every model constant. Solving in that step
    keeps coefficients small; Z3 slows down sharply on large ones."""
    values = [p.grid, *p.floor.values(), *p.clearance.values(), *p.anchor.values()]
    for point in (*p.boxes.values(), *pos.values(), *p.pins.values()):
        values.extend(point)
    for box, clearance in p.obstacles:
        values.extend((*box, clearance))
    for items in (*p.equalities.values(), *p.abutments.values()):
        values.extend(value for _, _, value in items)
    return gcd(*values)


class _Model:
    """Free origins are integer multiples of the common grid; the rest are
    constants read from ``pos``. Every expression is in ``step`` units. Each
    solve owns its context.
    """

    def __init__(
        self, problem: CompactionProblem, pos: Pos, free: tuple[str, ...]
    ) -> None:
        self.p = problem
        self.free = free
        self.step = _common_factor(problem, pos)
        self.z3 = _backend()
        self.ctx = self.z3.Context()
        self.opt = self.z3.Optimize(ctx=self.ctx)
        self.origin = {
            (name, axis): self.integer(f"{axis}_{n}") * self.scaled(problem.grid)
            if axis in free
            else self.z3.IntVal(self.scaled(pos[name][AXIS_INDEX[axis]]), self.ctx)
            for n, name in enumerate(problem.ids)
            for axis in AXES
        }
        self.labels: dict[str, str] = {}

    def integer(self, name: str) -> Any:
        return self.z3.Int(name, ctx=self.ctx)

    def scaled(self, value: int) -> int:
        return value // self.step

    def lo(self, name: str, axis: str) -> Any:
        return self.origin[name, axis] + self.scaled(low(self.p.boxes[name], axis))

    def hi(self, name: str, axis: str) -> Any:
        return self.origin[name, axis] + self.scaled(high(self.p.boxes[name], axis))

    def before(self, a: str, b: str, axis: str, gap: int) -> Any:
        return self.lo(b, axis) >= self.hi(a, axis) + self.scaled(gap)

    def require(self, rule: Any, label: str) -> None:
        tag = f"rule_{len(self.labels)}"
        self.labels[tag] = label
        self.opt.assert_and_track(rule, self.z3.Bool(tag, ctx=self.ctx))

    def add_frame(self) -> None:
        spans, tops = [], []
        for axis in self.free:
            bottom, top = self.integer(f"min_{axis}"), self.integer(f"max_{axis}")
            self.opt.add(bottom >= self.scaled(self.p.anchor[axis]))
            for name in self.p.ids:
                self.opt.add(bottom <= self.lo(name, axis), self.hi(name, axis) <= top)
            for name, pin in self.p.pins.items():
                at = self.scaled(pin[AXIS_INDEX[axis]])
                self.require(self.origin[name, axis] == at, f"pinned {name!r}")
            spans.append(top - bottom)
            tops.append(top)
        # Smallest total span, then width, then resolve the remaining slack
        # deterministically toward the lower edges.
        origins = [self.origin[n, ax] for n in sorted(self.p.ids) for ax in self.free]
        for objective in (sum(spans[1:], spans[0]), *spans, *tops, *origins):
            self.opt.minimize(objective)

    def add_pairs(self) -> None:
        """A pair is ordered on one axis as declared, or apart on both."""
        for (a, b), floor in self.p.floor.items():
            ordered, apart = [], []
            for axis in AXES:
                first, second = sorted((a, b), key=self.p.rank[axis].__getitem__)
                ordered.append(self.before(first, second, axis, floor))
                apart.append(
                    self.z3.Or(ordered[-1], self.before(second, first, axis, floor))
                )
            self.require(
                self.z3.Or(*ordered, self.z3.And(*apart)), f"{a!r} and {b!r} apart"
            )

    def add_equalities(self) -> None:
        for axis in self.free:
            for a, b, delta in self.p.equalities[axis]:
                actual = self.origin[b, axis] - self.origin[a, axis]
                self.require(actual == self.scaled(delta), f"{b!r} fixed to {a!r}")
            for a, b, gap in self.p.abutments[axis]:
                actual = self.lo(b, axis) - self.hi(a, axis)
                least = self.scaled(gap)
                # Exactly one grid displacement keeps the declared gap.
                self.require(
                    self.z3.And(
                        actual >= least, actual < least + self.scaled(self.p.grid)
                    ),
                    f"{b!r} abuts {a!r}",
                )

    def add_obstacles(self) -> None:
        """A footprint may pass an obstacle on any of its four sides."""
        for name in self.p.ids:
            for box, clearance in self.p.obstacles:
                gap = self.scaled(max(clearance, self.p.clearance[name]))
                sides = [
                    side
                    for axis in AXES
                    for side in (
                        self.hi(name, axis) + gap <= self.scaled(low(box, axis)),
                        self.lo(name, axis) >= self.scaled(high(box, axis)) + gap,
                    )
                ]
                self.require(self.z3.Or(*sides), f"obstacle near {name!r}")

    def add_symmetry(self, group: Symmetry, index: int) -> None:
        # Doubled centres permit half-DBU centres. Four times the shared
        # mirror coordinate also represents an axis between two such centres.
        label = f"symmetry group on the {group.axis} axis"
        mirror4 = self.integer(f"mirror4_{index}")
        for axis in self.free:
            for a, b in group.pairs:
                ca = self.lo(a, axis) + self.hi(a, axis)
                cb = self.lo(b, axis) + self.hi(b, axis)
                if axis == group.axis:
                    self.require(self.z3.And(ca <= cb, ca + cb == mirror4), label)
                else:
                    self.require(ca == cb, label)
            if axis == group.axis:
                for name in group.centered:
                    centre2 = self.lo(name, axis) + self.hi(name, axis)
                    self.require(2 * centre2 == mirror4, label)

    def solve(self) -> Pos:
        self.add_frame()
        self.add_pairs()
        self.add_equalities()
        self.add_obstacles()
        for i, group in enumerate(self.p.groups):
            self.add_symmetry(group, i)
        status = self.opt.check()
        if status == self.z3.unsat:
            labels = {self.labels[str(tag)] for tag in self.opt.unsat_core()}
            raise Infeasible(", ".join(sorted(labels)))
        if status != self.z3.sat:
            raise RuntimeError(
                f"Placement optimization failed: {self.opt.reason_unknown()}"
            )
        model = self.opt.model()
        return {
            name: (
                model.eval(self.origin[name, "x"]).as_long() * self.step,
                model.eval(self.origin[name, "y"]).as_long() * self.step,
            )
            for name in self.p.ids
        }


def compact_axis(p: CompactionProblem, axis: str, pos: Pos) -> Pos:
    """Minimize the enclosing span for the current perpendicular coordinates."""
    return _Model(p, pos, (axis,)).solve()


def place_jointly(p: CompactionProblem) -> Pos:
    """A valid placement of least width plus height, free on both axes; raises
    :class:`Infeasible` when the constraints admit none. This is a 2D packing
    solve, so its time grows steeply with the footprint count."""
    return _Model(p, p.baseline, AXES).solve()
