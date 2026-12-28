"""Replay the substrate-eddy FEM fixtures without a geode-fem build in CI."""

import json
import multiprocessing
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools._file_lock import lock_writer

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples/em/substrate_eddy"


@pytest.fixture
def compare(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return runpy.run_path(str(_EXAMPLE / "compare.py"))["main"].__globals__


@pytest.mark.parametrize(
    "name", ["box_304_coarse", "box_368_coarse", "box_496_coarse", "box_496_fine"]
)
def test_fem_replay_passes_the_recorded_mesh_and_solver(
    compare, tmp_path, monkeypatch, name
):
    recorded = json.loads((_EXAMPLE / "results.json").read_text())["fem"][name]
    out = tmp_path / "result.json"

    def capture(command, *, cwd, check):
        assert cwd == tmp_path and check
        driver_args = command[command.index("--") + 1 :]
        assert driver_args[:-2] == recorded["args"].split()
        assert ("--iterative" in driver_args) == recorded["params"]["iterative"]
        assert driver_args[-2:] == ["--out", str(out)]
        out.write_text("{}")

    monkeypatch.setattr(compare["subprocess"], "run", capture)
    assert compare["run_fem"](tmp_path, compare["FEM_RUNS"][name], out) == {}


def test_recorded_comparison_uses_matched_boxes_and_observable_error_estimates(compare):
    results = json.loads((_EXAMPLE / "results.json").read_text())
    check = results["cross_check"]
    runs = [results["fem"][name] for name in compare["FEM_RUNS"]]
    small, near, large, fine = (run["params"] for run in runs)
    assert {run["params"]["wafer_um"] for run in runs} == {compare["WAFER_UM"]}
    assert len({run["geode_fem"]["commit"] for run in runs}) == 1
    for key in ("box_half_um", "box_top_um"):
        assert small[key] < near[key] < large[key] == fine[key]
    for key in ("step_um", "depth_step_um"):
        assert small[key] == near[key] == large[key] > fine[key]
    for run in runs:
        mesh = run["mesh"]
        nx, ny, nz = (mesh[axis] for axis in ("n_x", "n_y", "n_z"))
        assert mesh["n_edges"] - mesh["n_interior"] == 6 * (nx * ny + ny * nz + nz * nx)
        for solve in run["solves"]:
            for point in solve["points"]:
                assert point["residual_rel"] <= 1e-10
                assert point["z_loop_ohm"] == pytest.approx(
                    point["z_loop_moments_ohm"], rel=1e-9, abs=1e-10
                )
    assert check == compare["cross_check"](results)
    near_delta, large_delta, fine_delta = (
        compare["fem_delta"](run) for run in runs[1:]
    )
    for point in check["points"]:
        box, mesh, mismatch, estimate = (
            point[key]
            for key in (
                "box_change_ohm",
                "mesh_change_ohm",
                "difference_ohm",
                "tolerance_ohm",
            )
        )
        frequency = point["frequency_hz"]
        assert box == [
            b - a
            for a, b in zip(near_delta[frequency], large_delta[frequency], strict=True)
        ]
        assert mesh == [
            b - a
            for a, b in zip(large_delta[frequency], fine_delta[frequency], strict=True)
        ]
        assert estimate == [abs(box[0]) + abs(mesh[0]), abs(box[1]) + abs(mesh[1])]
        assert point["exceeds_tolerance"] == [
            abs(mismatch[0]) > estimate[0],
            abs(mismatch[1]) > estimate[1],
        ]
        assert all(
            band < abs(effect)
            for band, effect in zip(estimate, point["fem_delta_ohm"], strict=True)
        )


def test_replay_clones_committed_sources_and_leaves_user_files_alone(
    compare, tmp_path, monkeypatch
):
    source = tmp_path / "source"
    source.mkdir()
    manifest = source / "Cargo.toml"
    manifest.write_text('[workspace.package]\nversion = "0.10.0"\n')
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    subprocess.run(["git", "add", "Cargo.toml"], cwd=source, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "fixture",
        ],
        cwd=source,
        check=True,
    )
    user_file = source / "examples/substrate_eddy/keep.txt"
    user_file.parent.mkdir(parents=True)
    user_file.write_text("user data")
    manifest.write_text("local edits")
    commit = compare["geode_fem_commit"](source)
    name = next(iter(compare["FEM_RUNS"]))

    def capture(checkout, args, result_path):
        assert checkout != source
        assert (checkout / "examples/substrate_eddy/src/main.rs").exists()
        assert not (checkout / "examples/substrate_eddy/keep.txt").exists()
        assert compare["geode_fem_commit"](checkout) == commit
        return {}

    monkeypatch.setitem(compare, "run_fem", capture)
    runs = compare["replay_fem"](source, tmp_path, [name], commit)
    assert runs[name]["geode_fem"] == {"commit": commit, "version": "0.10.0"}
    assert runs[name]["driver_sha256"] == compare["driver_sha256"]()
    assert user_file.read_text() == "user data"
    assert manifest.read_text() == "local edits"


def test_unknown_preset_fails_before_writing(compare, tmp_path, monkeypatch):
    path = tmp_path / "results.json"
    monkeypatch.setattr(
        sys, "argv", ["compare.py", "--fem", "--only", "typo", "--out", str(path)]
    )
    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    assert not path.exists()


def test_partial_replay_refuses_to_relabel_retained_runs(
    compare, tmp_path, monkeypatch, capsys
):
    checkout = tmp_path / "geode-fem"
    checkout.mkdir()
    (checkout / "Cargo.toml").touch()
    path = tmp_path / "results.json"
    selected, untouched, *_ = compare["FEM_RUNS"]
    contents = json.dumps(
        {
            "fem": {
                untouched: {
                    "args": compare["FEM_RUNS"][untouched],
                    "geode_fem": {"commit": "old"},
                }
            }
        }
    )
    path.write_text(contents)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "compare.py",
            "--fem",
            "--only",
            selected,
            "--out",
            str(path),
            "--geode-fem-dir",
            str(checkout),
            "--work",
            str(tmp_path / "work"),
        ],
    )
    monkeypatch.setitem(compare, "geode_fem_commit", lambda checkout: "new")
    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    assert "incompatible with this replay" in capsys.readouterr().err
    assert path.read_text() == contents
    assert not (tmp_path / "work").exists()


def test_partial_replay_retains_other_runs_at_the_same_revision(
    compare, tmp_path, monkeypatch
):
    results = json.loads((_EXAMPLE / "results.json").read_text())
    selected, untouched, *_ = compare["FEM_RUNS"]
    retained = results["fem"][untouched]
    commit = retained["geode_fem"]["commit"]
    # Stands in for the recorded driver, so a later driver edit is not a failure.
    monkeypatch.setitem(compare, "driver_sha256", lambda: retained["driver_sha256"])
    (tmp_path / "Cargo.toml").touch()
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"fem": {untouched: retained}}))
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "compare.py",
            "--fem",
            "--only",
            selected,
            "--out",
            str(path),
            "--geode-fem-dir",
            str(tmp_path),
            "--work",
            str(tmp_path / "work"),
        ],
    )
    monkeypatch.setitem(compare, "geode_fem_commit", lambda checkout: commit)
    monkeypatch.setitem(compare, "mom_results", lambda work: results["mom"])

    def replay(source, work, names, revision):
        assert names == [selected] and revision == commit
        return {selected: results["fem"][selected]}

    monkeypatch.setitem(compare, "replay_fem", replay)
    assert compare["main"]() == 0
    output = json.loads(path.read_text())
    assert output["fem"] == {selected: results["fem"][selected], untouched: retained}
    assert "cross_check" not in output


def _partial_replay_worker(directory, preset, first_solving, second_writing):
    main = runpy.run_path(str(_EXAMPLE / "compare.py"))["main"]
    compare = main.__globals__
    fixture = json.loads((_EXAMPLE / "results.json").read_text())
    run = fixture["fem"][preset]
    first = preset == "box_368_coarse"

    def replay(source, work, names, commit):
        assert names == [preset] and commit == run["geode_fem"]["commit"]
        if first:
            first_solving.set()
            assert second_writing.wait(20)
        else:
            # A writer that reaches its solve without locking has already
            # read a stale snapshot. Let both finish to check the lost update.
            second_writing.set()
        return {preset: run}

    if not first:
        assert first_solving.wait(20)

    def signal_and_lock(fd):
        if not first:
            second_writing.set()
        lock_writer(fd)

    compare.update(
        driver_sha256=lambda: run["driver_sha256"],
        lock_writer=signal_and_lock,
        replay_fem=replay,
        mom_results=lambda work: fixture["mom"],
        geode_fem_commit=lambda source: run["geode_fem"]["commit"],
    )
    sys.argv = [
        "compare.py",
        "--fem",
        "--only",
        preset,
        "--geode-fem-dir",
        str(directory),
        "--out",
        str(directory / "results.json"),
        "--work",
        str(directory / "work"),
    ]
    assert main() == 0


def test_concurrent_partial_replays_preserve_both_solves_and_cross_check(tmp_path):
    fixture = json.loads((_EXAMPLE / "results.json").read_text())
    output = tmp_path / "results.json"
    # Together the concurrent updates supply the two missing runs.
    selected = ["box_368_coarse", "box_496_fine"]
    retained = {k: v for k, v in fixture["fem"].items() if k not in selected}
    output.write_text(json.dumps({"fem": retained}))
    (tmp_path / "Cargo.toml").touch()

    ctx = multiprocessing.get_context("spawn")
    first_solving, second_writing = ctx.Event(), ctx.Event()
    workers = [
        ctx.Process(
            target=_partial_replay_worker,
            args=(tmp_path, name, first_solving, second_writing),
        )
        for name in selected
    ]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join(30)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join()
    assert json.loads(output.read_text()) == fixture


def test_mom_current_path_closes_through_the_fem_corner_centres(compare):
    side = runpy.run_path(str(_EXAMPLE / "_mom_loop.py"))
    half, width = (compare["FEM_PHYSICS"][k] for k in ("half_um", "bar_width_um"))
    corners = {width / 2, 2 * half - width / 2}
    path = side["current_path"]()
    assert len(path) == 4
    assert {point for segment in path for point in segment} == {
        (x, y) for x in corners for y in corners
    }
    # Boxes that only abut leave the centrelines sqrt(2) um apart at corners.
    side["BOXES"].update(
        south=(0, 0, 100, 2),
        east=(98, 2, 100, 98),
        north=(0, 98, 100, 100),
        west=(0, 2, 2, 98),
    )
    with pytest.raises(ValueError, match="current path is open"):
        side["current_path"]()


def test_driver_digest_follows_sources_and_manifest(compare, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    source = tmp_path / "src/main.rs"
    source.write_text("const WAFER_UM: f64 = 750.0;\n")
    first = compare["driver_sha256"](tmp_path)
    (tmp_path / "notes.txt").write_text("not compiled")
    assert compare["driver_sha256"](tmp_path) == first
    source.write_text("const WAFER_UM: f64 = 200.0;\n")
    assert compare["driver_sha256"](tmp_path) != first


@pytest.mark.parametrize(
    "change, message",
    [
        ({"retained_driver": "other"}, "incompatible with this replay"),
        ({"retained_driver": None}, "incompatible with this replay"),
        ({"new_driver": "other"}, "mixed or unrecorded"),
        ({"new_wafer_um": 200.0}, "differs from the MoM fixture in wafer_um"),
    ],
)
def test_incompatible_partial_replay_preserves_the_previous_output(
    compare, tmp_path, monkeypatch, capsys, change, message
):
    results = json.loads((_EXAMPLE / "results.json").read_text())
    selected = compare["MESH_FINE"]
    new = results["fem"].pop(selected)
    recorded = new["driver_sha256"]
    for run in results["fem"].values():
        if "retained_driver" in change:
            run["driver_sha256"] = change["retained_driver"]
    new["driver_sha256"] = change.get("new_driver", recorded)
    new["params"]["wafer_um"] = change.get("new_wafer_um", compare["WAFER_UM"])
    path = tmp_path / "results.json"
    contents = json.dumps(results)
    path.write_text(contents)
    (tmp_path / "Cargo.toml").touch()
    argv = ["compare.py", "--fem", "--only", selected, "--out", str(path)]
    argv += ["--geode-fem-dir", str(tmp_path), "--work", str(tmp_path / "work")]
    monkeypatch.setattr(sys, "argv", argv)
    commit = new["geode_fem"]["commit"]
    monkeypatch.setitem(compare, "geode_fem_commit", lambda checkout: commit)
    monkeypatch.setitem(compare, "driver_sha256", lambda: recorded)
    monkeypatch.setitem(compare, "replay_fem", lambda *args: {selected: new})
    monkeypatch.setitem(compare, "mom_results", lambda work: results["mom"])
    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    assert message in capsys.readouterr().err
    assert path.read_text() == contents


def _ordinary_replay(compare, tmp_path, monkeypatch, results):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(results))
    argv = ["compare.py", "--out", str(path), "--work", str(tmp_path / "work")]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setitem(compare, "mom_results", lambda work: results["mom"])
    return path


def test_ordinary_replay_accepts_the_recorded_presets(compare, tmp_path, monkeypatch):
    results = json.loads((_EXAMPLE / "results.json").read_text())
    path = _ordinary_replay(compare, tmp_path, monkeypatch, results)
    assert compare["main"]() == 0
    assert json.loads(path.read_text()) == results


@pytest.mark.parametrize(
    "source, changes, differing",
    [
        ("box_304_coarse", {}, "args, step_um, depth_step_um, box_half_um, box_top_um"),
        ("box_496_coarse", {}, "args, step_um, depth_step_um"),
        ("box_496_fine", {"args": "--iterative"}, "args"),
        ("box_496_fine", {"params": {"box_top_um": 325.0}}, "box_top_um"),
        ("box_496_fine", {"params": {"depth_step_um": 2.0}}, "depth_step_um"),
    ],
)
def test_ordinary_replay_refuses_a_record_that_does_not_match_its_slot(
    compare, tmp_path, monkeypatch, capsys, source, changes, differing
):
    results = json.loads((_EXAMPLE / "results.json").read_text())
    slot = compare["MESH_FINE"]
    record = json.loads(json.dumps(results["fem"][source]))
    record["args"] = changes.get("args", record["args"])
    record["params"].update(changes.get("params", {}))
    results["fem"][slot] = record
    path = _ordinary_replay(compare, tmp_path, monkeypatch, results)
    contents = path.read_text()
    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    message = f"FEM run {slot!r} does not match its preset in {differing}\n"
    assert message in capsys.readouterr().err
    assert path.read_text() == contents
