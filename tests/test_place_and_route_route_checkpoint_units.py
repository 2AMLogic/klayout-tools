"""Units of the route stage's per-pass checkpoints (issue #11979): the
record, the binding, the stale-file clear and the first-pass series.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools import place_and_route_checkpoint_run as checkpoint_run
from klayout_tools import place_and_route_checkpoints as checkpoints
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_reports import detailed_route_convergence

# --------------------------------------------------------------------------- #
# Units
# --------------------------------------------------------------------------- #


def test_convergence_does_not_relabel_a_later_pass_as_the_first():
    """A resumed session has no pass-0 series; its unqualified series is the
    last pass's and must not read as the first pass's."""
    metrics = {"route__drc_errors__iter:0": 9, "route__drc_errors__iter:1": 0}
    assert detailed_route_convergence(metrics)["iteration_count"] == 2
    assert detailed_route_convergence(metrics, first_pass_ran=False) == {
        "first_iteration_drc_violation_count": None,
        "iteration_count": None,
        "drc_violations_per_iteration": None,
        "converged": None,
    }
    scoped = {"route_pass:0__route__drc_errors__iter:0": 3}
    assert (
        detailed_route_convergence(scoped, first_pass_ran=False)["iteration_count"] == 1
    )


def test_clear_keeps_only_the_resumed_pass_and_its_report(tmp_path):
    names = (
        "top_route_pass_0.odb",
        "top_route_pass_1.odb",
        "top_route_pass_1.odb.tmp",
        "top_route_pass_1_drc.rpt",
        "top_route_pass_1_maze.log",
        "top_route_checkpoints.json",
    )
    for name in names:
        (tmp_path / name).write_text("x")
    checkpoints.clear(str(tmp_path), "top", keep=1)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "top_route_pass_1.odb",
        "top_route_pass_1_drc.rpt",
    ]
    (only,) = checkpoints.completed(str(tmp_path), "top", 1)
    assert only["pass_index"] == 1 and only["drc_violation_count"] is None
    checkpoints.clear(str(tmp_path), "top")
    assert list(tmp_path.iterdir()) == []


def test_record_is_written_atomically_and_malformed_is_no_record(tmp_path):
    out = str(tmp_path)
    checkpoints.write_record(
        out, "top", input_hash="h", status="running", checkpoints=[]
    )
    assert checkpoints.load_record(out, "top") == {
        "schema": checkpoints.RECORD_SCHEMA,
        "input_hash": "h",
        "status": "running",
        "checkpoints": [],
    }
    assert not (tmp_path / "top_route_checkpoints.json.tmp").exists()
    # A record that cannot be serialised is dropped, never raised.
    checkpoints.write_record(
        out,
        "top",
        input_hash="h",
        status="running",
        checkpoints=[{"pass_index": object()}],
    )
    assert checkpoints.load_record(out, "top")["input_hash"] == "h"  # the old one
    assert not (tmp_path / "top_route_checkpoints.json.tmp").exists()
    for text in ("{", "[]", json.dumps({"schema": "other", "checkpoints": []})):
        (tmp_path / "top_route_checkpoints.json").write_text(text)
        assert checkpoints.load_record(out, "top") is None
    (tmp_path / "top_route_checkpoints.json").write_text(
        json.dumps(
            {
                "schema": checkpoints.RECORD_SCHEMA,
                "input_hash": "h",
                "checkpoints": [{"pass_index": "0"}],
            }
        )
    )
    assert checkpoints.load_record(out, "top") is None


def test_failure_without_a_completed_checkpoint_adds_no_clause(tmp_path):
    exc = PlaceAndRouteError("boom")
    checkpoint_run.attach_failure(
        exc, str(tmp_path), "top", final_pass=0, input_hash="h"
    )
    assert str(exc) == "boom"
    assert exc.details == {"route_checkpoints": []}
    assert _record_status(tmp_path) == "failed"


def _record_status(tmp_path: Path) -> str:
    return json.loads((tmp_path / "top_route_checkpoints.json").read_text())["status"]


def test_binding_ignores_the_repair_keys_and_follows_everything_else(tmp_path):
    netlist = tmp_path / "top.v"
    netlist.write_text("module top; endmodule\n")
    request = {
        "seed": 1,
        "max_antenna_repair_iterations": 1,
        "antenna_repair_ratio_margin": 5,
        "stage_timeout_s": 9,
    }
    files = [str(netlist), None]
    base = checkpoints.binding_hash(
        previous_hash="p", request=request, input_files=files
    )
    same = checkpoints.binding_hash(
        previous_hash="p",
        request=request
        | {
            "max_antenna_repair_iterations": 0,
            "antenna_repair_ratio_margin": 0,
            "stage_timeout_s": 1,
        },
        input_files=files,
    )
    assert base == same
    assert base != checkpoints.binding_hash(
        previous_hash="q", request=request, input_files=files
    )
    assert base != checkpoints.binding_hash(
        previous_hash="p", request=request | {"seed": 2}, input_files=files
    )
    netlist.write_text("module top; wire n; endmodule\n")
    assert base != checkpoints.binding_hash(
        previous_hash="p", request=request, input_files=files
    )
