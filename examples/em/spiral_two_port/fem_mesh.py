"""The FEM mesh of the two-port spiral comparison (klayout-tools issue
#10061), written for `geode_driver/`.

The winding is the `klt mom` fixture's own boxes
(`tests/helpers/mom_winding_fixtures.py`), removed from the volume so that
its walls carry the surface impedance. Layer heights and materials are read
from the stackup `klt mom` is given (`stack_inputs`). Two stacks:

- `grounded_oxide`: a perfect ground plane at `z = 0`, permittivity 3.9
  above it. Both solvers represent the ports' return path exactly.
- `wafer`: the recorded fixture's 750 um `1e4 S/m` wafer (er 11.9) over a
  perfect ground at its back. The FEM ports need a return conductor, which
  `klt mom` does not have: a perfectly conducting strap on the wafer surface
  joins the two port feet.

Both stacks drive the sheet under the lexicographically smaller terminal
(port 1 in `klt mom`) and short the sheet under the other terminal (port 2).
Each sheet spans the gap from the reference surface at `z = 0` to the winding.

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
import math
import sys
from pathlib import Path
from typing import Any, NamedTuple

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from spiral_mom import mom_stackup  # noqa: E402
from spiral_runs import STACKS  # noqa: E402

from helpers.mom_winding_fixtures import (  # noqa: E402
    THICKNESS_UM,
    WIDTH_UM,
    _tiled_spiral_boxes,
)


def stack_inputs(stack: str) -> dict[str, Any]:
    """`stack`'s layer heights and materials, as `klt mom` is given them: the
    winding, the oxide above `z = 0` and the substrate below it (if any)."""
    inputs: dict[str, Any] = {"substrate": None}
    for layer in mom_stackup(stack):
        z_um = [layer["z0_um"], layer["z1_um"]]
        if "conductor" in layer:
            inputs["winding_z_um"] = z_um
            inputs["winding_conductivity_s_per_m"] = layer["conductivity_S_per_m"]
            continue
        inputs["substrate" if layer["z1_um"] <= 0.0 else "oxide"] = {
            "z_um": z_um,
            "eps_r": layer["permittivity"],
            "sigma_s_per_m": layer.get("conductivity_S_per_m", 0.0),
        }
    return inputs


#: The winding's `z` extent, the same over either reference.
Z0_UM, Z1_UM = stack_inputs("wafer")["winding_z_um"]


def footprint() -> list[tuple[float, float, float, float]]:
    return list(_tiled_spiral_boxes())


class _Sheet(NamedTuple):
    """Opposite XY ends of a terminal foot, ordered from low to high."""

    lo: tuple[float, float]
    hi: tuple[float, float]

    @property
    def center_um(self) -> tuple[float, float]:
        return ((self.lo[0] + self.hi[0]) / 2, (self.lo[1] + self.hi[1]) / 2)

    @property
    def width_um(self) -> float:
        return math.dist(self.lo, self.hi)

    def faces(self, corners):
        """Triangles wholly within this axis-aligned vertical sheet."""
        import numpy as np

        lower, upper = np.array((*self.lo, 0.0)), np.array((*self.hi, Z0_UM))
        return ((corners >= lower - 1e-6) & (corners <= upper + 1e-6)).all(axis=(1, 2))


class _Domain:
    """The extents of one preset: the box, the port sheets and the strap."""

    def __init__(self, args: argparse.Namespace):
        self.boxes = footprint()
        self.cx = 0.5 * (min(b[0] for b in self.boxes) + max(b[2] for b in self.boxes))
        self.cy = 0.5 * (min(b[1] for b in self.boxes) + max(b[3] for b in self.boxes))
        self.half, self.top = args.box_half_um, args.box_top_um
        self.wafer = args.stack == "wafer"
        self.inputs = stack_inputs(args.stack)
        self.floor = self.inputs["substrate"]["z_um"][0] if self.wafer else 0.0
        first, last = self.boxes[0], self.boxes[-1]
        start = _Sheet((first[0], first[1]), (first[0], first[3]))
        end = _Sheet((last[0], last[1]), (last[2], last[1]))
        self.sheets = (start, end)  # drawing order for gmsh
        self.driven, self.shorted = sorted(self.sheets, key=lambda s: s.center_um)
        self.strap = []
        if self.wafer:
            # Down from the drawing's start, then across to its end.
            half = args.strap_width_um / 2
            x, y = start.lo[0], end.lo[1]
            self.strap = [
                (x - half, y + half, x + half, start.hi[1]),
                (end.lo[0], y - half, x + half, y + half),
            ]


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
        below = occ.addBox(x, y, domain.floor, 2 * half, 2 * half, -domain.floor)
        volumes.append((3, below))
    sheets = [
        sheet([(*s.lo, 0), (*s.hi, 0), (*s.hi, Z0_UM), (*s.lo, Z0_UM)])
        for s in domain.sheets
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
    fine = [(x0, y0, Z0_UM, x1, y1, Z1_UM) for x0, y0, x1, y1 in domain.boxes]
    fine += [(*s.lo, 0.0, *s.hi, Z0_UM) for s in domain.sheets]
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

    cx, cy, half = domain.cx, domain.cy, domain.half
    walls = (
        on(0, cx - half)
        | on(0, cx + half)
        | on(1, cy - half)
        | on(1, cy + half)
        | on(2, domain.floor)
        | on(2, domain.top)
    )
    picked = {
        "winding": (count == 1) & ~walls,
        "driven": domain.driven.faces(corners),
        "shorted": domain.shorted.faces(corners),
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
        "driven": domain.driven.width_um * Z0_UM,
        "shorted": domain.shorted.width_um * Z0_UM,
        "strap": sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in domain.strap),
    }
    for name, value in expected.items():
        found = area[picked[name]].sum()
        assert abs(found - value) < 1e-6 * max(value, 1.0), (
            f"{name}: meshed area {found} um^2, expected {value}"
        )
    pec = ((count == 1) & walls) | picked["shorted"] | picked["strap"]
    return {
        "conductor_faces": faces[picked["winding"]].tolist(),
        "port_faces": faces[picked["driven"]].tolist(),
        "pec_faces": faces[pec].tolist(),
    }


def _materials(nodes, tets, domain: _Domain) -> dict[str, list[float]]:
    """Each tetrahedron's permittivity and conductivity, by its side of
    `z = 0`."""
    import numpy as np

    below = nodes[tets][:, :, 2].mean(axis=1) < 0.0
    oxide = domain.inputs["oxide"]
    substrate = domain.inputs["substrate"] or oxide
    return {
        key: np.where(below, substrate[key], oxide[key]).tolist()
        for key in ("eps_r", "sigma_s_per_m")
    }


def build(args: argparse.Namespace) -> dict[str, Any]:
    import gmsh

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

    return {
        "nodes": nodes.tolist(),
        "tets": tets.tolist(),
        **_materials(nodes, tets, domain),
        **_faces(nodes, tets, domain),
        "port1_um": list(domain.driven.center_um),
        "port_width_um": domain.driven.width_um,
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
