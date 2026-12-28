"""Conjugate-gradient kernel for :mod:`klayout_tools.ir_solver` (issue
#8262).

Split out of ``ir_solver.py`` so the solver's decomposed stage helpers stay
under the per-file size ratchet. The former nested ``matvec`` closure is the
top-level :func:`_matvec` here.

The iteration is preconditioned conjugate gradients on the reduced
(Dirichlet) graph Laplacian held in adjacency-list form. ``precond`` is any
object with ``apply(r) -> M^-1 r`` for a symmetric positive-definite
``M``; ``None`` is Jacobi (``M = diag``), the preconditioner this kernel
used before issue #11561 added :mod:`klayout_tools._ir_solver_ssor`.

Stdlib ``math`` only -- no numpy/scipy, for the reason given in
``ir_solver``'s module docstring. Every sum runs in a fixed order, so a
given network always produces the same bits (``solve_ir_drop``'s
determinism).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any


def _matvec(
    diag: list[float],
    neighbours: list[list[tuple[int, float]]],
    vec: list[float],
) -> list[float]:
    """One product with the reduced (Dirichlet) graph Laplacian held in
    adjacency-list form: ``out[i] = diag[i] * vec[i] - sum_j g_ij * vec[j]``."""
    out = [d * v for d, v in zip(diag, vec, strict=True)]
    for i, row in enumerate(neighbours):
        acc = 0.0
        for j, g in row:
            acc += g * vec[j]
        out[i] -= acc
    return out


def relative_residual(
    diag: list[float],
    neighbours: list[list[tuple[int, float]]],
    b: list[float],
    x: list[float],
) -> float:
    """``|b - A x| / |b|`` with the residual recomputed exactly rather than
    carried from the iteration's own recurrence (which drifts). ``0.0`` for
    an empty right-hand side."""
    b_norm = math.sqrt(sum(v * v for v in b))
    if b_norm == 0.0:
        return 0.0
    true_r = [bi - v for bi, v in zip(b, _matvec(diag, neighbours, x), strict=True)]
    return math.sqrt(sum(v * v for v in true_r)) / b_norm


class _Jacobi:
    """``M = diag(A)``: the plain Jacobi preconditioner."""

    __slots__ = ("_m_inv",)

    def __init__(self, diag: list[float]) -> None:
        self._m_inv = [1.0 / d if d > 0.0 else 1.0 for d in diag]

    def apply(self, r: list[float]) -> list[float]:
        return [m * v for m, v in zip(self._m_inv, r, strict=True)]


def pcg(
    diag: list[float],
    neighbours: list[list[tuple[int, float]]],
    b: list[float],
    tolerance: float,
    max_iterations: int,
    *,
    precond: Any | None = None,
    on_iteration: Callable[[int, float], None] | None = None,
) -> tuple[list[float], int, float]:
    """Preconditioned conjugate gradients on the reduced (Dirichlet)
    Laplacian. Returns ``(solution, iterations, relative_residual)`` where
    the residual is recomputed exactly at the end rather than carried from
    the iteration's own recurrence (which drifts).

    ``on_iteration``, when given, is called after every iteration with the
    iteration count and the relative residual of the iterates so far -- what
    a long solve's progress line reports (issue #11561). It is never called
    for a solve that needs no iteration.
    """
    n = len(b)
    x = [0.0] * n
    if n == 0:
        return x, 0, 0.0

    b_norm = math.sqrt(sum(v * v for v in b))
    if b_norm == 0.0:
        # Every injection is zero and every pad sits at the reference
        # voltage: the network is uniformly at the reference, exactly.
        return x, 0, 0.0

    m = precond if precond is not None else _Jacobi(diag)
    r = list(b)
    z = m.apply(r)
    p = list(z)
    rz = sum(a * c for a, c in zip(r, z, strict=True))
    iterations = 0
    target = tolerance * b_norm
    # The recurrence's own residual norm, for the convergence test and the
    # progress callback; the returned one is recomputed at the end.
    residual = b_norm

    while residual > target and iterations < max_iterations:
        ap = _matvec(diag, neighbours, p)
        pap = sum(a * c for a, c in zip(p, ap, strict=True))
        if pap <= 0.0:
            # Not possible for an SPD system in exact arithmetic; bail out
            # rather than dividing by a non-positive curvature.
            break
        alpha = rz / pap
        x = [a + alpha * c for a, c in zip(x, p, strict=True)]
        r = [a - alpha * c for a, c in zip(r, ap, strict=True)]
        iterations += 1
        z = m.apply(r)
        rz_next = sum(a * c for a, c in zip(r, z, strict=True))
        residual = math.sqrt(sum(v * v for v in r))
        if on_iteration is not None:
            on_iteration(iterations, residual / b_norm)
        if residual <= target or rz == 0.0:
            break
        beta = rz_next / rz
        rz = rz_next
        p = [a + beta * c for a, c in zip(z, p, strict=True)]

    return x, iterations, relative_residual(diag, neighbours, b, x)
