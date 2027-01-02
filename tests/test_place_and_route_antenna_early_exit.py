"""Execute the generated route script in Tcl with controlled antenna counts."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)

pytestmark = [
    pytest.mark.usefixtures("real_build_identity_git"),
    pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires tclsh"),
]

# A routed design is represented by its pass index, including across read_db.
# All branching, filesystem operations and progress markers are the actual Tcl.
_ENGINE = """
set pass -1
set scope {}
set counts [lrange $argv 1 end]
namespace eval ord { proc get_db_block {} { return block } }
proc block {method args} {
    return [dict get {getNets {} findMarkerCategory NULL} $method]
}
foreach cmd {
    read_liberty set_dont_use set_cmd_units add_global_connection global_connect
    set_voltage_domain define_pdn_grid add_pdn_stripe pdngen set_routing_layers
    global_route repair_antennas all_registers report_worst_slack_metric
    report_tns_metric report_design_area_metrics report_fmax_metric report_power_metric
    report_clock_skew_metric report_check_types read_global_route_segments
} { proc $cmd {args} {} }
foreach cmd {filler_placement estimate_parasitics} { proc $cmd {args} "puts $cmd" }
namespace eval utl {
    proc push_metrics_stage {format} { set ::scope [string range $format 0 end-2] }
    proc pop_metrics_stage {} { set ::scope {} }
    proc metric_integer {key value} { puts "METRIC $::scope$key $value" }
}
proc write_text {path text} {
    set fd [open $path w]
    puts -nonewline $fd $text
    close $fd
}
foreach cmd {write_guides write_db write_def write_verilog} {
    proc $cmd {path args} { write_text $path $::pass }
}
proc read_db {path} {
    if {[string match "*_route_pass_*.odb" $path]} {
        set fd [open $path r]
        set ::pass [read $fd]
        close $fd
    }
}
proc detailed_route {args} {
    incr ::pass
    array set flags $args
    write_text $flags(-output_drc) [string repeat "violation type: Short\n" $::pass]
    write_text $flags(-output_maze) $::pass
    utl::metric_integer route__wirelength [expr {17 + $::pass}]
    utl::metric_integer route__drc_errors__iter:0 [expr {3 + $::pass}]
}
proc check_antennas {flag args} {
    set count [lindex $::counts $::pass]
    if {$flag eq "-report_file"} {
        set report {}
        for {set i 0} {$i < $count} {incr i} {
            append report "Net: n$i\n  Pin:   u$i/A (INV)\n    Layer: met1\n"
            append report "      Partial area ratio: 500.00\n"
            append report "      Required ratio: 400.00 (Side area) (VIOLATED)\n"
        }
        write_text [lindex $args 0] $report
    }
    if {$count eq "error"} { error 0 }
    puts "\\[INFO ANT-0002\\] Found $count net violations."
    return $count
}
source [lindex $argv 0]
"""


@pytest.fixture
def route(tmp_path, monkeypatch):
    run = subprocess.run
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    other_stages = subprocess.run
    engine = tmp_path / "engine.tcl"
    engine.write_text(_ENGINE)
    counts = []
    transcript = ""

    def fake_run(cmd, **kwargs):
        nonlocal transcript
        if cmd[0] != "openroad" or not cmd[-1].endswith("_route.tcl"):
            return other_stages(cmd, **kwargs)
        result = run(
            ["tclsh", engine, cmd[-1], *counts],
            text=True,
            capture_output=True,
            check=True,
        )
        transcript = result.stdout
        metrics = {
            k: int(v) for k, v in re.findall(r"^METRIC (\S+) (\d+)$", transcript, re.M)
        }
        Path(cmd[-2]).write_text(json.dumps(metrics))
        return result

    monkeypatch.setattr(subprocess, "run", fake_run)
    request = Path(
        _setup_success_env(
            tmp_path, monkeypatch, constraints={}, max_antenna_repair_iterations=5
        )
    )

    def execute(verdicts, *, cap=5, margin=0, resume=None):
        counts[:] = verdicts
        data = json.loads(request.read_text())
        data.update(
            max_antenna_repair_iterations=cap, antenna_repair_ratio_margin=margin
        )
        request.write_text(json.dumps(data))
        report = run_place_and_route(
            str(request), resume=resume is not None, route_checkpoint=resume
        )
        begins = re.findall(r"^KLT_ROUTE_OP_BEGIN (\S+) ", transcript, re.M)
        assert re.findall(r"^KLT_ROUTE_OP_END (\S+) ", transcript, re.M) == begins
        assert "filler_placement\nestimate_parasitics" in transcript
        return report, begins

    return execute


def _check_result(report, last, cap, final_count, *, first=0, resumed=False):
    stage = report["stages"][-1]
    if last < cap:
        assert stage["antenna_repair_early_exit"] == {
            "reason": "zero_antenna_violations",
            "last_pass": last,
            "skipped_passes": cap - last,
        }
    else:
        assert "antenna_repair_early_exit" not in stage
    assert report["antenna_violation_count"] == final_count
    assert report["antenna_violation_entry_count"] == final_count
    assert report["route_drc_violation_count"] == last
    assert report["congestion"]["completeness"]["unrouted_net_count"] == 0
    series = report["congestion"]["detailed_route"]["drc_violations_per_iteration"]
    assert series == (None if resumed else [3])
    if not resumed or first < last:
        assert report["wirelength_um"] == 17 + last
    assert Path(report["antenna_report_path"]).exists()
    for key in ("def_path", "verilog_path", "odb_path"):
        assert Path(report[key]).read_text() == str(last)
    assert Path(report["gds_path"]).exists()
    out = Path(report["odb_path"]).parent
    assert (out / "gcd_route_maze.log").read_text() == str(last)
    checks = stage["route_checkpoints"]
    assert (
        json.loads((out / "gcd_route_checkpoints.json").read_text())["checkpoints"]
        == checks
    )
    assert [c["pass_index"] for c in checks] == list(range(first, last + 1))
    assert [c["drc_violation_count"] for c in checks] == list(range(first, last + 1))
    assert sorted(out.glob("gcd_route_pass_*.odb")) == [
        Path(c["odb_path"]) for c in checks
    ]
    assert Path(checks[-1]["drc_report_path"]) == out / "gcd_route_drc.rpt"
    return out


def test_clean_rerun_clears_a_capped_runs_reports_and_skipped_checkpoints(route):
    report, ops = route(["2"] * 6)
    expected = ["global_route", "detailed_route:0"]
    for i in range(1, 6):
        expected.extend((f"repair_antennas:{i}", f"detailed_route:{i}"))
    assert ops == expected
    _check_result(report, 5, 5, 2)

    report, ops = route(["0"])
    assert ops == ["global_route", "detailed_route:0"]
    out = _check_result(report, 0, 5, 0)
    assert list(out.glob("gcd_route_pass_[1-5]*")) == []


@pytest.mark.parametrize("initial", ["2", "", "ambiguous", "error"])
def test_only_a_confirmed_zero_stops_the_next_repair(route, initial):
    report, ops = route([initial, "0"])
    assert ops == [
        "global_route",
        "detailed_route:0",
        "repair_antennas:1",
        "detailed_route:1",
    ]
    _check_result(report, 1, 5, 0)


def test_resumed_design_is_checked_before_its_first_repair(route):
    route(["1", "0"], cap=1)
    report, ops = route(["1", "0"], resume=1)
    assert ops == []
    _check_result(report, 1, 5, 0, first=1, resumed=True)

    report, ops = route(["1", "2", "0"], resume=1)
    assert ops == ["repair_antennas:2", "detailed_route:2"]
    _check_result(report, 2, 5, 0, first=1, resumed=True)

    report, ops = route(["0"] * 4, resume=2, cap=3, margin=90)
    assert ops == ["repair_antennas:3", "detailed_route:3"]
    _check_result(report, 3, 3, 0, first=2, resumed=True)
