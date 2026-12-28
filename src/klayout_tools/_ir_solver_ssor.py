"""Symmetric successive over-relaxation (SSOR) preconditioner for the
conjugate-gradient kernel of :mod:`klayout_tools.ir_solver` (issue #11561).

Jacobi preconditioning (:mod:`klayout_tools._ir_solver_pcg`'s ``_Jacobi``)
only rescales each row; on a grid-like power network of ``n`` nodes per side
the number of iterations still grows like ``n``, which is what made a
~400k-node solve run past 30 minutes. SSOR splits ``A = D + L + L**T`` and
uses ``M = (D + w L) D**-1 (D + w L**T) / (2 - w)``: symmetric positive
definite for every ``w`` in ``(0, 2)``, one forward and one backward sweep
per application (about the cost of two matrix products, in pure Python),
and it cuts the iteration count of such a grid by a factor of 5 to 7
(measured on the synthetic grids of ``tests/test_ir_solver_scale.py``).
No numpy/scipy, like the rest of the solver.
"""

from __future__ import annotations

import math

#: Relaxation factors are clamped to this range. ``1.0`` is symmetric
#: Gauss-Seidel (never worse than Jacobi); the upper bound keeps the sweeps
#: clear of ``w -> 2``, where ``M`` degenerates and round-off in the
#: triangular solves grows without buying iterations back.
MIN_OMEGA = 1.0
MAX_OMEGA = 1.95


def ssor_omega(unknowns: int) -> float:
    """The relaxation factor for a system of ``unknowns`` unknowns.

    The optimal ``w`` for an ``n x n`` grid grows towards 2 as ``n`` grows
    (the classic ``2 / (1 + sin(pi / n))``), and overshooting it costs more
    iterations than undershooting. This is that curve in terms of the
    unknown count, ``2 / (1 + 8 * sqrt(2 / unknowns))``, fitted on the
    single-pad grids the solver is slowest on, and clamped to
    :data:`MIN_OMEGA`..:data:`MAX_OMEGA` so a small network keeps a mild
    factor. It is a heuristic: the preconditioner stays valid for any
    network whatever it returns.
    """
    if unknowns < 1:
        return MIN_OMEGA
    omega = 2.0 / (1.0 + 8.0 * math.sqrt(2.0 / unknowns))
    return min(MAX_OMEGA, max(MIN_OMEGA, omega))


class SSOR:
    """``apply(r)`` returns ``z`` with ``M z = r`` (see the module docstring).

    Built from the adjacency-list Laplacian the CG kernel iterates on: the
    strictly lower and upper halves are split once so each sweep reads a
    flat list, with ``w * g`` folded into every stored off-diagonal entry.
    A non-positive diagonal entry (a node joined only by zero conductances)
    is swept as ``1.0``, as ``_Jacobi`` does: such a row couples to nothing,
    so ``M`` stays positive definite and nothing divides by zero.
    """

    __slots__ = ("_diag", "_omega", "_lower", "_upper")

    def __init__(
        self,
        diag: list[float],
        neighbours: list[list[tuple[int, float]]],
        omega: float,
    ) -> None:
        self._diag = [d if d > 0.0 else 1.0 for d in diag]
        self._omega = omega
        self._lower = [
            [(j, omega * g) for j, g in row if j < i]
            for i, row in enumerate(neighbours)
        ]
        self._upper = [
            [(j, omega * g) for j, g in row if j > i]
            for i, row in enumerate(neighbours)
        ]

    def apply(self, r: list[float]) -> list[float]:
        omega = self._omega
        diag = self._diag
        lower = self._lower
        upper = self._upper
        two_minus_omega = 2.0 - omega
        n = len(r)

        # Forward: (D + w L) y = (2 - w) r, with L_ij = -g_ij for j < i.
        y = [0.0] * n
        for i in range(n):
            acc = two_minus_omega * r[i]
            for j, wg in lower[i]:
                acc += wg * y[j]
            y[i] = acc / diag[i]

        # Backward: (D + w L**T) z = D y, with L_ji = -g_ij for j > i.
        z = [0.0] * n
        for i in range(n - 1, -1, -1):
            acc = diag[i] * y[i]
            for j, wg in upper[i]:
                acc += wg * z[j]
            z[i] = acc / diag[i]
        return z
