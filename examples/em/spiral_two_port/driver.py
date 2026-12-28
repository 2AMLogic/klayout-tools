"""The two-port winding result of `klt mom` on the benchmark square spiral
over a conductive wafer (issue #10061).

This is the `klt mom` side of the fixture that
`docs/design/mom-validation.md`'s "Two-port winding result" section records:
the two-turn square spiral of `tests/helpers/mom_winding_fixtures.py` (the
PyPEEC cross-check's benchmark), drawn as boxes in an oxide over the
`examples/em/substrate_eddy` wafer, with two terminal ports. The driver
runs the whole `klt mom` pipeline (`run_mom`) at each preset's mesh and
writes the per-frequency two-port quantities, the sweep summary and the
run parameters to `results.json`.

The comparison with an independent solver (geode-fem) that #10061's
acceptance asks for is the follow-up PR; `compare.py` of
`examples/em/substrate_eddy` is its pattern. Until it lands, the recorded
values are the model's own output, cross-checked against the closed-form
limits of `native/mom/src/two_port/tests.rs`.

```bash
uv sync --extra dev --group mom      # klt_mom_native
uv run python examples/em/spiral_two_port/driver.py --out results.json
```

`--only <preset>` runs one preset; `--list` prints them.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import klayout.db as kdb

from klayout_tools import mom

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "tests"))
from helpers.mom_winding_fixtures import (  # noqa: E402
    CONDUCTIVITY_S_PER_M,
    THICKNESS_UM,
    WIDTH_UM,
    _tiled_spiral_boxes,
)

#: The spiral's boxes at z = 3..5 um, inside a 5 um oxide (er = 3.9) over
#: the wafer: 750 um of 1e4 S/m silicon (er = 11.9) with a ground plane at
#: its back -- the `examples/em/substrate_eddy` stack.
OXIDE_TOP_UM = 5.0
SPIRAL_BOTTOM_UM = OXIDE_TOP_UM - THICKNESS_UM
STACKUP = [
    {
        "layer": "1/0",
        "conductor": "winding",
        "z0_um": SPIRAL_BOTTOM_UM,
        "z1_um": OXIDE_TOP_UM,
        "conductivity_S_per_m": CONDUCTIVITY_S_PER_M,
    },
    {
        "z0_um": -750.0,
        "z1_um": 0.0,
        "permittivity": 11.9,
        "conductivity_S_per_m": 1.0e4,
        "ground_plane": True,
    },
    {"z0_um": 0.0, "z1_um": OXIDE_TOP_UM, "permittivity": 3.9},
]

#: Mesh presets. The lossy stack's kernels are integrated per cell or panel
#: pair and per frequency, so both are coarse on purpose: `coarse` is the
#: mesh the tests use, `fine` halves the cells for the sensitivity record.
PRESETS = {
    "coarse": {"segment_size_um": 60.0, "panel_size_um": 20.0, "count": 12},
    "fine": {"segment_size_um": 30.0, "panel_size_um": 20.0, "count": 6},
}
SWEEP_HZ = (1.0e9, 1.0e11)


def log_sweep(count: int, lo_hz: float = SWEEP_HZ[0], hi_hz: float = SWEEP_HZ[1]):
    return [lo_hz * (hi_hz / lo_hz) ** (i / (count - 1)) for i in range(count)]


def _dbu(value_um: float) -> int:
    return int(round(value_um / 0.001))


def write_spiral(path: Path) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("SPIRAL")
    shapes = top.shapes(layout.layer(1, 0))
    for x0, y0, x1, y1 in _tiled_spiral_boxes():
        shapes.insert(kdb.Box.new(_dbu(x0), _dbu(y0), _dbu(x1), _dbu(y1)))
    layout.write(str(path))


def _complex(re: float, im: float) -> list[float]:
    return [re, im]


def run(preset: str, workdir: Path) -> dict[str, Any]:
    """One `klt mom` solve of the fixture at `preset`'s mesh."""
    params = PRESETS[preset]
    frequencies_hz = log_sweep(params["count"])
    gds, spec_path = (
        workdir / f"spiral_{preset}.gds",
        workdir / f"spiral_{preset}.mom.json",
    )
    write_spiral(gds)
    spec_path.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "segment_size_um": params["segment_size_um"],
                "panel_size_um": params["panel_size_um"],
                "frequencies_hz": frequencies_hz,
                "ports": [{}, {}],
                "stackup": STACKUP,
            }
        )
    )
    report = mom.run_mom(str(gds), str(spec_path))
    points = []
    for point in report["full_wave_sweep"]:
        w = point["winding_two_port"]
        points.append(
            {
                "frequency_hz": point["frequency_hz"],
                "series_impedance_ohm": _complex(
                    w["series_impedance_real_ohm"], w["series_impedance_imag_ohm"]
                ),
                "shunt_admittance_s": _complex(
                    w["shunt_admittance_real_s"], w["shunt_admittance_imag_s"]
                ),
                "driving_point_impedance_ohm": _complex(
                    w["driving_point_impedance_real_ohm"],
                    w["driving_point_impedance_imag_ohm"],
                ),
                "port_q": w["port_q"],
                "s11": _complex(
                    point["s_parameters"]["s11_real"], point["s_parameters"]["s11_imag"]
                ),
                "s21": _complex(
                    point["s_parameters"]["s21_real"], point["s_parameters"]["s21_imag"]
                ),
            }
        )
    return {
        "params": {
            **params,
            "width_um": WIDTH_UM,
            "thickness_um": THICKNESS_UM,
            "conductivity_s_per_m": CONDUCTIVITY_S_PER_M,
            "spiral_z_um": [SPIRAL_BOTTOM_UM, OXIDE_TOP_UM],
            "oxide_um": OXIDE_TOP_UM,
            "oxide_eps": 3.9,
            "wafer_eps": 11.9,
            "wafer_sigma_s_per_m": 1.0e4,
            "wafer_um": 750.0,
            "ground_plane": True,
            "background_eps": 3.9,
            "z0_ohm": 50.0,
            "segment_count": report["full_wave_segment_count"],
            "panel_count": report["panel_count"],
        },
        "points": points,
        "summary": report["winding_two_port_summary"],
    }


def print_table(name: str, result: dict[str, Any]) -> None:
    summary = result["summary"]
    p = result["params"]
    print(
        f"{name}: {p['segment_count']} cells, {p['panel_count']} panels, "
        f"{len(result['points'])} points"
    )
    for point in result["points"]:
        z = point["driving_point_impedance_ohm"]
        print(
            f"  {point['frequency_hz']:10.4e} Hz  Z = {z[0]:9.4f} + j{z[1]:10.4f} ohm"
            f"  Q = {point['port_q']:8.4f}"
        )
    peak = summary["port_q_peak"]
    srf = summary["self_resonant_frequency_hz"]
    print(
        "  Q peak: "
        + (
            f"{peak:.4f} at {summary['port_q_peak_frequency_hz']:.4e} Hz "
            f"(bracket {summary['port_q_peak_bracket_hz']})"
            if peak is not None
            else "not bracketed"
        )
    )
    print(
        "  SRF:    "
        + (
            f"{srf:.4e} Hz (bracket {summary['self_resonant_bracket_hz']})"
            if srf is not None
            else "not bracketed"
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="write the runs to this JSON file")
    parser.add_argument("--only", choices=sorted(PRESETS), action="append")
    args = parser.parse_args(argv)
    names = args.only or list(PRESETS)
    results = {}
    with tempfile.TemporaryDirectory() as tmp:
        for name in names:
            results[name] = run(name, Path(tmp))
            print_table(name, results[name])
    if args.out:
        args.out.write_text(json.dumps(results, indent=1) + "\n")
        print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
