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
The error estimate refines the PEC box, the mesh and the `klt mom` segment
size, one step each (`cross_check`). `docs/design/mom-validation.md` records
the result.
"""

from __future__ import annotations

import argparse
import hashlib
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
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _geode_fem import geode_fem_commit, geode_fem_version  # noqa: E402
from _mom_loop import (  # noqa: E402
    EPI,
    FREQUENCIES_HZ,
    MOM_SEGMENT_UM,
    SIGMA_S_PER_M,
    WAFER_UM,
    mom_delta,
    mom_results,
)

from klayout_tools._file_lock import lock_writer  # noqa: E402

_DIR = Path(__file__).resolve().parent
_DRIVER_SRC = _DIR / "geode_driver"
_RESULTS = _DIR / "results.json"

#: Physical parameters every FEM run must share with the MoM fixture before a
#: box change, a mesh change or a difference from MoM means anything.
FEM_PHYSICS = {
    "half_um": 50.0,
    "bar_width_um": 2.0,
    "bar_thickness_um": 2.0,
    "bar_height_um": 5.0,
    "epi_um": EPI["z1_um"],
    "epi_eps": EPI["permittivity"],
    "background_eps": 3.9,
    "wafer_eps": 11.9,
    "wafer_um": WAFER_UM,
}

# Every coarse box lands its walls on grid planes of the larger ones, so the
# coarse runs share their cells inside the smaller box. The mesh runs keep
# the larger box fixed and start at 1.5 um and then 1 um in both directions.
# The wafer thickness is the same in all runs and in MoM.
_FEM_COMMON = "--growth 2 --max-step-um 64 --depth-growth 1.9 --depth-max-step-um 80"
BOX_NEAR = "box_368_coarse"
BOX_LARGE = "box_496_coarse"
BOX_LARGER = "box_624_coarse"
MESH_FINE = "box_496_fine"
MESH_FINER = "box_496_finer"
VACUUM_WAFER = "box_496_vacuum_wafer"
FEM_RUNS: dict[str, str] = {
    "box_304_coarse": f"--box-half-um 304 --box-top-um 261 {_FEM_COMMON} --iterative",
    BOX_NEAR: f"--box-half-um 368 --box-top-um 325 {_FEM_COMMON} --iterative",
    BOX_LARGE: f"--box-half-um 496 --box-top-um 389 {_FEM_COMMON} --iterative",
    MESH_FINE: f"--box-half-um 496 --box-top-um 389 {_FEM_COMMON}"
    " --step-um 1.5 --depth-step-um 1.5 --iterative",
    BOX_LARGER: f"--box-half-um 624 --box-top-um 517 {_FEM_COMMON} --iterative",
    MESH_FINER: f"--box-half-um 496 --box-top-um 389 {_FEM_COMMON}"
    " --step-um 1 --depth-step-um 1 --iterative",
    VACUUM_WAFER: f"--box-half-um 496 --box-top-um 389 {_FEM_COMMON} --wafer-eps 1"
    " --iterative",
}
#: The sensitivity run's departure from the fixture: it repeats
#: `box_496_coarse` with the wafer's permittivity at 1, to measure what the
#: permittivity is worth in the full-wave FEM and is not in the
#: magneto-quasistatic correction (the polarization current, `omega eps /
#: sigma` = 6.6e-4 at 10 GHz, and the loop's TM field).
FEM_PHYSICS_CHANGES = {VACUUM_WAFER: {"wafer_eps": 1.0}}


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


def driver_sha256(root: Path = _DRIVER_SRC) -> str:
    """Digest of the local FEM driver's manifest and Rust sources."""
    digest = hashlib.sha256()
    for path in [root / "Cargo.toml", *sorted(root.rglob("*.rs"))]:
        name = path.relative_to(root).as_posix().encode()
        data = path.read_bytes()
        digest.update(b"%d:%s%d:" % (len(name), name, len(data)) + data)
    return digest.hexdigest()


def preset_mesh(name: str) -> dict[str, Any]:
    """The mesh, box and spacing parameters the driver records for a preset."""
    *pairs, _ = FEM_RUNS[name].split()  # every preset ends with --iterative
    # Driver defaults stand for the flags that a preset leaves out.
    mesh = {"step_um": 2.0, "depth_step_um": 2.0, "bar_cells": 1, "iterative": True}
    for flag, value in zip(pairs[::2], pairs[1::2], strict=True):
        mesh[flag.removeprefix("--").replace("-", "_")] = float(value)
    return mesh


def check_comparable(fem: dict[str, Any]) -> None:
    """Refuse FEM runs of another problem, preset, solver revision or driver."""
    for name, run in fem.items():
        params = run.get("params", {})
        physics = {**FEM_PHYSICS, **FEM_PHYSICS_CHANGES.get(name, {})}
        differing = [k for k, v in physics.items() if params.get(k) != v]
        if differing:
            raise ValueError(
                f"FEM run {name!r} differs from the MoM fixture in "
                f"{', '.join(differing)}"
            )
        differing = [k for k, v in preset_mesh(name).items() if params.get(k) != v]
        if run.get("args") != FEM_RUNS[name]:
            differing.insert(0, "args")
        if differing:
            raise ValueError(
                f"FEM run {name!r} does not match its preset in {', '.join(differing)}"
            )
    sources = {
        (run.get("geode_fem", {}).get("commit"), run.get("driver_sha256"))
        for run in fem.values()
    }
    if len(sources) != 1 or None in next(iter(sources)):
        raise ValueError(
            "FEM runs have mixed or unrecorded solver and driver sources. "
            "Run with --fem and without --only."
        )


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
        staged = checkout / "examples" / "substrate_eddy"
        shutil.copytree(_DRIVER_SRC, staged)
        driver = driver_sha256(staged)
        provenance = {"commit": commit, "version": geode_fem_version(checkout)}
        return {
            name: {
                "args": FEM_RUNS[name],
                "geode_fem": provenance,
                "driver_sha256": driver,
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
    """Estimate each observable's error from a box sweep, a mesh sweep and a
    `klt mom` segment sweep.

    The FEM reference is the largest coarse box plus the mesh change of the
    box the mesh sweeps share, so the box and the mesh are refined
    independently and their corrections add. Every term of the estimate is
    the last step of its sweep, which bounds the remaining error of a sweep
    whose steps shrink by at least half. `fem_tolerance_ohm` leaves out the
    `klt mom` term.
    """
    mom_previous, mom_ref = (
        mom_delta(results["mom"], segment_um) for segment_um in MOM_SEGMENT_UM[-2:]
    )
    box, larger, fine, finer = (
        fem_delta(results["fem"][name])
        for name in (BOX_LARGE, BOX_LARGER, MESH_FINE, MESH_FINER)
    )
    points = []
    for frequency in FREQUENCIES_HZ:
        box_change = [
            b - a for a, b in zip(box[frequency], larger[frequency], strict=True)
        ]
        mesh_change = [
            b - a for a, b in zip(fine[frequency], finer[frequency], strict=True)
        ]
        mom_change = [
            b - a
            for a, b in zip(mom_previous[frequency], mom_ref[frequency], strict=True)
        ]
        reference = [
            widest + refined - coarse
            for widest, refined, coarse in zip(
                larger[frequency], finer[frequency], box[frequency], strict=True
            )
        ]
        fem_tolerance = [
            abs(b) + abs(m) for b, m in zip(box_change, mesh_change, strict=True)
        ]
        tolerance = [t + abs(s) for t, s in zip(fem_tolerance, mom_change, strict=True)]
        difference = [
            fem - mom for fem, mom in zip(reference, mom_ref[frequency], strict=True)
        ]
        points.append(
            {
                "frequency_hz": frequency,
                "fem_reference_ohm": reference,
                "klt_mom_delta_ohm": mom_ref[frequency],
                "difference_ohm": difference,
                "box_change_ohm": box_change,
                "mesh_change_ohm": mesh_change,
                "mom_change_ohm": mom_change,
                "fem_tolerance_ohm": fem_tolerance,
                "tolerance_ohm": tolerance,
                "exceeds_tolerance": [
                    abs(error) > limit
                    for error, limit in zip(difference, tolerance, strict=True)
                ],
            }
        )
    return {
        "reference": {"box_run": BOX_LARGER, "mesh_runs": [MESH_FINER, BOX_LARGE]},
        "box_runs": [BOX_LARGE, BOX_LARGER],
        "mesh_runs": [MESH_FINE, MESH_FINER],
        "mom_segments_um": MOM_SEGMENT_UM[-2:],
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
        "--adopt",
        type=Path,
        action="append",
        help="reuse the FEM runs recorded in a replay's output (repeatable): "
        "the outputs of `--fem --only ... --out ...` runs that solved concurrently",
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
    if args.adopt and args.fem and not args.only:
        parser.error("--adopt with --fem needs --only: a full replay solves every run")
    if args.fem and args.geode_fem_dir is None:
        parser.error("--fem needs --geode-fem-dir")
    if args.fem and not (args.geode_fem_dir / "Cargo.toml").is_file():
        parser.error(f"{args.geode_fem_dir} does not look like a geode-fem checkout")
    return args


def adopt_runs(paths: list[Path], fem: dict[str, Any]) -> None:
    """Add the FEM runs recorded in other replays' outputs to `fem`.

    A run already in hand under the same name must be the same run.
    """
    for path in paths:
        try:
            replay = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise ValueError(f"cannot read adopted replay {path}: {exc}") from exc
        runs = replay.get("fem") if isinstance(replay, dict) else None
        if not isinstance(runs, dict) or not runs:
            raise ValueError(f"adopted replay {path} needs a nonempty 'fem' map")
        for name, run in runs.items():
            if name not in FEM_RUNS:
                raise ValueError(
                    f"adopted FEM run {name!r} from {path} is not a preset"
                )
            if name in fem and fem[name] != run:
                raise ValueError(
                    f"adopted FEM run {name!r} from {path} differs from the one in hand"
                )
            fem.setdefault(name, run)


def collect_results(args: argparse.Namespace, out: Path) -> dict[str, Any]:
    recorded = out if args.fem or args.adopt or out.exists() else _RESULTS
    results = json.loads(recorded.read_text()) if recorded.exists() else {}
    fem = results.get("fem", {})
    adopt_runs(args.adopt or [], fem)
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
        driver = driver_sha256()
        for name, run in fem.items():
            if (
                name not in FEM_RUNS
                or run.get("args") != FEM_RUNS[name]
                or run.get("geode_fem", {}).get("commit") != commit
                or run.get("driver_sha256") != driver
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
    check_comparable(fem)

    # Use a private work directory for MoM's GDS and specs on each invocation.
    work.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mom-", dir=work) as scratch:
        mom_data = mom_results(Path(scratch))
    mom_data["segment_size_um"] = MOM_SEGMENT_UM[-1]
    results = {
        "mom": mom_data,
        "fem": {name: fem[name] for name in FEM_RUNS if name in fem},
    }
    if all(name in fem for name in (BOX_LARGE, BOX_LARGER, MESH_FINE, MESH_FINER)):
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
        print(
            "\n| f | component | FEM reference (ohm) | FEM − MoM (ohm) | box change | "
            "mesh change | MoM change | FEM estimate | estimate | exceeds |"
        )
        print("|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for point in results["cross_check"]["points"]:
            for index, label in enumerate(("dR", "d(wL)")):
                cells = (
                    point["fem_reference_ohm"][index],
                    point["difference_ohm"][index],
                    point["box_change_ohm"][index],
                    point["mesh_change_ohm"][index],
                    point["mom_change_ohm"][index],
                    point["fem_tolerance_ohm"][index],
                    point["tolerance_ohm"][index],
                )
                exceeds = "yes" if point["exceeds_tolerance"][index] else "no"
                numbers = " | ".join(f"{value:+.6g}" for value in cells)
                frequency = point["frequency_hz"] / 1e9
                print(f"| {frequency:g} GHz | {label} | {numbers} | {exceeds} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
