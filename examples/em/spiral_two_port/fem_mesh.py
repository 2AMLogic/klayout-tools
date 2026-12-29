"""The FEM mesh of the two-port spiral comparison (klayout-tools issue
#10061), written for `geode_driver/`.

The winding is the `klt mom` fixture's own boxes
(`tests/helpers/mom_winding_fixtures.py`), removed from the volume so that
its walls carry the surface impedance. Two stacks:

- `grounded_oxide`: a perfect ground plane at `z = 0`, permittivity 3.9
  above it. Both solvers represent the ports' return path exactly.
- `wafer`: the recorded fixture's 750 um `1e4 S/m` wafer (er 11.9) over a
  perfect ground at its back. The FEM ports need a return conductor, which
  `klt mom` does not have: a perfectly conducting strap on the wafer surface
  joins the two port feet.

In both, port 1 is a sheet from the reference surface `z = 0` up to the
winding's start terminal, and port 2 is grounded by a perfectly conducting
sheet under the end terminal.

gmsh is needed to build a mesh, not to replay the recorded results:

```bash
uv run --with gmsh==5.0.0 --with numpy python \
    examples/em/spiral_two_port/fem_mesh.py --stack grounded_oxide \
    --h-um 1.2 --out mesh.json
```
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tests"))
from helpers.mom_winding_fixtures import (  # noqa: E402
    THICKNESS_UM,
    WIDTH_UM,
    _tiled_spiral_boxes,
)

OXIDE_EPS = 3.9
WAFER_EPS = 11.9
WAFER_SIGMA_S_PER_M = 1.0e4
WAFER_UM = 750.0
#: The winding occupies `z = 3..5 um`.
Z0_UM, Z1_UM = 3.0, 3.0 + THICKNESS_UM
STACKS = ("grounded_oxide", "wafer")


def footprint() -> list[tuple[float, float, float, float]]:
    return list(_tiled_spiral_boxes())


def port_feet() -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """`(x, y_lo, y_hi)` of the port-1 sheet and `(y, x_lo, x_hi)` of the
    port-2 sheet: the two end faces of the winding."""
    boxes = footprint()
    first, last = boxes[0], boxes[-1]
    return (first[0], first[1], first[3]), (last[1], last[0], last[2])


def strap_rectangles(width_um: float) -> list[tuple[float, float, float, float]]:
    """The L-shaped ground strap on the wafer surface, as two rectangles
    that do not overlap: down from the port-1 foot, then across to the port-2
    foot. It only crosses legs at right angles."""
    (x1, *_), (y2, x_lo, x_hi) = port_feet()
    half = width_um / 2.0
    top = port_feet()[0][2]
    return [
        (x1 - half, y2 + half, x1 + half, top),
        (x_lo, y2 - half, x1 + half, y2 + half),
    ]


class _Domain:
    """The extents of one preset: the box, the port sheets and the strap."""

    def __init__(self, args: argparse.Namespace):
        self.boxes = footprint()
        self.cx = 0.5 * (min(b[0] for b in self.boxes) + max(b[2] for b in self.boxes))
        self.cy = 0.5 * (min(b[1] for b in self.boxes) + max(b[3] for b in self.boxes))
        self.half, self.top = args.box_half_um, args.box_top_um
        self.wafer = args.stack == "wafer"
        self.floor = -WAFER_UM if self.wafer else 0.0
        self.port1, self.port2 = port_feet()
        self.strap = strap_rectangles(args.strap_width_um) if self.wafer else []


def _geometry(occ, domain: _Domain) -> None:
    """The volumes around the winding cavity, with the port sheets and the
    strap embedded in them."""

    def sheet(corners: list[tuple[float, float, float]]) -> tuple[int, int]:
        points = [occ.addPoint(*c) for c in corners]
        lines = [
            occ.addLine(points[i], points[(i + 1) % len(points)])
            for i in range(len(points))
        ]
        return (2, occ.addPlaneSurface([occ.addCurveLoop(lines)]))

    x, y, half = domain.cx - domain.half, domain.cy - domain.half, domain.half
    air = occ.addBox(x, y, 0.0, 2 * half, 2 * half, domain.top)
    legs = [
        (3, occ.addBox(x0, y0, Z0_UM, x1 - x0, y1 - y0, Z1_UM - Z0_UM))
        for x0, y0, x1, y1 in domain.boxes
    ]
    winding, _ = occ.fuse(legs[:1], legs[1:])
    volumes, _ = occ.cut([(3, air)], winding)
    volumes = list(volumes)
    if domain.wafer:
        below = occ.addBox(x, y, domain.floor, 2 * half, 2 * half, WAFER_UM)
        volumes.append((3, below))
    (p1_x, p1_lo, p1_hi), (p2_y, p2_lo, p2_hi) = domain.port1, domain.port2
    sheets = [
        sheet(
            [
                (p1_x, p1_lo, 0),
                (p1_x, p1_hi, 0),
                (p1_x, p1_hi, Z0_UM),
                (p1_x, p1_lo, Z0_UM),
            ]
        ),
        sheet(
            [
                (p2_lo, p2_y, 0),
                (p2_hi, p2_y, 0),
                (p2_hi, p2_y, Z0_UM),
                (p2_lo, p2_y, Z0_UM),
            ]
        ),
    ]
    sheets += [
        sheet([(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)])
        for x0, y0, x1, y1 in domain.strap
    ]
    occ.fragment(volumes, sheets)
    occ.synchronize()


def _distance(box, x: float, y: float, z: float) -> float:
    dx = max(box[0] - x, 0.0, x - box[3])
    dy = max(box[1] - y, 0.0, y - box[4])
    dz = max(box[2] - z, 0.0, z - box[5])
    return (dx * dx + dy * dy + dz * dz) ** 0.5


def _cell_size(args: argparse.Namespace, domain: _Domain):
    """`h` on the winding, the ports and the strap, growing linearly with the
    distance from them."""
    (p1_x, p1_lo, p1_hi), (p2_y, p2_lo, p2_hi) = domain.port1, domain.port2
    fine = [(x0, y0, Z0_UM, x1, y1, Z1_UM) for x0, y0, x1, y1 in domain.boxes]
    fine += [
        (p1_x, p1_lo, 0.0, p1_x, p1_hi, Z0_UM),
        (p2_lo, p2_y, 0.0, p2_hi, p2_y, Z0_UM),
    ]
    strap = [(x0, y0, 0.0, x1, y1, 0.0) for x0, y0, x1, y1 in domain.strap]
    h, slope = args.h_um, args.slope

    def size(_dim, _tag, x, y, z, _lc) -> float:
        value = h + slope * min(_distance(b, x, y, z) for b in fine)
        if strap:
            # The strap's return current is smoother than the winding's.
            nearest = min(_distance(b, x, y, z) for b in strap)
            value = min(value, 2.0 * h + slope * nearest)
        return min(value, args.h_far_um)

    return size


def _tetrahedra(gmsh):
    """`(nodes, tets)` of the generated mesh, unused nodes dropped."""
    import numpy as np

    tags, coords, _ = gmsh.model.mesh.getNodes()
    xyz = np.zeros((int(tags.max()) + 1, 3))
    xyz[tags.astype(np.int64)] = coords.reshape(-1, 3)
    tets = []
    for dim, volume in gmsh.model.getEntities(3):
        types, _, nodes = gmsh.model.mesh.getElements(dim, volume)
        for element_type, conn in zip(types, nodes, strict=True):
            assert element_type == 4, "first-order tetrahedra only"
            tets.append(conn.reshape(-1, 4).astype(np.int64))
    tets = np.concatenate(tets)
    used = np.unique(tets)
    renumber = np.full(len(xyz), -1, dtype=np.int64)
    renumber[used] = np.arange(len(used))
    return xyz[used], renumber[tets]


def _faces(nodes, tets, domain: _Domain) -> dict[str, Any]:
    """The winding's walls, the port sheet and the perfect conductors, picked
    by position and checked against their areas."""
    import numpy as np

    faces = np.concatenate(
        [tets[:, list(c)] for c in ((0, 1, 2), (0, 1, 3), (0, 2, 3), (1, 2, 3))]
    )
    faces, count = np.unique(np.sort(faces, axis=1), axis=0, return_counts=True)
    corners = nodes[faces]
    centroid = corners.mean(axis=1)
    area = 0.5 * np.linalg.norm(
        np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1
    )
    tol = 1e-6

    def on(axis: int, value: float):
        return (np.abs(corners[:, :, axis] - value) < tol).all(axis=1)

    def inside(axis: int, lo: float, hi: float):
        c = corners[:, :, axis]
        return ((c > lo - tol) & (c < hi + tol)).all(axis=1)

    cx, cy, half = domain.cx, domain.cy, domain.half
    walls = (
        on(0, cx - half)
        | on(0, cx + half)
        | on(1, cy - half)
        | on(1, cy + half)
        | on(2, domain.floor)
        | on(2, domain.top)
    )
    (p1_x, p1_lo, p1_hi), (p2_y, p2_lo, p2_hi) = domain.port1, domain.port2
    picked = {
        "winding": (count == 1) & ~walls,
        "port1": on(0, p1_x) & inside(1, p1_lo, p1_hi) & inside(2, 0.0, Z0_UM),
        "port2": on(1, p2_y) & inside(0, p2_lo, p2_hi) & inside(2, 0.0, Z0_UM),
        "strap": np.zeros(len(faces), dtype=bool),
    }
    for x0, y0, x1, y1 in domain.strap:
        x, y = centroid[:, 0], centroid[:, 1]
        picked["strap"] |= (x > x0) & (x < x1) & (y > y0) & (y < y1) & on(2, 0.0)

    # The winding's surface: every leg's walls less the faces shared between
    # consecutive legs.
    legs = sum(
        2 * ((x1 - x0) * (y1 - y0) + ((x1 - x0) + (y1 - y0)) * THICKNESS_UM)
        for x0, y0, x1, y1 in domain.boxes
    )
    expected = {
        "winding": legs - 2 * (len(domain.boxes) - 1) * WIDTH_UM * THICKNESS_UM,
        "port1": (p1_hi - p1_lo) * Z0_UM,
        "port2": (p2_hi - p2_lo) * Z0_UM,
        "strap": sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in domain.strap),
    }
    for name, value in expected.items():
        found = area[picked[name]].sum()
        assert abs(found - value) < 1e-6 * max(value, 1.0), (
            f"{name}: meshed area {found} um^2, expected {value}"
        )
    pec = ((count == 1) & walls) | picked["port2"] | picked["strap"]
    return {
        "conductor_faces": faces[picked["winding"]].tolist(),
        "port_faces": faces[picked["port1"]].tolist(),
        "pec_faces": faces[pec].tolist(),
    }


def build(args: argparse.Namespace) -> dict[str, Any]:
    import gmsh
    import numpy as np

    domain = _Domain(args)
    gmsh.initialize()
    gmsh.option.setNumber("General.Verbosity", 1)
    gmsh.model.add("spiral")
    _geometry(gmsh.model.occ, domain)
    gmsh.model.mesh.setSizeCallback(_cell_size(args, domain))
    for name in ("FromPoints", "FromCurvature", "ExtendFromBoundary"):
        gmsh.option.setNumber(f"Mesh.MeshSize{name}", 0)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    gmsh.model.mesh.generate(3)
    nodes, tets = _tetrahedra(gmsh)
    gmsh.finalize()

    in_wafer = nodes[tets][:, :, 2].mean(axis=1) < 0.0
    _, p1_lo, p1_hi = domain.port1
    return {
        "nodes": nodes.tolist(),
        "tets": tets.tolist(),
        "eps_r": np.where(in_wafer, WAFER_EPS, OXIDE_EPS).tolist(),
        "sigma_s_per_m": np.where(in_wafer, WAFER_SIGMA_S_PER_M, 0.0).tolist(),
        **_faces(nodes, tets, domain),
        "port_width_um": p1_hi - p1_lo,
        "port_length_um": Z0_UM,
    }


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--stack", choices=STACKS, required=True)
    p.add_argument("--h-um", type=float, default=1.2, help="cell size on the winding")
    p.add_argument("--slope", type=float, default=0.5, help="size growth per um")
    p.add_argument("--h-far-um", type=float, default=80.0)
    p.add_argument("--box-half-um", type=float, default=300.0)
    p.add_argument("--box-top-um", type=float, default=300.0)
    p.add_argument("--strap-width-um", type=float, default=2.0)
    p.add_argument("--out", type=Path, required=True)
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    mesh = build(args)
    args.out.write_text(json.dumps(mesh))
    print(
        json.dumps(
            {
                "n_nodes": len(mesh["nodes"]),
                "n_tets": len(mesh["tets"]),
                "n_conductor_faces": len(mesh["conductor_faces"]),
                "n_port_faces": len(mesh["port_faces"]),
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
