"""Estimates of what the two solvers of the two-port spiral comparison cannot
match (klayout-tools issue #10061). Pure Python, independent of both.

- **Closure.** The FEM's lumped ports and, over the wafer, its return strap
  are conductors that carry the port current. `klt mom` has none of them: its
  series branch is the winding's own partial inductance between the reference
  planes. `closure_h` is what the extra filaments add to the Neumann sum.
- **Cross-section.** `klt mom` is a thin wire of the equal-area radius with
  a fixed DC resistance; the FEM solves how the current spreads over the
  surface of the 2 x 2 um square. `cross_section` is the 2-D (TEM) solution
  of one straight run: its inductance against the thin wire's, and the loss
  of that current distribution against a uniform one.

Both are first-order estimates. They are reported beside the comparison and
are not part of its error estimate.
"""

from __future__ import annotations

import math

from spiral_runs import PATH_UM, WIDTH_UM

MU0_OVER_4PI = 1.0e-7

#: Equal-area-circle radius of the square section (`klt mom`'s wire).
RADIUS_UM = math.sqrt(WIDTH_UM * WIDTH_UM / math.pi)

#: The winding's end terminals, um, and the reference planes' heights.
PORT_1, PORT_2 = (0.0, 0.0), (-30.0, -30.0)
HEIGHT_UM = 4.0
FOOT_UM = 3.0

#: Quadrature points per um of filament.
_DENSITY = 2.0


def winding() -> list[tuple[tuple[float, float, float], tuple[float, float, float]]]:
    """The spiral's centreline legs, start to end."""
    x, y, side, out = 0.0, 0.0, 60.0, []
    for leg in range(8):
        dx, dy = ((1, 0), (0, 1), (-1, 0), (0, -1))[leg % 4]
        end = (x + dx * side, y + dy * side)
        out.append(((x, y, HEIGHT_UM), (*end, HEIGHT_UM)))
        x, y = end
        if leg % 2:
            side += 15.0
    return out


def _closure(stack: str):
    """The filaments that take the current from port 2 back to port 1: down
    the port-2 sheet, along the strap (wafer only; the ground plane of the
    other stack is the image) and up the port-1 sheet."""
    down = ((*PORT_2, FOOT_UM), (*PORT_2, 0.0))
    up = ((*PORT_1, 0.0), (*PORT_1, FOOT_UM))
    if stack == "grounded_oxide":
        return [down, up]
    corner = (PORT_1[0], PORT_2[1], 0.0)
    return [down, ((*PORT_2, 0.0), corner), (corner, (*PORT_1, 0.0)), up]


def _image(segment):
    """The image in a perfect conductor at `z = 0`: the path mirrored, with
    its current reversed (so horizontal current flips and vertical current
    does not)."""
    a, b = segment
    return (b[0], b[1], -b[2]), (a[0], a[1], -a[2])


def _points(segment):
    a, b = segment
    length = math.dist(a, b)
    n = max(4, int(length * _DENSITY))
    step = [(b[k] - a[k]) / n for k in range(3)]
    return [tuple(a[k] + (i + 0.5) * step[k] for k in range(3)) for i in range(n)], step


def mutual_h(p, q) -> float:
    """Neumann partial mutual inductance of two straight filaments, with the
    reduced thin-wire kernel `1 / sqrt(a^2 + R^2)`."""
    (points_p, dp), (points_q, dq) = _points(p), _points(q)
    dot = sum(u * v for u, v in zip(dp, dq, strict=True))
    if dot == 0.0:
        return 0.0
    a2 = RADIUS_UM**2
    total = sum(
        1.0
        / math.sqrt(a2 + (i[0] - j[0]) ** 2 + (i[1] - j[1]) ** 2 + (i[2] - j[2]) ** 2)
        for i in points_p
        for j in points_q
    )
    return MU0_OVER_4PI * dot * total * 1e-6


def closure_h(stack: str) -> float:
    """What the closure adds to the winding's inductance: its own partial
    inductance and twice its mutual with the winding. Over the ground plane
    every filament also couples to the images."""
    extra, legs = _closure(stack), winding()
    grounded = stack == "grounded_oxide"

    def coupled(p, q) -> float:
        return mutual_h(p, q) + (mutual_h(p, _image(q)) if grounded else 0.0)

    own = sum(coupled(p, q) for p in extra for q in extra)
    return own + 2.0 * sum(coupled(p, q) for p in extra for q in legs)


def _log_integral(p, a, b) -> float:
    """Integral of `ln |p - r|` over the straight 2-D segment `a -> b`."""
    length = math.dist(a, b)
    ux, uz = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    t = (p[0] - a[0]) * ux + (p[1] - a[1]) * uz
    d = abs((p[0] - a[0]) * uz - (p[1] - a[1]) * ux)

    def antiderivative(s: float) -> float:
        value = 0.5 * s * math.log(s * s + d * d) - s
        return value + (d * math.atan(s / d) if d > 0.0 else 0.0)

    return antiderivative(length - t) - antiderivative(-t)


def _solve(matrix: list[list[float]], rhs: list[float]) -> list[float]:
    """Gaussian elimination with partial pivoting."""
    n = len(rhs)
    rows = [[*row, value] for row, value in zip(matrix, rhs, strict=True)]
    for k in range(n):
        pivot = max(range(k, n), key=lambda i: abs(rows[i][k]))
        rows[k], rows[pivot] = rows[pivot], rows[k]
        for i in range(k + 1, n):
            factor = rows[i][k] / rows[k][k]
            rows[i][k:] = [
                x - factor * y for x, y in zip(rows[i][k:], rows[k][k:], strict=True)
            ]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        tail = sum(rows[i][j] * x[j] for j in range(i + 1, n))
        x[i] = (rows[i][n] - tail) / rows[i][i]
    return x


def tem_line(corners, image: bool) -> tuple[float, float]:
    """A perfect conductor with the closed outline `corners` (`(x, z)` um),
    over a perfect plane at `z = 0` when `image`. Returns `(q, k)`: `q` the
    capacitance per length over `2 pi eps`, and `k` the loss of its surface
    current in a uniform surface resistance relative to a uniform current of
    the same total. Without `image` the return is at a unit radius, so only
    differences of `1 / q` between outlines mean anything."""
    a_side = list(zip(corners, corners[1:] + corners[:1], strict=True))
    per_side = 160 // len(a_side)
    panels = []
    for a, b in a_side:
        # Panel ends crowd toward the corners, where the charge peaks.
        t = [
            0.5 * (1.0 - math.cos(math.pi * i / per_side)) for i in range(per_side + 1)
        ]
        ends = [(a[0] + v * (b[0] - a[0]), a[1] + v * (b[1] - a[1])) for v in t]
        panels += list(zip(ends, ends[1:], strict=False))
    matrix = []
    for a, b in panels:
        p = (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))
        row = []
        for c, d in panels:
            value = -_log_integral(p, c, d)
            if image:
                value += _log_integral(p, (c[0], -c[1]), (d[0], -d[1]))
            row.append(value)
        matrix.append(row)
    charge = _solve(matrix, [1.0] * len(panels))
    lengths = [math.dist(a, b) for a, b in panels]
    total = sum(c * w for c, w in zip(charge, lengths, strict=True))
    square = sum(c * c * w for c, w in zip(charge, lengths, strict=True))
    return total, sum(lengths) * square / total**2


def cross_section(stack: str) -> dict[str, float]:
    """`klt mom`'s thin wire against the square's own current, per the whole
    path: `inductance_h` what the wire adds, `loss_factor` the square's
    surface-current loss over the uniform (DC) loss. Over the ground plane
    the section sits at `z = 3..5 um`; over the wafer, which images little
    of the magnetic field at these frequencies, it is taken in free space."""
    half = WIDTH_UM / 2.0
    square = [(-half, 3.0), (half, 3.0), (half, 5.0), (-half, 5.0)]
    grounded = stack == "grounded_oxide"
    q, loss = tem_line(square, grounded)
    # The thin wire: `ln(2h / a)` over the plane, `ln(1 / a)` in free space.
    reach = 2.0 * HEIGHT_UM if grounded else 1.0
    wire = math.log(reach / RADIUS_UM)
    extra = 2.0e-7 * PATH_UM * 1e-6 * (wire - 1.0 / q)
    return {"inductance_h": extra, "loss_factor": loss}
