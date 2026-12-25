"""Jacobi-preconditioned conjugate-gradient kernel for
:mod:`klayout_tools.ir_solver` (issue #8262).

Split out of ``ir_solver.py`` verbatim so the solver's decomposed stage
helpers stay under the per-file size ratchet; the iteration is unchanged,
including the exact floating-point evaluation order that ``solve_ir_drop``'s
determinism rests on. The kernel's former nested ``matvec`` closure is the
top-level :func:`_matvec` here.

Stdlib only -- no numpy/scipy, for the reason given in ``ir_solver``'s module
docstring. Each iteration checks the caller's time budget, if it set one
(issue #11175).
"""

from __future__ import annotations

import math

from ._time_budget import checked


def _matvec(
    diag: list[float],
    neighbours: list[list[tuple[int, float]]],
    vec: list[float],
) -> list[float]:
    """One product with the reduced (Dirichlet) graph Laplacian held in
    adjacency-list form: ``out[i] = diag[i] * vec[i] - sum_j g_ij * vec[j]``."""
    out = [diag[i] * vec[i] for i in range(len(vec))]
    for i, row in enumerate(neighbours):
        acc = 0.0
        for j, g in row:
            acc += g * vec[j]
        out[i] -= acc
    return out


def pcg(
    diag: list[float],
    neighbours: list[list[tuple[int, float]]],
    b: list[float],
    tolerance: float,
    max_iterations: int,
) -> tuple[list[float], int, float]:
    """Jacobi-preconditioned conjugate gradients on the reduced (Dirichlet)
    Laplacian. Returns ``(solution, iterations, relative_residual)`` where the
    residual is recomputed exactly at the end rather than carried from the
    iteration's own recurrence (which drifts)."""
    n = len(b)
    x = [0.0] * n
    if n == 0:
        return x, 0, 0.0

    b_norm = math.sqrt(sum(v * v for v in b))
    if b_norm == 0.0:
        # Every injection is zero and every pad sits at the reference
        # voltage: the network is uniformly at the reference, exactly.
        return x, 0, 0.0

    m_inv = [(1.0 / d if d > 0.0 else 1.0) for d in diag]
    r = list(b)
    z = [m_inv[i] * r[i] for i in range(n)]
    p = list(z)
    rz = sum(r[i] * z[i] for i in range(n))
    iterations = 0

    for _ in checked(range(max_iterations)):
        if math.sqrt(sum(v * v for v in r)) <= tolerance * b_norm:
            break
        ap = _matvec(diag, neighbours, p)
        pap = sum(p[i] * ap[i] for i in range(n))
        if pap <= 0.0:
            # Not possible for an SPD system in exact arithmetic; bail out
            # rather than dividing by a non-positive curvature.
            break
        alpha = rz / pap
        for i in range(n):
            x[i] += alpha * p[i]
            r[i] -= alpha * ap[i]
        iterations += 1
        z = [m_inv[i] * r[i] for i in range(n)]
        rz_next = sum(r[i] * z[i] for i in range(n))
        if rz == 0.0:
            break
        beta = rz_next / rz
        rz = rz_next
        p = [z[i] + beta * p[i] for i in range(n)]

    true_r = [b[i] - v for i, v in enumerate(_matvec(diag, neighbours, x))]
    residual = math.sqrt(sum(v * v for v in true_r)) / b_norm
    return x, iterations, residual
