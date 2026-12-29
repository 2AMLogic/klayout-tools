"""The `klt mom` side of the substrate eddy-current comparison: the loop's
geometry, the closed current path and the conductivity on/off runs.
`compare.py` puts `src/` on the path before importing this.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb

from klayout_tools import mom

FREQUENCIES_HZ = [1e9, 1e10]
SIGMA_S_PER_M = 1.0e4
#: Axial cell size of the `klt mom` eddy term, um: 5 is the default; the
#: recorded reference is the smallest. The term integrates each pair of cells
#: (#11944), so the sizes agree to 1e-7: the sweep checks that they do.
MOM_SEGMENT_UM = [5.0, 1.0, 0.5, 0.25]

#: Four 2 x 2 um bars, 5 um above the wafer surface, forming a 100 um square.
LOOP = [
    {"layer": f"{layer}/0", "conductor": name, "z0_um": 5.0, "z1_um": 7.0}
    for layer, name in enumerate(("south", "east", "north", "west"), start=1)
]
#: Current direction of each bar along its own positive axis, in loop order.
SIGNS = {"south": 1.0, "east": 1.0, "north": -1.0, "west": -1.0}
#: `klt mom` runs a box's current between the centres of its end faces, so
#: each box ends at the corner-square centres (1 and 99 um): the centrelines
#: close, as the FEM's mitred corner current does.
BOXES = {
    "south": (1, 0, 99, 2),
    "east": (98, 1, 100, 99),
    "north": (1, 98, 99, 100),
    "west": (0, 1, 2, 99),
}
#: Adjacent boxes overlap in the corner squares, so `klt mom` solves each pair
#: of opposite sides on its own. Perpendicular currents do not couple in the
#: correction, so the two pair sums add to the loop sum.
PAIRS = (("south", "north"), ("east", "west"))
EPI = {"z0_um": 0.0, "z1_um": 3.0, "permittivity": 3.9}
WAFER_UM = 750.0


def _um(value: float) -> int:
    return int(round(value / 0.001))


def current_path() -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """The directed centrelines `klt mom` carries current on, in loop order.

    Raises unless each one ends where the next starts.
    """
    path = []
    for name, sign in SIGNS.items():
        x0, y0, x1, y1 = BOXES[name]
        xm, ym = (x0 + x1) / 2, (y0 + y1) / 2
        ends = [(x0, ym), (x1, ym)] if x1 - x0 > y1 - y0 else [(xm, y0), (xm, y1)]
        start, end = ends if sign > 0 else ends[::-1]
        path.append((start, end))
    for (_, end), (start, _) in zip(path, path[1:] + path[:1], strict=True):
        if end != start:
            raise ValueError(f"MoM current path is open between {end} and {start}")
    return path


def write_bars(path: Path, names: tuple[str, ...]) -> None:
    """A GDS of the named bars: one layer each, so each is its own conductor."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("LOOP")
    for layer, entry in enumerate(LOOP, start=1):
        if entry["conductor"] not in names:
            continue
        x0, y0, x1, y1 = BOXES[entry["conductor"]]
        cell.shapes(layout.layer(layer, 0)).insert(
            kdb.Box.new(_um(x0), _um(y0), _um(x1), _um(y1))
        )
    layout.write(str(path))


def mom_spec(
    path: Path,
    sigma: float,
    ground_plane: bool,
    segment_um: float,
    names: tuple[str, ...],
) -> str:
    wafer: dict[str, Any] = {"z0_um": -WAFER_UM, "z1_um": 0.0, "permittivity": 11.9}
    if sigma:
        wafer["conductivity_S_per_m"] = sigma
    if ground_plane:
        wafer["ground_plane"] = True
    bars = [entry for entry in LOOP if entry["conductor"] in names]
    path.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "panel_size_um": 4.0,
                "segment_size_um": segment_um,
                "frequencies_hz": FREQUENCIES_HZ,
                "stackup": [EPI, wafer, *bars],
            }
        )
    )
    return str(path)


def loop_sum(matrix: list[list[complex]], names: tuple[str, ...]) -> complex:
    """Signed sum over the named bars: their part of the loop impedance."""
    return sum(
        SIGNS[p] * SIGNS[q] * matrix[i][j]
        for i, p in enumerate(names)
        for j, q in enumerate(names)
    )


def run_mom(
    work: Path, sigma: float, ground_plane: bool, segment_um: float
) -> list[dict[str, Any]]:
    current_path()
    totals: dict[float, complex] = {}
    for names in PAIRS:
        # Bars enter the matrix in stackup order.
        ordered = tuple(e["conductor"] for e in LOOP if e["conductor"] in names)
        stem = "_".join(ordered)
        gds = work / f"{stem}.gds"
        if not gds.exists():
            write_bars(gds, ordered)
        spec = work / f"mom_{stem}_{sigma:g}_{ground_plane}_{segment_um:g}.json"
        report = mom.run_mom(
            str(gds), mom_spec(spec, sigma, ground_plane, segment_um, ordered)
        )
        for point in report["full_wave_sweep"]:
            correction = [
                [complex(re, im) for re, im in zip(row_re, row_im, strict=True)]
                for row_re, row_im in zip(
                    point["substrate_impedance_real_ohm"],
                    point["substrate_impedance_imag_ohm"],
                    strict=True,
                )
            ]
            frequency = point["frequency_hz"]
            totals[frequency] = totals.get(frequency, 0j) + loop_sum(
                correction, ordered
            )
    return [
        {"frequency_hz": frequency, "z_loop_ohm": [z.real, z.imag]}
        for frequency, z in totals.items()
    ]


def mom_results(work: Path) -> dict[str, Any]:
    runs = {}
    for segment_um in MOM_SEGMENT_UM:
        for sigma, ground_plane in (
            (SIGMA_S_PER_M, True),
            (0.0, True),
            (SIGMA_S_PER_M, False),
        ):
            key = f"sigma_{sigma:g}_gp_{int(ground_plane)}_seg_{segment_um:g}"
            print(f"[klt mom] {key}")
            runs[key] = {
                "sigma_s_per_m": sigma,
                "ground_plane": ground_plane,
                "segment_size_um": segment_um,
                "points": run_mom(work, sigma, ground_plane, segment_um),
            }
    return {"runs": runs, "frequencies_hz": FREQUENCIES_HZ}


def mom_delta(mom_data: dict[str, Any], segment_um: float) -> dict[float, list[float]]:
    """Conductivity-on minus conductivity-off loop sums, with the ground plane."""
    on = mom_data["runs"][f"sigma_{SIGMA_S_PER_M:g}_gp_1_seg_{segment_um:g}"]["points"]
    off = mom_data["runs"][f"sigma_0_gp_1_seg_{segment_um:g}"]["points"]
    return {
        a["frequency_hz"]: [
            a["z_loop_ohm"][0] - b["z_loop_ohm"][0],
            a["z_loop_ohm"][1] - b["z_loop_ohm"][1],
        ]
        for a, b in zip(on, off, strict=True)
    }
