"""Independent FEM comparison of `klt mom`'s two-port winding result (issue
#10061): the port-Q peak and the self-resonant frequency of the two-turn
benchmark spiral, solved by `klt mom` and by geode-fem's edge-element driven
solve.

Run from the repository root:

    uv run python examples/em/spiral_two_port/compare.py       # replay, no solvers
    uv run --extra dev --group mom python \\
        examples/em/spiral_two_port/compare.py --mom            # re-run klt mom
    uv run --with gmsh==5.0.0 --with numpy --with scipy --with mkl python \\
        examples/em/spiral_two_port/compare.py --fem \\
        --geode-fem-dir ~/GitHub/geode-fem                      # re-run the FEM

Each run is a set of frequency samples of the driving-point impedance with
port 2 grounded. Both solvers' samples are placed by one adaptive rule
(`sample`) and reduced by one summary (`summarize`), so neither side's
peak or resonance depends on how it was extracted. `cross_check` takes the
reference values and error estimates from the recorded runs.
`docs/design/mom-validation.md` records the result. `--only` selects runs;
`--out` writes a different file (the default is `comparison.json`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from spiral_mom import physical_inputs, run_mom_preset
from spiral_record import (
    check_comparable,
    check_fem_return,
    on_fixture_stackup,
    stale_runs,
)
from spiral_runs import (
    CHECK_HZ,
    FEM_RUNS,
    GEODE_FEM_COMMIT,
    MOM_ANCHOR_RUNS,
    MOM_RUNS,
    Z0_OHM,
    surface_resistance_ohm,
)
from spiral_summary import cross_check, extrapolate, sample, summarize, table

__all__ = [
    "FEM_RUNS",
    "MOM_ANCHOR_RUNS",
    "MOM_RUNS",
    "check_comparable",
    "cross_check",
    "extrapolate",
    "summarize",
]

_DIR = Path(__file__).resolve().parent

_REPO = _DIR.parents[2]

_DRIVER_SRC = _DIR / "geode_driver"

_RESULTS = _DIR / "comparison.json"

#: Marks a driver directory this script staged, and so may replace.
_STAGE_MARKER = ".staged-by-compare"


def driver_sha256(root: Path = _DRIVER_SRC) -> str:
    """Digest of the local FEM driver's manifest and Rust sources."""
    digest = hashlib.sha256()
    for path in [root / "Cargo.toml", *sorted(root.rglob("*.rs"))]:
        name = path.relative_to(root).as_posix().encode()
        data = path.read_bytes()
        digest.update(b"%d:%s%d:" % (len(name), name, len(data)) + data)
    return digest.hexdigest()


def mesh_source_sha256() -> str:
    """Digest of the mesh generator."""
    return hashlib.sha256((_DIR / "fem_mesh.py").read_bytes()).hexdigest()


def build_driver(geode_fem_dir: Path, work: Path) -> Path:
    """Stage the driver in a scratch clone of geode-fem at the recorded
    revision (`work / "geode-fem"`, reused when it exists) and build it.

    `geode_fem_dir` itself is never written to, and an existing driver
    directory is replaced only if an earlier run staged it."""
    checkout = work / "geode-fem"
    if checkout.resolve().is_relative_to(geode_fem_dir.resolve()):
        raise ValueError(
            f"{checkout} is inside {geode_fem_dir}; pass another --work directory"
        )
    if not checkout.exists():
        subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--local",
                "--no-checkout",
                "--",
                str(geode_fem_dir),
                str(checkout),
            ],
            check=True,
        )
        subprocess.run(
            ["git", "checkout", "--quiet", "--detach", GEODE_FEM_COMMIT],
            cwd=checkout,
            check=True,
        )
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=checkout,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if head != GEODE_FEM_COMMIT:
        raise ValueError(f"{checkout} is at {head}, not {GEODE_FEM_COMMIT}")
    staged = checkout / "examples" / "spiral_two_port"
    if staged.exists():
        if not (staged / _STAGE_MARKER).is_file():
            raise ValueError(
                f"{staged} was not staged by this script; move it or pass another"
                " --work directory"
            )
        shutil.rmtree(staged)
    # Marked first, so an interrupted copy can still be replaced.
    staged.mkdir(parents=True)
    (staged / _STAGE_MARKER).touch()
    shutil.copytree(_DRIVER_SRC, staged, dirs_exist_ok=True)
    target = Path(os.environ.get("CARGO_TARGET_DIR") or checkout / "target")
    subprocess.run(
        ["cargo", "build", "--release", "-j", "2", "-p", "spiral_two_port"],
        cwd=checkout,
        env={**os.environ, "CARGO_TARGET_DIR": str(target)},
        check=True,
    )
    return target / "release" / "spiral_two_port"


def run_fem_preset(name: str, binary: Path, work: Path) -> dict[str, Any]:
    import fem_mesh
    import fem_solve

    preset = FEM_RUNS[name]
    inputs = physical_inputs(preset["stack"])
    check_fem_return(inputs)
    winding = inputs["stackup"][0]
    surface_ohm = surface_resistance_ohm(winding["conductivity_S_per_m"])
    mesh_path, system = work / "mesh.json", work / "system.bin"
    argv = ["--out", str(mesh_path)]
    for key, value in preset.items():
        argv += [f"--{key.replace('_', '-')}", str(value)]
    mesh = fem_mesh.build(fem_mesh.parser().parse_args(argv))
    mesh_path.write_text(json.dumps(mesh))
    port1_um = mesh["port1_um"]
    width = mesh["port_width_um"]
    del mesh

    start = time.monotonic()
    process = subprocess.Popen(
        [
            str(binary),
            "--mesh",
            str(mesh_path),
            "--surface-resistance-ohm",
            repr(surface_ohm),
            "--port-resistance-ohm",
            repr(Z0_OHM),
            "--export",
            str(system),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )

    def read() -> dict[str, Any]:
        line = process.stdout.readline()
        if not line:
            raise RuntimeError(f"the FEM driver stopped on {name}")
        return json.loads(line)

    direct = None
    try:
        stats = read()
        print(f"[geode-fem] {name}: {stats}", flush=True)
        if name.split("/")[1] == "medium":
            # geode-fem's own direct solve at one frequency.
            process.stdin.write(f"{CHECK_HZ!r}\n")
            process.stdin.flush()
            direct = read()
        # The driver is done: free its memory before the sweep.
        process.stdin.close()
        process.wait()
        with fem_solve.Sweep(system) as sweep:

            def evaluate(frequencies_hz: list[float]) -> list[dict[str, Any]]:
                out = []
                for frequency in frequencies_hz:
                    z, residual = sweep.solve(frequency, Z0_OHM, width)
                    out.append(
                        {
                            "frequency_hz": frequency,
                            "z_ohm": [z.real, z.imag],
                            "residual_rel": residual,
                        }
                    )
                    print(f"[geode-fem] {name}: {out[-1]}", flush=True)
                return out

            points = sample(evaluate)
            check = None
            if direct:
                (mine,) = evaluate([CHECK_HZ])
                check = {
                    "frequency_hz": CHECK_HZ,
                    "faer_z_ohm": direct["z_ohm"],
                    "pardiso_z_ohm": mine["z_ohm"],
                }
                print(f"[geode-fem] {name}: {check}", flush=True)
    finally:
        process.stdin.close()
        process.wait()
        system.unlink(missing_ok=True)
    print(f"[geode-fem] {name}: {time.monotonic() - start:.0f}s", flush=True)
    stats.pop("assemble_seconds")
    run = {
        "preset": preset,
        "inputs": inputs,
        "driver_sha256": driver_sha256(),
        "mesh_sha256": mesh_source_sha256(),
        "geode_fem_commit": GEODE_FEM_COMMIT,
        "port1_um": port1_um,
        "mesh": stats,
        "points": points,
    }
    if check:
        run["solver_check"] = check
    return run


def missing_runs(results: dict[str, Any]) -> list[str]:
    missing = [n for n in FEM_RUNS if n not in results.get("fem", {})]
    mom = {**MOM_ANCHOR_RUNS, **MOM_RUNS}
    return missing + [n for n in mom if n not in results.get("mom", {})]


def save(out: Path, side: str, name: str, run: dict[str, Any]) -> None:
    """Add one run to `out`, under a lock so concurrent replays can share it.

    A replaced anchor run drops the composed runs made from it, and a `klt mom`
    run drops those of every other solver build or stackup; dropped runs count
    as missing. A run solved on a stackup other than the fixture's, or composed
    from anchors that `out` does not hold from the same build, is refused, and
    `out` is left as it was."""
    from klayout_tools._file_lock import lock_writer

    fd = os.open(out.with_name(f".{out.name}.lock"), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        lock_writer(fd)
        results = json.loads(out.read_text()) if out.exists() else {}
        results.setdefault(side, {})[name] = run
        if not on_fixture_stackup(run):
            raise ValueError(f"{name} was not solved on the fixture's stackup")
        if name in stale_runs(results):
            raise ValueError(f"{name} was not computed from the anchors in {out}")
        if side == "mom":
            build = run.get("solver_fingerprint")
            for other, old in list(results["mom"].items()):
                if old.get("solver_fingerprint") != build:
                    del results["mom"][other]
                    print(f"dropped {other}: another solver build made it")
                elif not on_fixture_stackup(old):
                    del results["mom"][other]
                    print(f"dropped {other}: solved on another stackup")
        for other in stale_runs(results):
            del results["mom"][other]
            print(f"dropped {other}: its anchors changed, run it again")
        if not missing_runs(results):
            results["cross_check"] = cross_check(results)
        else:
            results.pop("cross_check", None)
        write_results(out, results)
    finally:
        os.close(fd)


def write_results(out: Path, results: dict[str, Any]) -> None:
    """One sample per line keeps the record reviewable."""
    lines = ["{"]
    sides = [s for s in ("mom", "fem") if s in results]
    for side in sides:
        lines.append(f' "{side}": {{')
        names = sorted(results[side])
        for name in names:
            run = results[side][name]
            head = {k: v for k, v in run.items() if k != "points"}
            lines.append(f'  {json.dumps(name)}: {json.dumps(head)[:-1]}, "points": [')
            points = run["points"]
            lines += [
                f"   {json.dumps(p)}{',' if i + 1 < len(points) else ''}"
                for i, p in enumerate(points)
            ]
            lines.append("  ]}" + ("," if name != names[-1] else ""))
        more = side != sides[-1] or "cross_check" in results
        lines.append(" }" + ("," if more else ""))
    if "cross_check" in results:
        check = json.dumps(results["cross_check"], indent=1).replace("\n", "\n ")
        lines.append(f' "cross_check": {check}')
    lines.append("}")
    pending = out.with_name(f".{out.name}.pending")
    pending.write_text("\n".join(lines) + "\n")
    pending.replace(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mom", action="store_true", help="re-run klt mom")
    parser.add_argument("--fem", action="store_true", help="re-run geode-fem")
    parser.add_argument("--geode-fem-dir", type=Path)
    parser.add_argument("--only", action="append", help="run names to (re-)run")
    parser.add_argument("--out", type=Path, default=_RESULTS)
    parser.add_argument(
        "--work", type=Path, help="keep the geode-fem clone and its build here"
    )
    args = parser.parse_args(argv)
    if args.fem and args.geode_fem_dir is None:
        parser.error("--fem needs --geode-fem-dir")
    mom_runs = {**MOM_ANCHOR_RUNS, **MOM_RUNS}
    unknown = set(args.only or []) - set(FEM_RUNS) - set(mom_runs)
    if unknown:
        parser.error(f"unknown run {sorted(unknown)}")

    def selected(presets: dict[str, Any]) -> list[str]:
        return [n for n in presets if not args.only or n in args.only]

    out = args.out.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if args.fem:
            kept = args.work.resolve() if args.work else work
            binary = build_driver(args.geode_fem_dir.resolve(), kept)
            for name in selected(FEM_RUNS):
                save(out, "fem", name, run_fem_preset(name, binary, work))
        if args.mom:
            for name in selected(mom_runs):
                recorded = json.loads(out.read_text()) if out.exists() else {}
                save(out, "mom", name, run_mom_preset(name, work, recorded))

    results = json.loads(out.read_text())
    if missing := missing_runs(results):
        print(f"not yet recorded: {', '.join(missing)}")
        return 0
    print(table(cross_check(results)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
