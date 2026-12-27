"""Replay the substrate-eddy FEM fixtures without a geode-fem build in CI."""

import json
import runpy
import sys
from pathlib import Path

import pytest

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples/em/substrate_eddy"


@pytest.fixture
def compare(monkeypatch):
    monkeypatch.setattr(sys, "path", sys.path.copy())
    return runpy.run_path(str(_EXAMPLE / "compare.py"))


@pytest.mark.parametrize("name", ["small", "box_350", "box_500"])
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


def test_recorded_tolerance_is_the_largest_last_refinement_step(compare):
    results = json.loads((_EXAMPLE / "results.json").read_text())
    check = results["cross_check"]
    fem_delta = compare["fem_delta"]
    previous = fem_delta(results["fem"][check["previous_run"]])
    reference = fem_delta(results["fem"][check["fem_run"]])
    step = max(
        abs((prev - ref) / ref)
        for frequency, impedance in reference.items()
        for prev, ref in zip(previous[frequency], impedance, strict=True)
    )
    assert check["tolerance_relative"] == step
