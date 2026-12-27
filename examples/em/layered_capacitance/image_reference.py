# /// script
# dependencies = ["numpy"]
# ///
"""Independent image-series reference for the two plates in test_mom_layered.

Run with uv run --script image_reference.py. Coordinates are in micrometres.
Integrate each image over the entire rectangular source exactly, including
fringing on a finite plate via the solved nonuniform panel charges. No
klt kernel, panel quadrature, near/far cutoff or Sommerfeld integral.
"""

from __future__ import annotations

import math

import numpy as np

EPS0 = 8.8541878128e-12


def panel_average(n, height):
    """Rectangle integral of 1/r divided by the area, on the displacement grid."""
    edge = 2 / n
    dx, dy = np.indices((n, n)) * edge
    total = np.zeros_like(dx)
    for sx in (-1, 1):
        for sy in (-1, 1):
            x, y = dx + sx * edge / 2, dy + sy * edge / 2
            primitive = x * np.arcsinh(y / np.hypot(x, height)) + y * np.arcsinh(
                x / np.hypot(y, height)
            )
            if height:
                r = np.sqrt(x**2 + y**2 + height**2)
                primitive -= height * np.arctan(x * y / (height * r))
            total += sx * sy * primitive
    return total / edge**2


def admittance(n, frequency):
    """Two aligned 2 x 2 plates at z = 2, 0 over a grounded 1 um slab."""
    omega = math.tau * frequency
    eps = 6 - 1j * 0.12 / (omega * EPS0)
    reflection = (3.9 - eps) / (3.9 + eps)
    indices = np.indices((n, n)).reshape(2, -1)
    dx, dy = np.abs(indices[:, :, None] - indices[:, None, :])
    blocks = []
    for z in (2, 0):
        row = []
        for zs in (2, 0):
            green = panel_average(n, abs(z - zs)) + reflection * panel_average(
                n, z + zs
            )
            # PEC under the slab. K - (1-K²) sum K^(m-1) exp(-2mk h).
            coeff = reflection**2 - 1
            m = 1
            while abs(coeff) > 1e-14:
                green += coeff * panel_average(n, z + zs + 2 * m)
                coeff *= reflection
                m += 1
            row.append(green[dx, dy])
        blocks.append(row)
    drives = np.repeat(np.eye(2), n * n, axis=0)
    c = drives.T @ np.linalg.solve(np.block(blocks), drives)
    return 1j * omega * c * (4 * math.pi * EPS0 * 3.9 * 1e-6)


if __name__ == "__main__":
    for mesh in (8, 16, 32):
        for freq in (5e8, 2e9):
            print(mesh, freq, admittance(mesh, freq))
