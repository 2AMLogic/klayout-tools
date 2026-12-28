"""``request.utilization_search`` (issue #11291): request validation and the
pure gate / winner-selection functions of the density-frontier search over
``klt place-and-route``. The run itself is covered by
``test_place_and_route_search_run.py``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.place_and_route_search_fakes import (
    _setup,
    _stage_root,
    _stub_search_openroad,
)
from klayout_tools import place_and_route
from klayout_tools import place_and_route_search_gates as gates
from klayout_tools import place_and_route_search_request as search_request
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_search import TRIALS_DIRNAME
from test_place_and_route import _base_request, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


def _floorplan_request(**search) -> dict:
    return _base_request(utilization_search=search)


@pytest.mark.parametrize(
    ("search", "message"),
    [
        ({"min_pct": 0, "max_pct": 50, "step_pct": 5}, "0 < min_pct <= max_pct <= 100"),
        (
            {"min_pct": 60, "max_pct": 50, "step_pct": 5},
            "0 < min_pct <= max_pct <= 100",
        ),
        (
            {"min_pct": 10, "max_pct": 101, "step_pct": 5},
            "0 < min_pct <= max_pct <= 100",
        ),
        (
            {"min_pct": float("nan"), "max_pct": 50, "step_pct": 5},
            "min_pct must be a finite",
        ),
        (
            {"min_pct": 10, "max_pct": float("inf"), "step_pct": 5},
            "max_pct must be a finite",
        ),
        ({"min_pct": 10, "max_pct": 50}, "step_pct must be a finite"),
        ({"min_pct": 10, "max_pct": 50, "step_pct": 0}, "step_pct must be > 0"),
        ({"min_pct": 10, "max_pct": 50, "step_pct": -1}, "step_pct must be > 0"),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": float("nan")},
            "step_pct must be a finite",
        ),
        ({"min_pct": 10, "max_pct": 50, "step_pct": True}, "step_pct must be a finite"),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "tolerance_pct": 0},
            "tolerance_pct must be > 0",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "tolerance_pct": 6},
            "tolerance_pct must be <= step_pct",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "aspect_ratios": []},
            "aspect_ratios must be a non-empty",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "aspect_ratios": [0]},
            "aspect_ratios[0] must be > 0",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "aspect_ratios": [1, 1.0]},
            "more than once",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "max_trials": 0},
            "max_trials must be an integer >= 1",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "max_trials": 2.5},
            "max_trials must be an integer >= 1",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "gates": {"nope": 1}},
            "gates has unknown key",
        ),
        (
            {
                "min_pct": 10,
                "max_pct": 50,
                "step_pct": 5,
                "gates": {"min_setup_slack_ns": "0"},
            },
            "min_setup_slack_ns must be a finite",
        ),
        (
            {
                "min_pct": 10,
                "max_pct": 50,
                "step_pct": 5,
                "gates": {"max_route_drc_violations": -1},
            },
            "max_route_drc_violations must be >= 0",
        ),
        (
            {"min_pct": 10, "max_pct": 50, "step_pct": 5, "nope": 1},
            "has unknown key(s): nope",
        ),
    ],
)
def test_invalid_search_is_rejected_before_openroad(
    tmp_path, monkeypatch, search, message
):
    request_path = _setup(tmp_path, monkeypatch, search)
    launched: list = []
    monkeypatch.setattr(
        place_and_route.subprocess, "run", lambda cmd, **kw: launched.append(cmd)
    )

    with pytest.raises(PlaceAndRouteError, match=re.escape(message)):
        run_place_and_route(request_path)

    assert launched == []


def test_search_requires_utilization_floorplan_and_route(tmp_path, monkeypatch):
    explicit = {
        "method": "explicit",
        "die_area_um": [0, 0, 100, 100],
        "core_area_um": [0, 0, 90, 90],
        "site": "unithd",
    }
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 10, "max_pct": 50, "step_pct": 5},
        floorplan=explicit,
    )
    with pytest.raises(
        PlaceAndRouteError, match="requires request.floorplan.method 'utilization'"
    ):
        run_place_and_route(request_path)

    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 10, "max_pct": 50, "step_pct": 5},
        target_stage="cts",
    )
    with pytest.raises(PlaceAndRouteError, match="requires target_stage 'route'"):
        run_place_and_route(request_path)


def test_search_is_exclusive_with_rebuild_corners(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 10, "max_pct": 50, "step_pct": 5},
        pdk={"cell_library": "sky130_fd_sc_hd", "rebuild_corners": ["tt_025C_1v80"]},
    )
    with pytest.raises(PlaceAndRouteError, match="mutually exclusive"):
        run_place_and_route(request_path)


def test_search_defaults_and_grid():
    spec = search_request.validate_utilization_search(
        _floorplan_request(min_pct=35, max_pct=85, step_pct=2)
    )
    assert spec.tolerance_pct == 2
    assert spec.aspect_ratios == (1.0,)
    assert spec.max_trials is None
    assert spec.gates == search_request.DEFAULT_GATES
    assert search_request.grid_points(spec) == [35.0 + 2 * index for index in range(26)]

    clamped = search_request.validate_utilization_search(
        _floorplan_request(
            min_pct=90,
            max_pct=100,
            step_pct=3,
            aspect_ratios=[2.0],
            tolerance_pct=1,
            max_trials=4,
            gates={"min_setup_slack_ns": -0.5},
        )
    )
    assert clamped.aspect_ratios == (2.0,)
    assert clamped.gates["min_setup_slack_ns"] == -0.5
    assert clamped.gates["max_route_drc_violations"] == 0
    assert search_request.grid_points(clamped) == [90, 93, 96, 99, 100]
    assert search_request.trial_name(1, 37.5) == "ar1_u37.5"
    assert search_request.validate_utilization_search(_base_request()) is None


def test_request_without_search_keeps_the_single_run_contract(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, None)
    _stub_search_openroad(monkeypatch)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request.pop("utilization_search")
    request_path = _write_request(tmp_path / "request.json", request)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert "utilization_search" not in report
    assert not (_stage_root(tmp_path) / TRIALS_DIRNAME).exists()


# --------------------------------------------------------------------------- #
# Gates and selection (pure)
# --------------------------------------------------------------------------- #


def _report(**overrides) -> dict:
    return {
        "stage_reached": "route",
        "status": "ok",
        "timing_status": "constrained",
        "route_drc_violation_count": 0,
        "congestion": {"global_route": {"total_overflow": 0}},
        "worst_setup_slack_ns": 0.2,
        "worst_hold_slack_ns": 0.05,
        "max_transition_violation_count": 0,
        "max_capacitance_violation_count": 0,
        **overrides,
    }


def test_clean_report_passes_every_gate():
    verdict = gates.evaluate_gates(
        _report(), search_request.DEFAULT_GATES, failure=None
    )
    assert verdict == {
        "verdict": "pass",
        "failed_gates": [],
        "unavailable_measurements": [],
    }


@pytest.mark.parametrize(
    ("overrides", "gate"),
    [
        ({"status": "failed"}, "route_completed"),
        ({"stage_reached": "cts"}, "route_completed"),
        ({"timing_status": "unconstrained"}, "timing_constrained"),
        ({"timing_status": None}, "timing_constrained"),
        ({"route_drc_violation_count": 3}, "route_drc"),
        (
            {"congestion": {"global_route": {"total_overflow": 12}}},
            "global_route_overflow",
        ),
        ({"worst_setup_slack_ns": -0.01}, "setup_slack"),
        ({"worst_hold_slack_ns": -2.0}, "hold_slack"),
        ({"max_transition_violation_count": 1}, "max_transition"),
        ({"max_capacitance_violation_count": 9}, "max_capacitance"),
    ],
)
def test_each_gate_reads_its_own_field(overrides, gate):
    verdict = gates.evaluate_gates(
        _report(**overrides), search_request.DEFAULT_GATES, failure=None
    )
    assert verdict["verdict"] == "fail"
    assert verdict["failed_gates"] == [gate]
    assert verdict["unavailable_measurements"] == []


@pytest.mark.parametrize(
    ("overrides", "missing"),
    [
        ({"route_drc_violation_count": None}, "route_drc_violation_count"),
        ({"congestion": {"global_route": {"total_overflow": None}}}, "total_overflow"),
        ({"congestion": None}, "total_overflow"),
        ({"worst_setup_slack_ns": None}, "worst_setup_slack_ns"),
        ({"worst_hold_slack_ns": None}, "worst_hold_slack_ns"),
        ({"max_transition_violation_count": None}, "max_transition_violation_count"),
        ({"max_capacitance_violation_count": "0"}, "max_capacitance_violation_count"),
    ],
)
def test_missing_measurement_cannot_pass_its_gate(overrides, missing):
    verdict = gates.evaluate_gates(
        _report(**overrides), search_request.DEFAULT_GATES, failure=None
    )
    assert verdict["verdict"] == "fail"
    assert verdict["unavailable_measurements"] == [missing]


def test_relaxed_gate_limit_and_raised_failure():
    relaxed = gates.evaluate_gates(
        _report(worst_setup_slack_ns=-0.5, route_drc_violation_count=2),
        {
            **search_request.DEFAULT_GATES,
            "min_setup_slack_ns": -1.0,
            "max_route_drc_violations": 2,
        },
        failure=None,
    )
    assert relaxed["verdict"] == "pass"

    raised = gates.evaluate_gates(
        None, search_request.DEFAULT_GATES, failure="openroad route failed"
    )
    assert raised["verdict"] == "fail"
    assert raised["failed_gates"] == list(gates.GATE_ORDER)
    assert raised["unavailable_measurements"] == [
        "route_drc_violation_count",
        "total_overflow",
        "worst_setup_slack_ns",
        "worst_hold_slack_ns",
        "max_transition_violation_count",
        "max_capacitance_violation_count",
    ]
    assert gates.measurements(None) == dict.fromkeys(
        (*gates.MEASURED_KEYS, "global_route_overflow")
    )


def test_first_failed_gate_follows_the_documented_order():
    verdict = gates.evaluate_gates(
        _report(
            status="failed", worst_hold_slack_ns=-1.0, max_transition_violation_count=4
        ),
        search_request.DEFAULT_GATES,
        failure=None,
    )
    assert verdict["failed_gates"] == [
        "route_completed",
        "hold_slack",
        "max_transition",
    ]


def _trial(utilization, verdict="pass", core=100.0, die=200.0, aspect_index=0, **extra):
    return {
        "trial": f"ar{aspect_index}_u{utilization}",
        "aspect_index": aspect_index,
        "requested_utilization_pct": utilization,
        "core_area_um2": core,
        "die_area_um2": die,
        "verdict": verdict,
        "outcome": "evaluated",
        "failed_gates": [] if verdict == "pass" else ["route_completed"],
        "skip_reason": None,
        **extra,
    }


def test_winner_is_smallest_core_then_die_then_utilization_then_aspect():
    trials = [
        _trial(50, core=90.0, die=200.0),
        _trial(40, core=80.0, die=210.0),
        _trial(45, core=80.0, die=205.0),
        _trial(60, verdict="fail", core=10.0),
        _trial(70, core=None),
    ]
    assert gates.select_winner(trials)["requested_utilization_pct"] == 45

    tie = [
        _trial(50, core=80.0, die=200.0),
        _trial(40, core=80.0, die=200.0),
        _trial(40, core=80.0, die=200.0, aspect_index=1),
    ]
    assert gates.select_winner(tie)["aspect_index"] == 0
    assert gates.select_winner(tie)["requested_utilization_pct"] == 40
    assert gates.select_winner([_trial(50, verdict="fail")]) is None


def test_frontier_is_the_highest_observed_pass_and_next_denser_is_reported():
    grid = [30.0, 40.0, 50.0]
    trials = [_trial(30), _trial(40, verdict="fail"), _trial(50, verdict="fail")]
    assert gates.frontier(trials, 0)["requested_utilization_pct"] == 30
    assert gates.frontier(trials, 1) is None
    assert gates.next_denser_grid_point(trials, grid, 0, trials[0]) == {
        "requested_utilization_pct": 40.0,
        "status": "evaluated",
        "first_failed_gate": "route_completed",
        "skip_reason": None,
    }
    skipped = [
        _trial(30),
        _trial(40, verdict=None, outcome="skipped", skip_reason="budget_exhausted"),
    ]
    assert gates.next_denser_grid_point(skipped, grid, 0, skipped[0]) == {
        "requested_utilization_pct": 40.0,
        "status": "skipped",
        "first_failed_gate": None,
        "skip_reason": "budget_exhausted",
    }
    assert (
        gates.next_denser_grid_point(trials, grid, 0, _trial(50))["status"]
        == "out_of_bounds"
    )
    assert (
        gates.next_denser_grid_point([_trial(30)], grid, 0, _trial(30))["status"]
        == "not_evaluated"
    )
