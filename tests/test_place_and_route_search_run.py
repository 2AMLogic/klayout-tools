"""``request.utilization_search`` (issue #11291): the search run over a
stubbed OpenROAD -- trial order, the non-monotone recovery, hard-failure and
budget cutoffs, refinement, aspect ratios and the no-winner publication.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.place_and_route_search_fakes import (
    _setup,
    _stage_root,
    _stub_search_openroad,
)
from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools.cli import main
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_search import REPORT_FILENAME, TRIALS_DIRNAME

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
# The search run (stubbed OpenROAD)
# --------------------------------------------------------------------------- #


def test_search_reports_every_trial_and_publishes_the_winner(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 50, "step_pct": 5},
        outputs={"dir": "out"},
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({45.0, 50.0}))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    search = report["utilization_search"]
    assert search["outcome"] == "winner"
    assert search["grid"] == [30.0, 35.0, 40.0, 45.0, 50.0]
    assert search["trial_count"] == search["evaluated_trial_count"] == 5
    assert search["skipped_trial_count"] == 0
    assert [trial["requested_utilization_pct"] for trial in search["trials"]] == search[
        "grid"
    ]
    assert [trial["verdict"] for trial in search["trials"]] == [
        "pass",
        "pass",
        "pass",
        "fail",
        "fail",
    ]
    assert [trial["index"] for trial in search["trials"]] == [0, 1, 2, 3, 4]

    winner_trial = search["trials"][2]
    assert winner_trial["trial"] == "ar0_u40"
    assert winner_trial["aspect_ratio"] == 1.0
    assert winner_trial["requested_utilization_pct"] == 40.0
    assert winner_trial["core_area_um2"] < search["trials"][1]["core_area_um2"]
    assert winner_trial["worst_setup_slack_ns"] == 0.5
    assert winner_trial["global_route_overflow"] == 0
    assert winner_trial["failed_gates"] == []
    failed = search["trials"][3]
    assert failed["verdict"] == "fail"
    assert failed["failed_gates"][0] == "route_completed"
    assert "DRT-0199" in failed["failure_reason"]
    assert failed["core_area_um2"] is None

    winner = search["winner"]
    assert winner["trial"] == "ar0_u40"
    assert winner["at_bound"] is False
    # The winner carries its own measurements, not just a pointer to the trial.
    assert winner["core_area_um2"] == winner_trial["core_area_um2"]
    assert winner["die_area_um2"] == winner_trial["die_area_um2"]
    assert winner["utilization_pct"] == winner_trial["utilization_pct"]
    assert winner["next_denser_grid_point"] == {
        "requested_utilization_pct": 45.0,
        "status": "evaluated",
        "first_failed_gate": "route_completed",
        "skip_reason": None,
    }
    assert search["frontiers"] == [
        {
            "aspect_index": 0,
            "aspect_ratio": 1.0,
            "frontier": {
                "trial": "ar0_u40",
                "requested_utilization_pct": 40.0,
                "at_bound": False,
            },
            "passing_trial_count": 3,
            "evaluated_trial_count": 5,
            "skipped_trial_count": 0,
            "stopped": {
                "reason": "grid_exhausted",
                "at_trial": None,
                "failed_stage": None,
            },
        }
    ]

    # The winner's artifacts and the report resolve under the requested outputs.dir.
    out = tmp_path / "out"
    assert Path(report["def_path"]) == out / "gcd.def"
    assert Path(report["gds_path"]) == out / "gcd.gds"
    assert Path(report["verilog_path"]) == out / "gcd.v"
    for name in ("gcd.def", "gcd.gds", "gcd.v", REPORT_FILENAME):
        assert (out / name).is_file()
    assert Path(winner["trial_output_dir"]) == out / TRIALS_DIRNAME / "ar0_u40"
    # The top level is the winner's own single-run report.
    assert report["core_area_um2"] == winner_trial["core_area_um2"]
    assert report["stage_reached"] == "route"
    assert report["hdl_toplevel"] == "gcd"
    assert report["provenance"]["input"]["content_hash"].startswith("sha256:")
    assert (
        json.loads((out / REPORT_FILENAME).read_text(encoding="utf-8"))[
            "utilization_search"
        ]["winner"]
        == winner
    )


def test_search_recovers_from_a_failed_point_then_a_passing_neighbour(
    tmp_path, monkeypatch
):
    """A non-monotone response: 40 fails to route, 45 and 50 pass. The scan
    does not stop at 40 -- the frontier is the observed 50, at the bound."""
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 5}
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({40.0}))

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert [trial["verdict"] for trial in search["trials"]] == [
        "pass",
        "pass",
        "fail",
        "pass",
        "pass",
    ]
    assert search["winner"]["trial"] == "ar0_u50"
    assert search["winner"]["at_bound"] is True
    assert search["frontiers"][0]["frontier"] == {
        "trial": "ar0_u50",
        "requested_utilization_pct": 50.0,
        "at_bound": True,
    }
    assert search["winner"]["next_denser_grid_point"]["status"] == "out_of_bounds"
    assert any("reached max_pct=50" in warning for warning in report["warnings"])


@pytest.mark.parametrize("strict", [False, True])
def test_search_applies_the_lef_skip_policy(tmp_path, monkeypatch, capsys, strict):
    request = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 35, "step_pct": 5},
        fail_on_skipped_lef_rule=strict,
    )
    _stub_search_openroad(monkeypatch)
    inner = subprocess.run
    diagnostic = (
        '[INFO ODB-0388] unsupported LEF58_EOLENCLOSURE property for layer Via1 :"x"'
    )
    floorplans = []

    def disclose(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if cmd[-1].endswith("_floorplan.tcl"):
            floorplans.append(cmd[-1])
            completed.stdout = f"{diagnostic}\n{completed.stdout}"
        return completed

    patch_openroad_run(monkeypatch, disclose)

    assert main(["place-and-route", request, "--format", "json"]) == int(strict)
    captured = capsys.readouterr()
    if strict:
        assert captured.out == ""
        error = json.loads(captured.err)["error"]
        assert error["code"] == "lef_rule_skipped"
        assert error["stage"] == "floorplan"
        assert len(floorplans) == 1
    else:
        report = json.loads(captured.out)
        assert report["status"] == "ok_partial"
        assert report["utilization_search"]["winner"]["trial"] == "ar0_u35"
        assert report["lef_rule_coverage"]["skipped_rules"][0]["message"] == diagnostic


def test_hard_place_failure_cuts_the_scan_off_and_skips_the_rest(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 5}
    )
    invoked = _stub_search_openroad(monkeypatch, place_fail_at=frozenset({40.0}))

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    trials = search["trials"]
    assert [trial["outcome"] for trial in trials] == [
        "evaluated",
        "evaluated",
        "evaluated",
        "skipped",
        "skipped",
    ]
    assert [trial["verdict"] for trial in trials[:3]] == ["pass", "pass", "fail"]
    hard = trials[2]
    assert hard["failed_stage"] == "place"
    assert hard["hard_stage_failure"] is True
    assert hard["failure_reason"]
    assert "GPL-0100" in hard["failure_reason"]
    assert [(t["skip_reason"], t["output_dir"], t["verdict"]) for t in trials[3:]] == [
        ("hard_stage_failure", None, None),
        ("hard_stage_failure", None, None),
    ]
    assert trials[3]["core_area_um2"] is None
    # Nothing denser than the hard failure was ever launched.
    assert not any("u45" in stem or "u50" in stem for stem in invoked)
    assert search["winner"]["trial"] == "ar0_u35"
    assert search["frontiers"][0]["stopped"] == {
        "reason": "hard_stage_failure",
        "at_trial": "ar0_u40",
        "failed_stage": "place",
    }
    assert search["winner"]["next_denser_grid_point"] == {
        "requested_utilization_pct": 40.0,
        "status": "evaluated",
        "first_failed_gate": "route_completed",
        "skip_reason": None,
    }
    assert search["skipped_trial_count"] == 2


def test_budget_exhaustion_skips_the_remaining_points(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 50, "step_pct": 5, "max_trials": 2},
    )
    _stub_search_openroad(monkeypatch)

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert search["max_trials"] == 2
    assert search["evaluated_trial_count"] == 2
    assert search["skipped_trial_count"] == 3
    assert all(t["skip_reason"] == "budget_exhausted" for t in search["trials"][2:])
    assert search["winner"]["trial"] == "ar0_u35"
    assert search["winner"]["next_denser_grid_point"] == {
        "requested_utilization_pct": 40.0,
        "status": "skipped",
        "first_failed_gate": None,
        "skip_reason": "budget_exhausted",
    }
    assert search["frontiers"][0]["stopped"]["reason"] == "budget_exhausted"
    assert search["frontiers"][0]["stopped"]["at_trial"] == "ar0_u40"
    assert any("3 trial(s) were skipped" in warning for warning in report["warnings"])


@pytest.mark.parametrize(
    ("stub", "gate"),
    [
        ({"setup_slack_at": {40.0: -0.25, 50.0: -0.25}}, "setup_slack"),
        ({"overflow_at": {40.0: 7, 50.0: 7}}, "global_route_overflow"),
        ({"drc_at": {40.0: 2, 50.0: 2}}, "route_drc"),
    ],
)
def test_gate_failures_are_attributed_in_order(tmp_path, monkeypatch, stub, gate):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch, **stub)

    report = run_place_and_route(request_path)

    trials = report["utilization_search"]["trials"]
    assert trials[0]["verdict"] == "pass"
    assert trials[0]["failed_gates"] == []
    failed = trials[1]
    assert failed["verdict"] == "fail"
    assert failed["failed_gates"] == [gate]
    assert failed["unavailable_measurements"] == []
    assert failed["failure_reason"] is None
    assert failed["outcome"] == "evaluated"
    assert report["utilization_search"]["winner"]["trial"] == "ar0_u30"
    assert (
        report["utilization_search"]["winner"]["next_denser_grid_point"][
            "first_failed_gate"
        ]
        == gate
    )


def test_missing_corner_sweep_measurements_fail_every_trial(tmp_path, monkeypatch):
    """No corner-sweep slack at all: every trial reports null setup and hold
    slack, which cannot pass those gates -- an unconstrained sweep never
    qualifies, whatever else the report says."""
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 30, "max_pct": 50, "step_pct": 10}
    )
    _stub_search_openroad(monkeypatch, sweep_metrics={})

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert search["outcome"] == "no_winner"
    for trial in search["trials"]:
        assert trial["route_drc_violation_count"] == 0
        assert trial["verdict"] == "fail"
        # A swept corner with no slack at all is also no timing evidence.
        assert trial["failed_gates"] == [
            "timing_constrained",
            "setup_slack",
            "hold_slack",
        ]
        assert trial["unavailable_measurements"] == [
            "corners[tt_025C_1v80].timing_status",
            "worst_setup_slack_ns",
            "worst_hold_slack_ns",
        ]


def test_unconstrained_timing_cannot_qualify(tmp_path, monkeypatch):
    """A clockless request: the corner sweep reports OpenSTA's unconstrained
    sentinel, `timing_status` reads "unconstrained", and no trial passes --
    even though the sentinel slack is numerically huge."""
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 40, "step_pct": 10},
        constraints=None,
    )
    _stub_search_openroad(
        monkeypatch,
        sweep_metrics={
            "timing__setup__ws": 1e39,
            "timing__hold__ws": 1e39,
            "timing__setup__tns": 0.0,
            "timing__hold__tns": 0.0,
        },
    )

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert report["status"] == "failed"
    assert search["outcome"] == "no_winner"
    for trial in search["trials"]:
        assert trial["timing_status"] == "unconstrained"
        assert trial["failed_gates"] == ["timing_constrained"]
    assert search["winner"] is None
    assert search["frontiers"][0]["frontier"] is None


def test_no_winner_publishes_no_candidate_artifacts(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 50, "step_pct": 10},
        outputs={"dir": "out"},
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({30.0, 40.0, 50.0}))

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert report["status"] == "failed"
    assert report["stage_reached"] is None
    assert report["def_path"] is None
    assert report["gds_path"] is None
    assert report["verilog_path"] is None
    assert search["outcome"] == "no_winner"
    assert search["winner"] is None
    assert search["evaluated_trial_count"] == 3
    out = tmp_path / "out"
    assert not any((out / f"gcd.{suffix}").exists() for suffix in ("def", "gds", "v"))
    assert (out / REPORT_FILENAME).is_file()
    assert sorted(path.name for path in (out / TRIALS_DIRNAME).iterdir()) == [
        "ar0_u30",
        "ar0_u40",
        "ar0_u50",
    ]
    assert any(
        "no candidate passed every gate" in warning for warning in report["warnings"]
    )
    # A report with no `status` would be refused; this one carries `failed`.
    assert (
        json.loads((out / REPORT_FILENAME).read_text(encoding="utf-8"))["status"]
        == "failed"
    )


def test_aspect_ratios_are_searched_in_request_order_and_winner_is_smallest_core(
    tmp_path, monkeypatch
):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 40, "step_pct": 10, "aspect_ratios": [1.0, 2.0]},
    )
    _stub_search_openroad(monkeypatch)

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert [
        (t["aspect_index"], t["aspect_ratio"], t["requested_utilization_pct"])
        for t in search["trials"]
    ] == [
        (0, 1.0, 30.0),
        (0, 1.0, 40.0),
        (1, 2.0, 30.0),
        (1, 2.0, 40.0),
    ]
    assert [t["trial"] for t in search["trials"]] == [
        "ar0_u30",
        "ar0_u40",
        "ar1_u30",
        "ar1_u40",
    ]
    # The stub halves the core for the second aspect ratio: it wins on area.
    assert search["winner"]["trial"] == "ar1_u40"
    assert search["winner"]["aspect_ratio"] == 2.0
    assert search["winner"]["at_bound"] is True
    assert [f["frontier"]["trial"] for f in search["frontiers"]] == [
        "ar0_u40",
        "ar1_u40",
    ]
    assert search["frontiers"][1]["aspect_ratio"] == 2.0
    assert report["def_path"] == str(_stage_root(tmp_path) / "gcd.def")


def test_tolerance_refines_the_cliff_by_bisection(tmp_path, monkeypatch):
    """Grid 30/40/50 at step 10, tolerance 2.5: 30 passes, 40 and 50 fail, so
    the cliff is bisected inside (30, 40) -- 35 passes, 37.5 fails, and the
    bracket (35, 37.5) is within tolerance. Probes are recorded in order."""
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 30, "max_pct": 50, "step_pct": 10, "tolerance_pct": 2.5},
    )
    _stub_search_openroad(monkeypatch, route_fail_at=frozenset({37.5, 40.0, 50.0}))

    report = run_place_and_route(request_path)

    search = report["utilization_search"]
    assert [
        (t["requested_utilization_pct"], t["verdict"]) for t in search["trials"]
    ] == [
        (30.0, "pass"),
        (35.0, "pass"),
        (37.5, "fail"),
        (40.0, "fail"),
        (50.0, "fail"),
    ]
    assert search["evaluated_trial_count"] == 5
    assert search["winner"]["trial"] == "ar0_u35"
    assert search["frontiers"][0]["frontier"]["requested_utilization_pct"] == 35.0
    # The next denser *grid* point is still 40, with its first failed gate.
    assert search["winner"]["next_denser_grid_point"] == {
        "requested_utilization_pct": 40.0,
        "status": "evaluated",
        "first_failed_gate": "route_completed",
        "skip_reason": None,
    }
