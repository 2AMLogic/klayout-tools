"""Frequency sweep of the system `geode_driver/` exports (klayout-tools issue
#10061), solved with MKL PARDISO.

geode-fem assembles the discretisation; only the sparse linear solve happens
here. faer's sparse LU, geode-fem's direct path, costs tens of seconds per
frequency on these meshes, while PARDISO reuses one ordering for every
frequency. The driver's own solve stays available and the recorded runs check
this one against it.

`A(omega) = K - omega^2 M + j omega D` is complex symmetric. Needs numpy,
scipy and the `mkl` wheel; only regenerating the FEM runs needs any of them.
"""

from __future__ import annotations

import ctypes
import importlib.metadata
import os
from pathlib import Path

Z0_OHM = 50.0
C_UM_PER_S = 299_792_458.0e6


def _mkl() -> ctypes.CDLL:
    path = os.environ.get("MKL_RT")
    if not path:
        files = importlib.metadata.files("mkl") or []
        found = [f for f in files if f.name.startswith("libmkl_rt.so")]
        if not found:
            raise RuntimeError("libmkl_rt not found: install the mkl wheel")
        path = str(Path(str(found[0].locate())).resolve())
    return ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)


class Sweep:
    """The exported system, factorised once per frequency."""

    def __init__(self, path: Path):
        import numpy as np
        import scipy.sparse as sp

        self.np = np
        raw = path.read_bytes()
        n, nnz = (int(v) for v in np.frombuffer(raw, "<u8", 2))
        offset = 16
        rows = np.frombuffer(raw, "<u4", nnz, offset).astype(np.int64)
        cols = np.frombuffer(raw, "<u4", nnz, offset + 4 * nnz).astype(np.int64)
        offset += 8 * nnz
        samples = []
        for _ in range(2):
            omega = float(np.frombuffer(raw, "<f8", 1, offset)[0])
            values = np.frombuffer(raw, "<c16", nnz, offset + 8)
            samples.append((omega, values))
            offset += 8 + 16 * nnz
        self.flux = np.frombuffer(raw, "<f8", n, offset).copy()
        (w1, a1), (w2, a2) = samples
        d = a1.imag / w1
        m = (a1.real - a2.real) / (w2 * w2 - w1 * w1)
        k = a1.real + w1 * w1 * m
        # The three matrices on one upper-triangular CSR pattern.
        upper = rows <= cols
        keys = rows[upper] * n + cols[upper]
        unique, slot = np.unique(keys, return_inverse=True)

        def assemble(values):
            return np.bincount(slot, weights=values[upper], minlength=len(unique))

        self.k, self.m, self.d = assemble(k), assemble(m), assemble(d)
        row_of = unique // n
        indptr = np.zeros(n + 1, dtype=np.int64)
        np.cumsum(np.bincount(row_of, minlength=n), out=indptr[1:])
        self.n = n
        self.ia = indptr
        self.ja = unique % n
        diagonal = self.ja[self.ia[:-1]]
        assert (diagonal == np.arange(n)).all(), "a diagonal entry is missing"
        self.full = sp.csr_matrix(
            (np.ones(len(unique)), self.ja, self.ia), shape=(n, n)
        )
        self.width = None

        self.mkl = _mkl()
        self.pt = np.zeros(64, dtype=np.int64)
        self.iparm = np.zeros(64, dtype=np.int64)
        for index, value in {
            0: 1,  # no defaults
            1: 2,  # nested dissection (METIS)
            7: 2,  # iterative refinement steps
            9: 13,  # pivot perturbation
            10: 1,  # scaling
            12: 1,  # weighted matching
            20: 1,  # Bunch-Kaufman pivoting
            34: 1,  # zero-based indexing
        }.items():
            self.iparm[index] = value
        self.analysed = False

    def __enter__(self) -> Sweep:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Release every factorisation PARDISO holds for this system (phase
        -1). Garbage collection does not: the memory belongs to MKL."""
        if self.analysed:
            self.analysed = False
            empty = self.np.zeros(self.n, dtype=self.np.complex128)
            self._pardiso(-1, empty, empty, empty)

    def _pardiso(self, phase: int, values, b, x) -> None:
        np = self.np

        def ref(value: int):
            return ctypes.byref(ctypes.c_int64(value))

        def ptr(array):
            return array.ctypes.data_as(ctypes.c_void_p)

        perm = np.zeros(self.n, dtype=np.int64)
        error = ctypes.c_int64(0)
        self.mkl.pardiso_64(
            ptr(self.pt),
            ref(1),
            ref(1),
            ref(6),  # complex symmetric
            ref(phase),
            ref(self.n),
            ptr(values),
            ptr(self.ia),
            ptr(self.ja),
            ptr(perm),
            ref(1),
            ptr(self.iparm),
            ref(0),
            ptr(b),
            ptr(x),
            ctypes.byref(error),
        )
        if error.value:
            raise RuntimeError(f"PARDISO phase {phase} failed: {error.value}")

    def solve(
        self, frequency_hz: float, resistance_ohm: float, width_um: float
    ) -> tuple[complex, float]:
        """`(Z, relative residual)` at port 1."""
        np = self.np
        omega = 2.0 * np.pi * frequency_hz / C_UM_PER_S
        values = (self.k - omega**2 * self.m) + 1j * omega * self.d
        resistance = resistance_ohm / 376.730_313_668
        b = (2j * omega / (resistance * width_um)) * self.flux
        x = np.zeros(self.n, dtype=np.complex128)
        if not self.analysed:
            # Set first: a failed analysis can leave memory to release.
            self.analysed = True
            self._pardiso(11, values, b, x)
        self._pardiso(22, values, b, x)
        self._pardiso(33, values, b, x)
        upper = self.full.copy()
        upper.data = values
        diagonal = upper.diagonal()
        product = upper @ x + upper.T @ x - diagonal * x
        residual = float(np.linalg.norm(product - b) / np.linalg.norm(b))
        v = complex(self.flux @ x) / width_um
        return v / (2.0 - v) * resistance_ohm, residual
