# /// script
# dependencies = ["numpy"]
# ///
"""Independent image-series references for a pad on a thin layer (#10662).

Run with uv run --script thin_layer_reference.py. Coordinates are in
micrometres. Each stack's Green's function is its closed-form image series
(no Sommerfeld integral): a grounded slab seen from above or from inside,
and the single complex image over a lossy half-space. Every image is
integrated over its square source analytically -- the self term at the
panel centre, each mutual term as the centroid collocation, with no near or
far cutoff. No klt kernel, panel quadrature or remainder.

`native/mom/src/solver/tests/layered_limit.rs` checks the production self
term against these series with the production mutual-term rule; this script
is the fully analytic form of the same references.
"""

from __future__ import annotations

import math

import numpy as np

EPS0 = 8.854_187_812_8e-12
F_HZ = 1.0e9


def quadrant(x, y, height):
    """int_0^x int_0^y du dv / sqrt(u^2 + v^2 + height^2)."""
    primitive = x * np.arcsinh(y / np.hypot(x, height)) + y * np.arcsinh(
        x / np.hypot(y, height)
    )
    if np.any(height):
        r = np.sqrt(x**2 + y**2 + height**2)
        # ``height * arctan(x y / (height r))`` tends to 0 with the height.
        safe = np.where(height > 0, height, 1.0)
        primitive = primitive - height * np.arctan(x * y / (safe * r))
    return primitive


def square_average(dx, dy, side, height):
    """Average of 1/sqrt(rho^2 + height^2) over a square of side ``side``
    whose centre is ``(dx, dy)`` away, per image height."""
    dx, dy, height = np.broadcast_arrays(dx, dy, height)
    total = np.zeros_like(dx, dtype=float)
    for sx in (-1, 1):
        for sy in (-1, 1):
            total += sx * sy * quadrant(dx + sx * side / 2, dy + sy * side / 2, height)
    return total / side**2


def grounded_slab_from_above(eps_slab, eps_top, h, zs, z, bounces=200):
    """Unit charge at ``zs`` in the half-space ``eps_top`` over the slab
    ``0..h`` of ``eps_slab`` on a PEC plane, seen at ``z >= h``. The spectral
    bottom reflection ``(-r - E)/(1 + r E)`` in powers of the slab bounce
    ``E = exp(-2 k h)``."""
    r = (eps_slab - eps_top) / (eps_slab + eps_top)
    coefficients = [1 / eps_top, -r / eps_top]
    heights = [abs(z - zs), zs + z - 2 * h]
    for n in range(1, bounces + 1):
        coefficients.append((r * r - 1) * (-r) ** (n - 1) / eps_top)
        heights.append(zs + z - 2 * h + 2 * n * h)
    return np.array(coefficients), np.array(heights)


def grounded_slab_inside(eps_slab, eps_top, h, zs, z, bounces=200):
    """Unit charge inside that slab (``0 < zs < h``), seen at ``z`` inside it:
    the ground image ``-1``, the top reflection ``r`` and their round trip
    ``-r`` repeat with every bounce ``(-r)^n``."""
    r = (eps_slab - eps_top) / (eps_slab + eps_top)
    d = abs(z - zs)
    coefficients, heights = [], []
    for n in range(bounces + 1):
        q = (-r) ** n / eps_slab
        bounce = 2 * n * h
        coefficients += [q, -q, q * r, -q * r]
        heights += [
            d + bounce,
            z + zs + bounce,
            2 * h - z - zs + bounce,
            2 * h - d + bounce,
        ]
    return np.array(coefficients), np.array(heights)


def lossy_half_space(eps_oxide, eps_below, zs, z):
    """Unit charge at ``zs`` in the oxide over a half-space of complex
    permittivity ``eps_below``: the image ``K = (eps_ox - eps_below) /
    (eps_ox + eps_below)`` at the mirror point."""
    k = (eps_oxide - eps_below) / (eps_oxide + eps_below)
    return np.array([1 / eps_oxide, k / eps_oxide]), np.array([abs(z - zs), z + zs])


def capacitance(centres, side, coefficients, heights):
    """Maxwell capacitance (fF) at unit potential of one conductor of square
    panels."""
    count = len(centres)
    p = np.zeros((count, count), dtype=complex)
    for i in range(count):
        p[i, i] = np.sum(coefficients * square_average(0.0, 0.0, side, heights))
        for j in range(i + 1, count):
            dx = abs(centres[i][0] - centres[j][0])
            dy = abs(centres[i][1] - centres[j][1])
            value = np.sum(coefficients * square_average(dx, dy, side, heights))
            p[i, j] = value
            p[j, i] = value
    charge = np.linalg.solve(p, np.ones(count))
    return 4 * math.pi * EPS0 * 1e9 * charge.sum()


def grid(side, panel):
    count = int(round(side / panel))
    edges = (np.arange(count) + 0.5) * panel
    return [(x, y) for x in edges for y in edges]


def fixtures():
    """(label, panel centres, coefficients, heights) -- the table of #10662."""
    pad = grid(8.0, 1.0)
    lossless = [
        (
            "one 1 um panel on a 0.05 um eps 6 layer over a PEC plane, air above",
            [(0.5, 0.5)],
            grounded_slab_from_above(6, 1, 0.05, 0.05, 0.05),
        ),
        (
            "8 um pad on the same layer, air above",
            pad,
            grounded_slab_from_above(6, 1, 0.05, 0.05, 0.05),
        ),
        (
            "8 um pad on the same layer, eps 5.99 above",
            pad,
            grounded_slab_from_above(6, 5.99, 0.05, 0.05, 0.05),
        ),
        (
            "8 um pad inside a 1 um eps 6 layer, 0.05 um above the plane",
            pad,
            grounded_slab_inside(6, 1, 1.0, 0.05, 0.05),
        ),
    ]
    for label, centres, (coefficients, heights) in lossless:
        yield label, centres, coefficients, heights
    # The pad sits on top of the oxide; the oxide (eps 3.9) continues above.
    for sigma, oxide in [
        (1000, 0.2),
        (1000, 0.1),
        (1000, 0.05),
        (1000, 0.02),
        (10, 0.02),
    ]:
        silicon = complex(11.9, -sigma / (2 * math.pi * F_HZ * EPS0))
        yield (
            f"8 um pad on a {oxide} um oxide over silicon, sigma = {sigma} S/m",
            pad,
            *lossy_half_space(3.9, silicon, oxide, oxide),
        )


if __name__ == "__main__":
    for label, centres, coefficients, heights in fixtures():
        value = capacitance(centres, 1.0, coefficients, heights)
        print(f"{value.real:.6f} {value.imag:+.6f}j  {label}")
