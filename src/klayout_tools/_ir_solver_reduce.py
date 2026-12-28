"""Series and leaf reduction of one component's Dirichlet system before
the conjugate-gradient solve (issue #11561).

The extraction models every rectangle of a decomposed polygon as a centre
node joined to a port on each side along its flow direction, so a long
straight arm is a *chain* of degree-2 nodes and an unused port is a leaf.
Such nodes carry no information the rest of the network cannot reproduce:
eliminating a node ``c`` with at most two unknown neighbours by its Schur
complement (the star-mesh transform) adds at most one edge and no fill-in
elsewhere, and once ``c``'s neighbours are solved its own voltage is one
weighted average away. Chains therefore collapse to single resistors before
the iteration and are expanded afterwards, exactly: the voltages and edge
currents reported are those of the full network.

A pad node is never eliminated (it is not an unknown to begin with); a node
carrying a current injection is eliminated like any other, its injection
being folded into its neighbours' right-hand sides, and so is a node that
also touches a pad, its pad conductance being shared out among its unknown
neighbours. Elimination cascades -- a node left with two unknown neighbours
after a neighbour went is eliminated in turn -- in a deterministic order,
so the solve stays reproducible bit for bit.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any, NamedTuple

from ._ir_solver_pcg import pcg, relative_residual
from ._ir_solver_ssor import SSOR, ssor_omega

#: A node is eliminated while it has at most this many unknown neighbours.
#: At 2 the elimination adds at most one edge per node (fill-free); at 3 or
#: more it would start triangles of new edges and stop being a series
#: collapse.
MAX_ELIMINATED_DEGREE = 2


class _Eliminated(NamedTuple):
    """One eliminated node: its diagonal and right-hand side at the time it
    went (the Schur complement had already updated the latter), and the
    unknown neighbours it still had, with their conductances."""

    diag: float
    rhs: float
    neighbours: list[tuple[int, float]]


class SeriesReduction:
    """``diag``/``neighbours``/``rhs`` are the system to iterate on;
    ``expand`` maps its solution back onto every original unknown."""

    __slots__ = (
        "diag",
        "neighbours",
        "rhs",
        "kept",
        "_eliminated_at",
        "_order",
        "_size",
    )

    def __init__(
        self,
        diag: list[float],
        neighbours: list[list[tuple[int, float]]],
        rhs: list[float],
        ground: list[float],
    ) -> None:
        """``ground[i]`` is the part of ``diag[i]`` that comes from pad
        (pinned) neighbours; the rest is ``sum`` of ``neighbours[i]``."""
        n = len(diag)
        self._size = n
        ground = list(ground)
        adjacency: list[dict[int, float]] = [dict(row) for row in neighbours]
        rhs = list(rhs)
        gone = [False] * n
        order: list[int] = []
        eliminated: list[_Eliminated | None] = [None] * n
        pending = [i for i in range(n) if len(adjacency[i]) <= MAX_ELIMINATED_DEGREE]

        while pending:
            c = pending.pop()
            row = adjacency[c]
            if gone[c] or len(row) > MAX_ELIMINATED_DEGREE:
                continue
            diag_c = ground[c] + sum(row.values())
            if diag_c <= 0.0:
                # Every edge left on this node has zero conductance (an
                # infinite resistance): it has no equation to eliminate it
                # by. It stays in the iterated system, which reports the
                # component unconverged if the node carries current.
                continue
            gone[c] = True
            order.append(c)
            neighbours_c = list(row.items())
            eliminated[c] = _Eliminated(diag_c, rhs[c], neighbours_c)

            if len(neighbours_c) == 2 and neighbours_c[0][0] != neighbours_c[1][0]:
                # The two edges in series: g_a * g_b / A_cc, on top of
                # whatever a and b already share.
                (a, g_a), (b, g_b) = neighbours_c
                series = g_a * g_b / diag_c
                adjacency[a][b] = adjacency[a].get(b, 0.0) + series
                adjacency[b][a] = adjacency[b].get(a, 0.0) + series
            share = rhs[c] / diag_c if rhs[c] != 0.0 else 0.0
            leak = ground[c] / diag_c if ground[c] != 0.0 else 0.0
            for a, g in neighbours_c:
                del adjacency[a][c]
                if share:
                    rhs[a] += g * share
                if leak:
                    ground[a] += g * leak
                if not gone[a] and len(adjacency[a]) <= MAX_ELIMINATED_DEGREE:
                    pending.append(a)
            adjacency[c] = {}

        self.kept = [i for i in range(n) if not gone[i]]
        local = {i: k for k, i in enumerate(self.kept)}
        self.diag = [ground[i] + sum(adjacency[i].values()) for i in self.kept]
        self.neighbours = [
            [(local[j], g) for j, g in adjacency[i].items()] for i in self.kept
        ]
        self.rhs = [rhs[i] for i in self.kept]
        self._order = order
        self._eliminated_at = eliminated

    @property
    def eliminated_count(self) -> int:
        """How many unknowns were removed from the iterated system."""
        return len(self._order)

    def expand(self, solution: list[float]) -> list[float]:
        """The full unknown vector: ``solution`` on the kept nodes and, for
        each eliminated node in reverse order of elimination, the voltage
        that satisfies its own KCL exactly given its neighbours'."""
        x = [0.0] * self._size
        for i, value in zip(self.kept, solution, strict=True):
            x[i] = value
        for c in reversed(self._order):
            record = self._eliminated_at[c]
            assert record is not None
            acc = record.rhs
            for a, g in record.neighbours:
                acc += g * x[a]
            x[c] = acc / record.diag
        return x


def solve_component(
    system: Any,
    tolerance: float,
    max_iterations: int,
    progress: Callable[[int, float], None] | None = None,
) -> tuple[list[float], int, float]:
    """Solve one component's :class:`~klayout_tools.ir_solver._DirichletSystem`
    and return ``(solution, iterations, relative_residual)``.

    The system is series-reduced, iterated with SSOR-preconditioned CG on
    the remaining unknowns, and expanded again; ``relative_residual`` is
    then that of the *full* system, recomputed exactly, so it measures the
    voltages actually returned. ``iterations`` counts the reduced system's
    iterations. ``progress`` receives ``(iteration, relative residual)``
    after every iteration (issue #11561's stderr progress line).

    A system with no solution (a loaded node reachable only through
    infinite resistances) can drive the iteration past the range of a
    float. A non-finite result is returned as the all-zero vector with its
    residual, ``1.0``, so it is reported unconverged with finite numbers
    rather than comparing as converged (NaN is not ``>`` any tolerance).
    """
    reduced = SeriesReduction(system.diag, system.neighbours, system.rhs, system.ground)
    solution, iterations, _ = pcg(
        reduced.diag,
        reduced.neighbours,
        reduced.rhs,
        tolerance,
        max_iterations,
        precond=SSOR(reduced.diag, reduced.neighbours, ssor_omega(len(reduced.rhs))),
        on_iteration=progress,
    )
    solution = reduced.expand(solution)
    residual = relative_residual(system.diag, system.neighbours, system.rhs, solution)
    if not math.isfinite(residual):
        return [0.0] * len(solution), iterations, 1.0
    return solution, iterations, residual
