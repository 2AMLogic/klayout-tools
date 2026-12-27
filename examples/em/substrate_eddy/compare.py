"""Independent FEM cross-check of `klt mom`'s substrate eddy-current
correction (issue #10060): the square loop over a 1e4 S/m wafer, solved by
`klt mom` and by geode-fem's edge-element driven solve, compared on the
conductivity-on minus conductivity-off change of the loop impedance.

Run from the repository root:

    uv run python examples/em/substrate_eddy/compare.py            # klt mom + table
    uv run python examples/em/substrate_eddy/compare.py --fem \\
        --geode-fem-dir ~/GitHub/geode-fem                        # + the FEM runs

`klt mom` needs its native extension (`uv sync --extra dev --group mom`).
The FEM driver builds in a temporary clone at the supplied checkout's
committed revision. Each FEM run solves its mesh with conductivity on and
off at 1 GHz and 10 GHz. The default invocation recomputes the `klt mom`
side and prints the comparison with the FEM runs in `results.json`.
`docs/design/mom-validation.md` records the result.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(_REPO_ROOT / "examples" / "em"))

import klayout.db as kdb  # noqa: E402
from _geode_fem import geode_fem_commit, geode_fem_version  # noqa: E402

from klayout_tools import mom  # noqa: E402
from klayout_tools._file_lock import lock_writer  # noqa: E402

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

# The coarse boxes have identical cells in their shared volume. The fine
# run keeps the larger box fixed and reduces the first lateral and depth
# steps. The wafer thickness is the same in all runs and in MoM.
_FEM_COMMON = "--growth 2 --max-step-um 64 --depth-growth 1.9 --depth-max-step-um 80"
BOX_NEAR = "box_368_coarse"
BOX_LARGE = "box_496_coarse"
MESH_FINE = "box_496_fine"
FEM_RUNS: dict[str, str] = {
    "box_304_coarse": f"--box-half-um 304 --box-top-um 261 {_FEM_COMMON} --iterative",
    BOX_NEAR: f"--box-half-um 368 --box-top-um 325 {_FEM_COMMON} --iterative",
    BOX_LARGE: f"--box-half-um 496 --box-top-um 389 {_FEM_COMMON} --iterative",
    MESH_FINE: f"--box-half-um 496 --box-top-um 389 {_FEM_COMMON}"
    " --step-um 1.5 --depth-step-um 1.5 --iterative",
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


def run_fem(geode_fem_dir: Path, args: str, result_path: Path) -> dict[str, Any]:
    command = [
        "cargo",
        "run",
        "--release",
        "-p",
        "substrate_eddy",
        "--",
        *args.split(),
        "--out",
        str(result_path),
    ]
    print(f"[geode-fem] {geode_fem_dir}: {' '.join(command)}")
    subprocess.run(command, cwd=geode_fem_dir, check=True)
    return json.loads(result_path.read_text())


def replay_fem(
    source: Path, work: Path, selected: list[str], commit: str
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="geode-fem-", dir=work) as scratch:
        checkout = Path(scratch) / "checkout"
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--local",
                "--no-checkout",
                "--",
                str(source),
                str(checkout),
            ],
            check=True,
        )
        subprocess.run(
            ["git", "checkout", "--quiet", "--detach", commit], cwd=checkout, check=True
        )
        shutil.copytree(_DRIVER_SRC, checkout / "examples" / "substrate_eddy")
        provenance = {"commit": commit, "version": geode_fem_version(checkout)}
        return {
            name: {
                "args": FEM_RUNS[name],
                "geode_fem": provenance,
                **run_fem(checkout, FEM_RUNS[name], Path(scratch) / f"{name}.json"),
            }
            for name in selected
        }


def fem_delta(run: dict[str, Any]) -> dict[float, list[float]]:
    """Conductivity-on minus conductivity-off loop impedances of one FEM run."""
    on = next(s for s in run["solves"] if s["sigma_s_per_m"] == SIGMA_S_PER_M)["points"]
    off = next(s for s in run["solves"] if s["sigma_s_per_m"] == 0)["points"]
    off_by_frequency = {point["frequency_hz"]: point["z_loop_ohm"] for point in off}
    return {
        a["frequency_hz"]: [
            value - baseline
            for value, baseline in zip(
                a["z_loop_ohm"], off_by_frequency[a["frequency_hz"]], strict=True
            )
        ]
        for a in on
    }


def cross_check(results: dict[str, Any]) -> dict[str, Any]:
    """Estimate each observable's error from a box sweep and a mesh sweep."""
    mom_ref = mom_delta(results["mom"], results["mom"]["segment_size_um"])
    fem_near = fem_delta(results["fem"][BOX_NEAR])
    fem_large = fem_delta(results["fem"][BOX_LARGE])
    fem_fine = fem_delta(results["fem"][MESH_FINE])
    points = []
    for frequency in FREQUENCIES_HZ:
        near = fem_near[frequency]
        large = fem_large[frequency]
        fine = fem_fine[frequency]
        mom_values = mom_ref[frequency]
        box_change = [b - a for a, b in zip(near, large, strict=True)]
        mesh_change = [b - a for a, b in zip(large, fine, strict=True)]
        tolerance = [
            abs(b) + abs(m) for b, m in zip(box_change, mesh_change, strict=True)
        ]
        difference = [fem - mom for fem, mom in zip(fine, mom_values, strict=True)]
        points.append(
            {
                "frequency_hz": frequency,
                "fem_delta_ohm": fine,
                "klt_mom_delta_ohm": mom_values,
                "difference_ohm": difference,
                "box_change_ohm": box_change,
                "mesh_change_ohm": mesh_change,
                "tolerance_ohm": tolerance,
                "exceeds_tolerance": [
                    abs(error) > limit
                    for error, limit in zip(difference, tolerance, strict=True)
                ],
            }
        )
    return {
        "box_runs": [BOX_NEAR, BOX_LARGE],
        "mesh_runs": [BOX_LARGE, MESH_FINE],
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


def parse_args(parser: argparse.ArgumentParser) -> argparse.Namespace:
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
        "--only",
        action="append",
        choices=FEM_RUNS,
        help="with --fem: rerun this preset",
    )
    parser.add_argument(
        "--out", type=Path, help="output JSON (defaults to results.json with --fem)"
    )
    parser.add_argument(
        "--work",
        type=Path,
        default=Path("build/substrate_eddy"),
        help="scratch directory",
    )
    args = parser.parse_args()
    if args.only and not args.fem:
        parser.error("--only needs --fem")
    if args.fem and args.geode_fem_dir is None:
        parser.error("--fem needs --geode-fem-dir")
    if args.fem and not (args.geode_fem_dir / "Cargo.toml").is_file():
        parser.error(f"{args.geode_fem_dir} does not look like a geode-fem checkout")
    return args


def collect_results(args: argparse.Namespace, out: Path) -> dict[str, Any]:
    recorded = out if args.fem or out.exists() else _RESULTS
    results = json.loads(recorded.read_text()) if recorded.exists() else {}
    fem = results.get("fem", {})
    work = args.work.resolve()
    if args.fem:
        geode_fem_dir = args.geode_fem_dir.resolve()
        commit = geode_fem_commit(geode_fem_dir)
        selected = [name for name in FEM_RUNS if not args.only or name in args.only]
        fem = (
            {name: run for name, run in fem.items() if name not in selected}
            if args.only
            else {}
        )
        for name, run in fem.items():
            if (
                name not in FEM_RUNS
                or run.get("args") != FEM_RUNS[name]
                or run.get("geode_fem", {}).get("commit") != commit
            ):
                raise ValueError(
                    f"retained FEM run {name!r} is incompatible with this replay. "
                    "Run without --only."
                )
        work.mkdir(parents=True, exist_ok=True)
        fem.update(replay_fem(geode_fem_dir, work, selected, commit))
    if not fem or fem.keys() - FEM_RUNS.keys():
        raise ValueError(
            "no compatible FEM results. Run with --fem --geode-fem-dir first."
        )

    # Use a private work directory for MoM's GDS and specs on each invocation.
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mom-", dir=work) as scratch:
        mom_data = mom_results(Path(scratch))
    mom_data["segment_size_um"] = MOM_SEGMENT_UM[-1]
    results = {
        "mom": mom_data,
        "fem": {name: fem[name] for name in FEM_RUNS if name in fem},
    }
    if all(name in fem for name in (BOX_NEAR, BOX_LARGE, MESH_FINE)):
        results["cross_check"] = cross_check(results)

    return results


def write_results(out: Path, results: dict[str, Any]) -> None:
    pending = tempfile.NamedTemporaryFile(mode="w", dir=out.parent, delete=False)
    pending_path = Path(pending.name)
    try:
        with pending:
            json.dump(results, pending, indent=1)
            pending.write("\n")
        pending_path.replace(out)
    finally:
        pending_path.unlink(missing_ok=True)


def update_results(args: argparse.Namespace, out: Path) -> dict[str, Any]:
    # Replacing the JSON changes its inode. All writers lock a stable sibling
    # before reading the snapshot and keep it locked through publication.
    with out.with_name(f".{out.name}.lock").open("a+b") as lock:
        lock_writer(lock.fileno())
        results = collect_results(args, out)
        write_results(out, results)
        return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    args = parse_args(parser)
    out = (args.out or _RESULTS).resolve()
    try:
        if args.fem or args.out is not None:
            results = update_results(args, out)
        else:
            results = collect_results(args, out)
    except ValueError as exc:
        parser.error(str(exc))
    print(table(results))
    if "cross_check" in results:
        print("\n| f | component | FEM − MoM (ohm) | estimated error (ohm) | exceeds |")
        print("|---|---|---:|---:|---|")
        for point in results["cross_check"]["points"]:
            for index, label in enumerate(("dR", "d(wL)")):
                difference = point["difference_ohm"][index]
                limit = point["tolerance_ohm"][index]
                exceeds = "yes" if point["exceeds_tolerance"][index] else "no"
                print(
                    f"| {point['frequency_hz'] / 1e9:g} GHz | {label} | "
                    f"{difference:+.6g} | {limit:.6g} | {exceeds} |"
                )
    return 0


if __name__ == "__main__":
    sys.exit(main())
