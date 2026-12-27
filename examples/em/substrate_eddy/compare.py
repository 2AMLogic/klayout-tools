"""Independent FEM cross-check of `klt mom`'s substrate eddy-current
correction (issue #10060): the square loop over a 1e4 S/m wafer, solved by
`klt mom` and by geode-fem's edge-element driven solve, compared on the
conductivity-on minus conductivity-off change of the loop impedance.

Run from the repository root:

    uv run python examples/em/substrate_eddy/compare.py            # klt mom + table
    uv run python examples/em/substrate_eddy/compare.py --fem \\
        --geode-fem-dir ~/GitHub/geode-fem                        # + the FEM runs

`klt mom` needs its native extension (`uv sync --extra dev --group mom`).
The FEM runs need a geode-fem checkout (>= the revision recorded in
`results.json`): `geode_driver/` is copied into its `examples/` directory,
built there and run once per entry of `FEM_RUNS`. Each run solves the same
mesh with the conductivity on and off at 1 GHz and 10 GHz; `--fem` takes
about an hour on 8 cores, so the recorded numbers live in `results.json`
and the default invocation only recomputes the `klt mom` side and re-prints
the comparison. `docs/design/mom-validation.md` section "The independent
solver comparison" carries the result.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(_REPO_ROOT / "examples" / "em"))

import klayout.db as kdb  # noqa: E402
from _geode_fem import geode_fem_commit, geode_fem_version  # noqa: E402

from klayout_tools import mom  # noqa: E402

_DIR = Path(__file__).resolve().parent
_DRIVER_SRC = _DIR / "geode_driver"
_RESULTS = _DIR / "results.json"

FREQUENCIES_HZ = [1e9, 1e10]
SIGMA_S_PER_M = 1.0e4
#: Axial cell size of the `klt mom` eddy term, um: 5 is the default, 1 the
#: refinement the recorded numbers come from (the two agree to 4e-4).
MOM_SEGMENT_UM = [5.0, 1.0]

#: Four 2 x 2 um bars, 5 um above the wafer surface, forming a 100 um square.
LOOP = [
    {"layer": f"{layer}/0", "conductor": name, "z0_um": 5.0, "z1_um": 7.0}
    for layer, name in enumerate(("south", "east", "north", "west"), start=1)
]
SIGNS = [1.0, 1.0, -1.0, -1.0]
BOXES = {
    "south": (0, 0, 100, 2),
    "east": (98, 2, 100, 98),
    "north": (0, 98, 100, 100),
    "west": (0, 2, 2, 98),
}
EPI = {"z0_um": 0.0, "z1_um": 3.0, "permittivity": 3.9}
WAFER_UM = 750.0

#: The FEM runs: name -> driver arguments (see `geode_driver/src/main.rs`).
#: `small` is a quick coarse box (the lateral walls one skin depth at 1 GHz
#: out); `box_350` and `box_500` the recorded boxes, with the finer grading
#: on the smaller one. The spread between the recorded runs is the
#: mesh-and-box error estimate behind the tolerance.
FEM_RUNS: dict[str, str] = {
    "small": "--box-half-um 100 --box-top-um 100 --wafer-um 200"
    " --growth 1.8 --max-step-um 40 --depth-max-step-um 60",
    "box_350": "--box-half-um 350 --box-top-um 300 --wafer-um 750"
    " --growth 1.9 --max-step-um 70 --depth-max-step-um 80",
    "box_500": "--box-half-um 500 --box-top-um 400 --wafer-um 750"
    " --growth 2.0 --max-step-um 80 --depth-max-step-um 90",
}


def _um(value: float) -> int:
    return int(round(value / 0.001))


def write_loop(path: Path) -> None:
    """The loop's GDS: one bar per layer, so each is its own conductor."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("LOOP")
    for layer, entry in enumerate(LOOP, start=1):
        x0, y0, x1, y1 = BOXES[entry["conductor"]]
        cell.shapes(layout.layer(layer, 0)).insert(
            kdb.Box.new(_um(x0), _um(y0), _um(x1), _um(y1))
        )
    layout.write(str(path))


def mom_spec(path: Path, sigma: float, ground_plane: bool, segment_um: float) -> str:
    wafer: dict[str, Any] = {"z0_um": -WAFER_UM, "z1_um": 0.0, "permittivity": 11.9}
    if sigma:
        wafer["conductivity_S_per_m"] = sigma
    if ground_plane:
        wafer["ground_plane"] = True
    path.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "panel_size_um": 4.0,
                "segment_size_um": segment_um,
                "frequencies_hz": FREQUENCIES_HZ,
                "stackup": [EPI, wafer, *LOOP],
            }
        )
    )
    return str(path)


def loop_sum(matrix: list[list[complex]]) -> complex:
    """Signed sum over the four bars: the loop impedance for a unit current."""
    return sum(
        s_p * s_q * matrix[p][q]
        for p, s_p in enumerate(SIGNS)
        for q, s_q in enumerate(SIGNS)
    )


def run_mom(
    work: Path, sigma: float, ground_plane: bool, segment_um: float
) -> list[dict[str, Any]]:
    gds = work / "loop.gds"
    if not gds.exists():
        write_loop(gds)
    spec = work / f"mom_{sigma:g}_{ground_plane}_{segment_um:g}.json"
    report = mom.run_mom(str(gds), mom_spec(spec, sigma, ground_plane, segment_um))
    points = []
    for point in report["full_wave_sweep"]:
        correction = [
            [complex(re, im) for re, im in zip(row_re, row_im, strict=True)]
            for row_re, row_im in zip(
                point["substrate_impedance_real_ohm"],
                point["substrate_impedance_imag_ohm"],
                strict=True,
            )
        ]
        z = loop_sum(correction)
        points.append(
            {
                "frequency_hz": point["frequency_hz"],
                "z_loop_ohm": [z.real, z.imag],
            }
        )
    return points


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


def stage_driver(geode_fem_dir: Path) -> Path:
    dest = geode_fem_dir / "examples" / "substrate_eddy"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(_DRIVER_SRC, dest)
    return dest


def run_fem(
    geode_fem_dir: Path, name: str, args: list[str], result_path: Path
) -> dict[str, Any]:
    stage_driver(geode_fem_dir)
    build = ["cargo", "build", "--release", "-p", "substrate_eddy"]
    print(f"[geode-fem] {geode_fem_dir}: {' '.join(build)}")
    subprocess.run(build, cwd=geode_fem_dir, check=True)
    command = [
        "target/release/substrate_eddy",
        *args,
        "--iterative",
        "--out",
        str(result_path),
    ]
    print(f"[geode-fem] {geode_fem_dir}: {' '.join(command)}")
    subprocess.run(command, cwd=geode_fem_dir, check=True)
    return json.loads(result_path.read_text())


def fem_delta(run: dict[str, Any]) -> dict[float, list[float]]:
    """Conductivity-on minus conductivity-off loop impedances of one FEM run."""
    on = next(s for s in run["solves"] if s["sigma_s_per_m"] > 0)["points"]
    off = next(s for s in run["solves"] if s["sigma_s_per_m"] == 0)["points"]
    return {
        a["frequency_hz"]: [
            a["z_loop_ohm"][0] - b["z_loop_ohm"][0],
            a["z_loop_ohm"][1] - b["z_loop_ohm"][1],
        ]
        for a, b in zip(on, off, strict=True)
    }


def cross_check(results: dict[str, Any]) -> dict[str, Any]:
    """The recorded comparison: `klt mom` against the FEM run with the most
    interior dofs, and the tolerance -- the largest relative change of any
    real or imaginary part, at either frequency, between that run and the
    previous one in the refinement order. That change is the estimated
    remaining mesh-and-box error of the reference run (the sequence moves
    monotonically toward `klt mom`), and the kernel must agree with it by
    no more than that; a larger disagreement is a finding, not a wider band."""
    ranked = sorted(
        results["fem"], key=lambda name: results["fem"][name]["mesh"]["n_interior"]
    )
    previous, reference = ranked[-2], ranked[-1]
    mom_ref = mom_delta(results["mom"], results["mom"]["segment_size_um"])
    fem_ref = fem_delta(results["fem"][reference])
    fem_prev = fem_delta(results["fem"][previous])
    points = []
    step = 0.0
    for f, (fre, fim) in fem_ref.items():
        mre, mim = mom_ref[f]
        pre, pim = fem_prev[f]
        points.append(
            {
                "frequency_hz": f,
                "fem_delta_ohm": [fre, fim],
                "previous_run_delta_ohm": [pre, pim],
                "klt_mom_delta_ohm": [mre, mim],
                "error_relative": [(fre - mre) / mre, (fim - mim) / mim],
                "refinement_step_relative": [(pre - fre) / fre, (pim - fim) / fim],
            }
        )
        step = max(step, abs((pre - fre) / fre), abs((pim - fim) / fim))
    return {
        "fem_run": reference,
        "previous_run": previous,
        "runs": ranked,
        "refinement_step_relative": step,
        "tolerance_relative": step,
        "points": points,
    }


def table(results: dict[str, Any]) -> str:
    mom_ref = mom_delta(results["mom"], results["mom"]["segment_size_um"])
    header = (
        "| run | interior dofs | f | FEM dR (ohm) | klt mom dR | dR err | "
        "FEM d(wL) (ohm) | klt mom d(wL) | d(wL) err |"
    )
    lines = [header, "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, run in results["fem"].items():
        for f, (re, im) in fem_delta(run).items():
            mre, mim = mom_ref[f]
            dofs = run["mesh"]["n_interior"]
            r_err = (re - mre) / mre
            l_err = (im - mim) / mim
            lines.append(
                f"| {name} | {dofs} | {f / 1e9:.0f} GHz | {re:.5f} | {mre:.5f} "
                f"| {r_err:+.1%} | {im:.5f} | {mim:.5f} | {l_err:+.1%} |"
            )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--geode-fem-dir",
        type=Path,
        help="a geode-fem checkout to run the FEM oracle in",
    )
    parser.add_argument(
        "--fem",
        action="store_true",
        help="run the FEM runs (slow) instead of reusing the recorded ones",
    )
    parser.add_argument(
        "--only", action="append", help="with --fem: run just these FEM_RUNS entries"
    )
    parser.add_argument("--out", type=Path, default=_RESULTS)
    parser.add_argument(
        "--work",
        type=Path,
        default=Path("build/substrate_eddy"),
        help="scratch directory",
    )
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = (
        json.loads(args.out.read_text()) if args.out.exists() else {}
    )
    results["mom"] = mom_results(work)
    results["mom"]["segment_size_um"] = MOM_SEGMENT_UM[-1]
    results.setdefault("fem", {})
    if args.fem:
        if args.geode_fem_dir is None:
            parser.error("--fem needs --geode-fem-dir")
        geode_fem_dir = args.geode_fem_dir.resolve()
        if not (geode_fem_dir / "Cargo.toml").is_file():
            parser.error(f"{geode_fem_dir} does not look like a geode-fem checkout")
        results["geode_fem"] = {
            "commit": geode_fem_commit(geode_fem_dir),
            "version": geode_fem_version(geode_fem_dir),
            "driver": "examples/em/substrate_eddy/geode_driver",
        }
        for name, fem_args in FEM_RUNS.items():
            if args.only and name not in args.only:
                continue
            results["fem"][name] = {
                "args": fem_args,
                **run_fem(geode_fem_dir, name, fem_args, work / f"fem_{name}.json"),
            }
    if not results["fem"]:
        parser.error("no recorded FEM runs: run with --fem --geode-fem-dir first")
    results["cross_check"] = cross_check(results)
    args.out.write_text(json.dumps(results, indent=1) + "\n")
    print(table(results))
    check = results["cross_check"]
    step = check["refinement_step_relative"]
    print(
        f"\ncross-check against {check['fem_run']}: last refinement step "
        f"{step:.1%}, tolerance {check['tolerance_relative']:.1%}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
