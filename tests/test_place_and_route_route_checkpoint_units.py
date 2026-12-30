"""Units of the route stage's per-pass checkpoints (issue #11979): the
record, the binding, the stale-file clear and the first-pass series.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route_checkpoint_run as checkpoint_run
from klayout_tools import place_and_route_checkpoints as checkpoints
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_detailed_route import detailed_route_pass_lines
from klayout_tools.place_and_route_hints import (
    _repair_candidates,
    antenna_repair_failure,
)
from klayout_tools.place_and_route_reports import detailed_route_convergence
from test_place_and_route_antenna_repair_failure import _DIODE, _candidates_block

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
    inherited = checkpoints.entry(str(tmp_path), "top", 1, 2)
    checkpoints.clear(str(tmp_path), "top", inherited)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "top_route_pass_1.odb",
        "top_route_pass_1_drc.rpt",
        "top_route_pass_1_maze.log",
    ]
    (only,) = checkpoints.completed(str(tmp_path), "top", 1)
    assert only["pass_index"] == 1 and only["drc_violation_count"] is None
    checkpoints.clear(str(tmp_path), "top", None)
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


@pytest.mark.parametrize("recorded_cap", [True, False])
def test_unlisted_checkpoint_after_hard_stop_uses_the_previous_cap(
    tmp_path, recorded_cap
):
    # The caller raised the cap after pass 2 was written, before after_stage
    # replaced the running record. Its own DRC/maze pair has the stable names.
    out = str(tmp_path)
    checkpoints.write_record(
        out,
        "top",
        input_hash="h",
        status="running",
        checkpoints=[],
        max_pass=2 if recorded_cap else None,
    )
    (tmp_path / "pnr_top_route.tcl").write_text(
        "klt_route_checkpoint 2 top_route_pass_2.odb\n"
    )
    (tmp_path / "top_route_pass_2.odb").touch()
    (tmp_path / "top_route_drc.rpt").write_text("violation type: Short\n")
    (tmp_path / "top_route_maze.log").write_text("pass 2")
    inherited = checkpoints.resume_entry(
        out, "top", pass_index=2, final_pass=5, input_hash="h"
    )
    assert inherited["drc_violation_count"] == 1
    checkpoints.before_launch(
        out, "top", input_hash="h", inherited=inherited, final_pass=5
    )
    assert (tmp_path / "top_route_pass_2_maze.log").read_text() == "pass 2"
    assert not (tmp_path / "top_route_drc.rpt").exists()
    running = checkpoints.load_record(out, "top")
    assert running["checkpoints"] == [checkpoints.entry(out, "top", 2, 5)]


def test_missing_checkpoint_reports_do_not_inherit_stale_canonical_files(tmp_path):
    out = str(tmp_path)
    # A legacy, interrupted run without a script has no evidence associating
    # stable report names with this ODB.
    checkpoints.write_record(
        out, "top", input_hash="h", status="running", checkpoints=[]
    )
    (tmp_path / "top_route_pass_0.odb").touch()
    (tmp_path / "top_route_drc.rpt").write_text("stale")
    (tmp_path / "top_route_maze.log").write_text("stale")
    inherited = checkpoints.resume_entry(
        out, "top", pass_index=0, final_pass=0, input_hash="h"
    )
    assert inherited["drc_violation_count"] is None
    checkpoints.before_launch(
        out, "top", input_hash="h", inherited=inherited, final_pass=0
    )
    assert not (tmp_path / "top_route_drc.rpt").exists()
    assert not (tmp_path / "top_route_maze.log").exists()


@pytest.mark.parametrize(
    "operation", ["repair_antennas:3", "detailed_route:3", None, "completed", "unknown"]
)
def test_guard_error_uses_only_an_active_operation_of_the_resumed_script(operation):
    lines = detailed_route_pass_lines(
        "out", "gcd", 1, final_pass=4, first_pass=3, diode_cell=_DIODE, ratio_margin=0
    )
    # The pinned engine reports the last line of the enclosing Tcl command.
    guards = [i for i, line in enumerate(lines) if line == "if {!$klt_antenna_clean} {"]
    closing_line = guards[1]
    assert lines[closing_line - 1] == "}"
    stdout = _candidates_block(3, 4, "n3")
    if operation == "completed":
        stdout += "KLT_ROUTE_OP_END detailed_route:3 t=100\n"
    elif operation is not None:
        stdout += f"KLT_ROUTE_OP_BEGIN {operation} t=100\n"
    stdout += f"Error: route.tcl, {closing_line} GRT-0232\n"
    failure = antenna_repair_failure(
        "route", lines, "route.tcl", fake_completed(stdout=stdout)
    )
    if operation in (None, "completed", "unknown"):
        assert failure is None
    else:
        assert failure["failed_step"] == operation.split(":")[0]
        assert failure["pass_index"] == 3 and failure["pass_count"] == 4
        assert failure["command"] == lines[failure["script_line"] - 1]
        assert failure["command"].startswith(failure["failed_step"] + " ")
        assert failure["candidate_nets"] == ["n3"]


@pytest.mark.parametrize(
    "summary,expected",
    [
        ("", (None, None)),
        ("[INFO ANT-0002] Found 0 net violations.", ([], 0)),
        ("klt: antenna candidate check failed: 0", (None, None)),
    ],
)
def test_unmeasured_candidates_in_a_guarded_repair_failure(summary, expected):
    stdout = _candidates_block(1, 1).replace(
        "[INFO ANT-0002] Found 0 net violations.", summary
    )
    assert _repair_candidates(stdout, 1) == expected
