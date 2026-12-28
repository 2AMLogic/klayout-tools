"""Substrate-eddy replays that reuse recorded or adopted FEM runs."""

import json
import sys

import pytest

from _substrate_eddy_support import EXAMPLE, load_compare


@pytest.fixture
def compare(monkeypatch):
    return load_compare(monkeypatch)


def _ordinary_replay(compare, tmp_path, monkeypatch, results):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(results))
    argv = ["compare.py", "--out", str(path), "--work", str(tmp_path / "work")]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setitem(compare, "mom_results", lambda work: results["mom"])
    return path


def test_ordinary_replay_accepts_the_recorded_presets(compare, tmp_path, monkeypatch):
    results = json.loads((EXAMPLE / "results.json").read_text())
    path = _ordinary_replay(compare, tmp_path, monkeypatch, results)
    assert compare["main"]() == 0
    assert json.loads(path.read_text()) == results


@pytest.mark.parametrize("existing_destination", [False, True])
def test_adopting_disjoint_replays(
    compare, tmp_path, monkeypatch, existing_destination
):
    """Runs solved by concurrent replays are reused from their outputs."""
    recorded = json.loads((EXAMPLE / "results.json").read_text())
    solved = [compare["BOX_LARGER"], compare["MESH_FINER"]]
    argv = ["compare.py"]
    for name in solved:
        # An independent solve of the same preset has its own wall time.
        recorded["fem"][name]["solves"][0]["points"][0]["seconds"] += 1
        output = tmp_path / f"replay_{name}.json"
        output.write_text(json.dumps({"fem": {name: recorded["fem"][name]}, "mom": {}}))
        argv += ["--adopt", str(output)]
    path = tmp_path / "results.json"
    if existing_destination:
        retained = {k: v for k, v in recorded["fem"].items() if k not in solved}
        path.write_text(json.dumps({"fem": retained}))
    argv += ["--out", str(path), "--work", str(tmp_path / "work")]
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setitem(compare, "mom_results", lambda work: recorded["mom"])

    assert compare["main"]() == 0
    collected = json.loads(path.read_text())
    if existing_destination:
        assert collected == recorded
    else:
        assert collected == {
            "mom": recorded["mom"],
            "fem": {name: recorded["fem"][name] for name in solved},
        }


@pytest.mark.parametrize(
    "source", [{"params": {}, "mesh": {}, "solves": []}, {"fem": {}}, {"fem": []}]
)
def test_adopt_requires_a_nonempty_replay_map(
    compare, tmp_path, monkeypatch, capsys, source
):
    output = tmp_path / "new.json"
    replay = tmp_path / "replay.json"
    replay.write_text(json.dumps(source))
    monkeypatch.setattr(
        sys, "argv", ["compare.py", "--adopt", str(replay), "--out", str(output)]
    )
    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    error = capsys.readouterr().err
    assert str(replay) in error and "nonempty 'fem' map" in error
    assert not output.exists()


@pytest.mark.parametrize(
    "change, message",
    [
        ({"residual_rel": 1.0}, "differs from the one in hand"),
        ({"unknown": True}, "is not a preset"),
    ],
)
def test_adopting_a_conflicting_or_unknown_run_refuses(
    compare, tmp_path, monkeypatch, capsys, change, message
):
    recorded = json.loads((EXAMPLE / "results.json").read_text())
    name = compare["BOX_LARGER"]
    adopted = {name: json.loads(json.dumps(recorded["fem"][name]))}
    if "residual_rel" in change:
        adopted[name]["solves"][0]["points"][0]["residual_rel"] = change["residual_rel"]
    else:
        adopted["typo"] = adopted.pop(name)
    output = tmp_path / "replay.json"
    output.write_text(json.dumps({"fem": adopted}))
    path = _ordinary_replay(compare, tmp_path, monkeypatch, recorded)
    monkeypatch.setattr(
        sys,
        "argv",
        ["compare.py", "--adopt", str(output), "--out", str(path)],
    )
    contents = path.read_text()

    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    assert message in capsys.readouterr().err
    assert path.read_text() == contents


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
    results = json.loads((EXAMPLE / "results.json").read_text())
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


def test_full_fem_replay_refuses_to_discard_adopted_runs(
    compare, tmp_path, monkeypatch, capsys
):
    (tmp_path / "Cargo.toml").touch()
    path = tmp_path / "results.json"
    argv = ["compare.py", "--fem", "--geode-fem-dir", str(tmp_path)]
    argv += ["--adopt", str(tmp_path / "replay.json"), "--out", str(path)]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit, match="2"):
        compare["main"]()
    assert "--adopt with --fem needs --only" in capsys.readouterr().err
    assert not path.exists()
