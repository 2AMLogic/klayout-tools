"""Exact one-axis placement on the common DBU and manufacturing lattice."""

from __future__ import annotations

from itertools import combinations
from types import ModuleType
from typing import Any

from .placement_compaction_constraints import (
    AXIS_INDEX,
    PERPENDICULAR,
    Box,
    CompactionProblem,
    Coordinate,
    Infeasible,
    Pos,
    Symmetry,
    active,
    extent,
    high,
    key,
    low,
    separation,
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


class _AxisModel:
    """Origins are integer multiples of the common grid. Bbox edges, exact
    offsets and objectives are expressed in DBU. Each solve owns its context.
    """

    def __init__(self, problem: CompactionProblem, axis: str, pos: Pos) -> None:
        self.p = problem
        self.axis = axis
        self.i = AXIS_INDEX[axis]
        self.pos = pos
        self.z3 = _backend()
        self.ctx = self.z3.Context()
        self.opt = self.z3.Optimize(ctx=self.ctx)
        self.origin = {
            name: self.integer(f"tick_{i}") * problem.grid
            for i, name in enumerate(problem.ids)
        }
        self.lo = {
            name: at + low(problem.boxes[name], axis)
            for name, at in self.origin.items()
        }
        self.hi = {
            name: at + high(problem.boxes[name], axis)
            for name, at in self.origin.items()
        }
        self.labels: dict[str, str] = {}

    def integer(self, name: str) -> Any:
        return self.z3.Int(name, ctx=self.ctx)

    def require(self, rule: Any, label: str) -> None:
        tag = f"rule_{len(self.labels)}"
        self.labels[tag] = label
        self.opt.assert_and_track(rule, self.z3.Bool(tag, ctx=self.ctx))

    def exact(self, expression: Any, value: Coordinate, label: str) -> None:
        # Keep a fractional pin or equality exact even on the integer lattice.
        self.require(expression * value.denominator == value.numerator, label)

    def add_frame(self) -> None:
        bottom, top = self.integer("frame_min"), self.integer("frame_max")
        self.opt.add(bottom >= self.p.anchor[self.axis])
        for name in self.p.ids:
            self.opt.add(bottom <= self.lo[name], self.hi[name] <= top)
        for name, pin in self.p.pins.items():
            self.exact(self.origin[name], pin[self.i], f"pinned {name!r}")
        self.opt.minimize(top - bottom)
        self.opt.minimize(top)
        # Resolve remaining slack deterministically toward the lower edge.
        for name in sorted(self.origin):
            self.opt.minimize(self.origin[name])

    def add_pairs(self) -> None:
        for a, b in combinations(self.p.order[self.axis], 2):
            floor = self.p.floor.get(key(a, b))
            if floor is not None and active(self.p, self.axis, self.pos, a, b, floor):
                self.require(
                    self.lo[b] >= self.hi[a] + floor,
                    f"{a!r} before {b!r} on {self.axis}",
                )

    def add_equalities(self) -> None:
        for a, b, delta in self.p.equalities[self.axis]:
            self.exact(self.origin[b] - self.origin[a], delta, f"{b!r} fixed to {a!r}")
        for a, b, gap in self.p.abutments[self.axis]:
            actual = self.lo[b] - self.hi[a]
            # Exactly one grid displacement gives this outward-rounded gap.
            self.require(
                self.z3.And(actual >= gap, actual < gap + self.p.grid),
                f"{b!r} abuts {a!r}",
            )

    def add_obstacle(self, name: str, box: Box, clearance: int) -> None:
        gap = max(clearance, self.p.clearance[name])
        perp = PERPENDICULAR[self.axis]
        if (
            separation(
                extent(self.p, self.pos, name, perp), (low(box, perp), high(box, perp))
            )
            >= gap
        ):
            return
        label = f"obstacle near {name!r}"
        if sum(extent(self.p, self.pos, name, self.axis)) < low(box, self.axis) + high(
            box, self.axis
        ):
            self.require(self.hi[name] + gap <= low(box, self.axis), label)
        else:
            self.require(self.lo[name] >= high(box, self.axis) + gap, label)

    def add_symmetry(self, group: Symmetry, index: int) -> None:
        # Doubled centres permit half-DBU centres. Four times the shared
        # mirror coordinate also represents an axis between two such centres.
        label = f"symmetry group on the {group.axis} axis"
        mirror4 = self.integer(f"mirror4_{index}")
        for a, b in group.pairs:
            ca, cb = self.lo[a] + self.hi[a], self.lo[b] + self.hi[b]
            if self.axis == group.axis:
                self.require(self.z3.And(ca <= cb, ca + cb == mirror4), label)
            else:
                self.require(ca == cb, label)
        if self.axis == group.axis:
            for name in group.centered:
                self.require(2 * (self.lo[name] + self.hi[name]) == mirror4, label)

    def solve(self) -> Pos:
        self.add_frame()
        self.add_pairs()
        self.add_equalities()
        for name in self.p.ids:
            for box, clearance in self.p.obstacles:
                self.add_obstacle(name, box, clearance)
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
        result = {}
        for name, (x, y) in self.pos.items():
            at = model.eval(self.origin[name]).as_long()
            result[name] = (at, y) if self.i == 0 else (x, at)
        return result


def compact_axis(p: CompactionProblem, axis: str, pos: Pos) -> Pos:
    """Minimize the enclosing span for the current perpendicular coordinates."""
    return _AxisModel(p, axis, pos).solve()
