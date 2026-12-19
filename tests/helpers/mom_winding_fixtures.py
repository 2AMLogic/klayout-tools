"""Analytic fixtures for the 45-degree winding tests of ``klt mom`` (issue #9434).

Shared by ``tests/test_mom_polygon_winding.py``; split out of it so the test
module stays under the per-file size limit
(``scripts/check_file_size_baseline.py``). Everything here builds a layout or
a request -- no assertions and no test collection.

Fixtures are built analytically: a centreline polyline plus a width, offset
by half the width on both sides with mitered (sharp) joins and square-cut
ends -- the one construction the decomposition must invert. The two-turn
square spiral (`_spiral_vertices`, `_tiled_spiral_boxes`) is transcribed from
`tests/test_mom_pypeec_cross_validation.py`, as `native/mom` does, because
that module skips without the external PyPEEC oracle; chamfering its corners
gives the octagonal spiral (`_octagonal_centreline`).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import klayout.db as kdb

from klayout_tools.mom import run_mom

# The shared spiral benchmark (same constants as the PyPEEC cross-check).
TURNS = 2
START_SIDE_UM = 60.0
PITCH_GROWTH_UM = 15.0
WIDTH_UM = 2.0
THICKNESS_UM = 2.0
RESISTIVITY_OHM_M = 1.75e-8
CONDUCTIVITY_S_PER_M = 1.0 / RESISTIVITY_OHM_M
CHAMFER_UM = 5.0


def _spiral_vertices() -> list[tuple[float, float]]:
    """The square spiral's centreline vertices, in micrometres -- east,
    north, west, south, with the leg length growing by `PITCH_GROWTH_UM`
    after every second leg."""
    directions = [(1.0, 0.0), (0.0, 1.0), (-1.0, 0.0), (0.0, -1.0)]
    x, y = 0.0, 0.0
    side = START_SIDE_UM
    vertices = [(x, y)]
    for leg in range(TURNS * 4):
        dx, dy = directions[leg % 4]
        x, y = x + dx * side, y + dy * side
        vertices.append((x, y))
        if leg % 2 == 1:
            side += PITCH_GROWTH_UM
    return vertices


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1])


def _unit(d):
    n = math.hypot(*d)
    return (d[0] / n, d[1] / n)


def _left(d):
    return (-d[1], d[0])


def _mitered_outline(centerline, width):
    """The closed outline of a constant-width trace along `centerline`: both
    sides offset by half the width with mitered (sharp) joins, square-cut
    ends, counter-clockwise."""
    n = len(centerline) - 1
    half = width / 2.0

    def side(h):
        out = []
        for i, p in enumerate(centerline):
            d1 = _unit(_sub(centerline[min(i + 1, n)], centerline[min(i, n - 1)]))
            if i in (0, n):
                n1 = _left(d1)
                out.append((p[0] + h * n1[0], p[1] + h * n1[1]))
                continue
            d0 = _unit(_sub(p, centerline[i - 1]))
            n0, n1 = _left(d0), _left(d1)
            cross01 = d0[0] * d1[1] - d0[1] * d1[0]
            t = h * ((n1[0] - n0[0]) * d1[1] - (n1[1] - n0[1]) * d1[0]) / cross01
            out.append((p[0] + h * n0[0] + t * d0[0], p[1] + h * n0[1] + t * d0[1]))
        return out

    pts = side(-half)
    pts.extend(reversed(side(half)))
    return pts


def _chamfered(vertices, chamfer):
    """The same centreline with every interior 90-degree corner cut by a
    45-degree leg: an octagonal spiral's legs alternate axis-aligned and
    diagonal."""
    out = [vertices[0]]
    for i in range(1, len(vertices) - 1):
        d_in = _unit(_sub(vertices[i], vertices[i - 1]))
        d_out = _unit(_sub(vertices[i + 1], vertices[i]))
        out.append(
            (vertices[i][0] - chamfer * d_in[0], vertices[i][1] - chamfer * d_in[1])
        )
        out.append(
            (vertices[i][0] + chamfer * d_out[0], vertices[i][1] + chamfer * d_out[1])
        )
    out.append(vertices[-1])
    return out


def _octagonal_centreline():
    return _chamfered(_spiral_vertices(), CHAMFER_UM)


def _length(polyline):
    return sum(
        math.dist(a, b) for a, b in zip(polyline[:-1], polyline[1:], strict=True)
    )


def _rotated_45(points):
    c = math.sqrt(0.5)
    return [(c * (x - y), c * (x + y)) for x, y in points]


def _dbu(value_um: float) -> int:
    return int(round(value_um / 0.001))


def _write_polygons(path: Path, outlines) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    shapes = top.shapes(layout.layer(1, 0))
    for outline in outlines:
        shapes.insert(kdb.DPolygon([kdb.DPoint(x, y) for x, y in outline]))
    layout.write(str(path))


def _write_boxes(path: Path, boxes) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    shapes = top.shapes(layout.layer(1, 0))
    for x0, y0, x1, y1 in boxes:
        shapes.insert(kdb.Box.new(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1)))
    layout.write(str(path))


def _spec(path: Path, **extra) -> None:
    path.write_text(
        json.dumps(
            {
                "background_permittivity": 1.0,
                "panel_size_um": 5.0,
                "compute_inductance": True,
                "filament_size_um": 1.0,
                "stackup": [
                    {
                        "layer": "1/0",
                        "conductor": "winding",
                        "z0_um": 0.0,
                        "z1_um": THICKNESS_UM,
                        "conductivity_S_per_m": CONDUCTIVITY_S_PER_M,
                    }
                ],
                **extra,
            }
        )
    )


def _solve(tmp_path: Path, name: str, *, outlines=(), boxes=(), **extra) -> dict:
    gds, spec = tmp_path / f"{name}.gds", tmp_path / f"{name}.mom.json"
    if outlines:
        _write_polygons(gds, outlines)
    else:
        _write_boxes(gds, boxes)
    _spec(spec, **extra)
    return run_mom(str(gds), str(spec))


def _tiled_spiral_boxes():
    """The benchmark spiral's eight tiled legs (`_leg_boxes_and_signs` of the
    PyPEEC cross-check): each corner square belongs to the leg leaving it."""
    vertices = _spiral_vertices()
    out = []
    last = len(vertices) - 2
    step = WIDTH_UM / 2.0
    for index, ((x0, y0), (x1, y1)) in enumerate(
        zip(vertices[:-1], vertices[1:], strict=True)
    ):
        if abs(x1 - x0) > abs(y1 - y0):
            sign = 1.0 if x1 > x0 else -1.0
            a = x0 + (sign * step if index > 0 else 0.0)
            b = x1 + (sign * step if index < last else 0.0)
            out.append((min(a, b), y0 - step, max(a, b), y0 + step))
        else:
            sign = 1.0 if y1 > y0 else -1.0
            a = y0 + (sign * step if index > 0 else 0.0)
            b = y1 + (sign * step if index < last else 0.0)
            out.append((x0 - step, min(a, b), x0 + step, max(a, b)))
    return out
