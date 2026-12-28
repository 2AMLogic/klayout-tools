"""Regressions for the ``request.utilization_search`` review of PR #11396
(issue #11291): evidence a winner needs, trial identity, termination,
isolation between runs, batch refusal and failure reporting.
"""

# ruff: noqa: F401, F811  (fixtures are imported from the sibling test modules)

from __future__ import annotations

import json
import re

import pytest

from _place_and_route_macro_lib_support import _one_arc_lib
from helpers import place_and_route_search_fakes as fakes
from helpers.place_and_route_macro_view_fakes import _stub_view_writers
from helpers.place_and_route_search_fakes import (
    _setup,
    _stage_root,
    _stub_search_openroad,
)
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_search_gates as gates
from klayout_tools import place_and_route_search_outputs as outputs
from klayout_tools import place_and_route_search_request as search_request
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.place_and_route_batch_async import run_place_and_route_async
from klayout_tools.place_and_route_search import REPORT_FILENAME, TRIALS_DIRNAME
from test_place_and_route import _make_pdk_install, _write, _write_macro_lef
from test_place_and_route_batch import fake
from test_place_and_route_batch_single import _single

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SEARCH = {"min_pct": 30, "max_pct": 50, "step_pct": 10}


def _wrap_openroad(monkeypatch, replace):
    """Layer ``replace(script, completed_factory)`` over the installed stub."""
    inner = place_and_route.subprocess.run

    def run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return inner(cmd, **kwargs)
        return replace(cmd[-1], lambda: inner(cmd, **kwargs))

    patch_openroad_run(monkeypatch, run)


def _published(root):
    return sorted(path.name for path in root.glob("gcd.*"))


def _corner(name, timing_status="constrained", **extra):
    return {
        "name": name,
        "timing_status": timing_status,
        "max_transition_violation_count": 0,
        "max_capacitance_violation_count": 0,
        **extra,
    }


def _report(*corners):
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
        "corners": list(corners),
    }


@pytest.mark.parametrize(
    ("bad_corner", "gate", "missing"),
    [
        (
            _corner("ss", "unconstrained"),
            "timing_constrained",
            "corners[ss].timing_status",
        ),
        (
            _corner("ss", max_transition_violation_count=None),
            "max_transition",
            "corners[ss].max_transition_violation_count",
        ),
    ],
)
def test_every_swept_corner_needs_evidence(bad_corner, gate, missing):
    verdict = gates.evaluate_gates(
        _report(_corner("tt"), bad_corner),
        search_request.DEFAULT_GATES,
        failure=None,
    )
    assert verdict["failed_gates"] == [gate]
    assert verdict["unavailable_measurements"] == [missing]


def test_missing_violation_sections_are_not_a_measured_zero(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    _stub_search_openroad(monkeypatch)

    def replace(script, run):
        completed = run()
        if "corner" in script:
            return fake_completed(returncode=0, stdout="")
        return completed

    _wrap_openroad(monkeypatch, replace)

    report = run_place_and_route(request_path)

    assert report["utilization_search"]["outcome"] == "no_winner"
    for trial in report["utilization_search"]["trials"]:
        assert trial["max_transition_violation_count"] is None
        assert trial["failed_gates"] == ["max_transition", "max_capacitance"]


def test_equal_area_tie_reports_a_passing_denser_neighbour(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path, monkeypatch, {"min_pct": 40, "max_pct": 41, "step_pct": 1}
    )
    _stub_search_openroad(monkeypatch)
    monkeypatch.setattr(
        fakes,
        "_areas",
        lambda *_: {"design__core__area": 100.0, "design__die__area": 200.0},
    )

    winner = run_place_and_route(request_path)["utilization_search"]["winner"]

    assert winner["requested_utilization_pct"] == 40.0
    assert winner["next_denser_grid_point"]["status"] == "evaluated"
    assert winner["next_denser_grid_point"]["first_failed_gate"] is None
    assert (_stage_root(tmp_path) / REPORT_FILENAME).is_file()


def test_close_utilizations_keep_distinct_trials(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {"min_pct": 40, "max_pct": 40.00001, "step_pct": 0.00001},
    )
    _stub_search_openroad(monkeypatch, setup_slack_at={40.00001: -0.75})

    search = run_place_and_route(request_path)["utilization_search"]

    assert [t["trial"] for t in search["trials"]] == ["ar0_u40", "ar0_u40.00001"]
    assert search["winner"]["trial"] == "ar0_u40"
    assert search["winner"]["worst_setup_slack_ns"] == 0.5


def test_refinement_stops_at_the_resolution(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        {
            "min_pct": 40,
            "max_pct": 40.000002,
            "step_pct": 0.000002,
            "tolerance_pct": 0.000001,
        },
    )
    _stub_search_openroad(monkeypatch, setup_slack_at={40.000002: -0.1})

    search = run_place_and_route(request_path)["utilization_search"]

    names = [trial["trial"] for trial in search["trials"]]
    assert names == ["ar0_u40", "ar0_u40.000001", "ar0_u40.000002"]


@pytest.mark.parametrize(
    ("search", "message"),
    [
        ({"min_pct": 40, "max_pct": 41, "step_pct": 1e-310}, "step_pct must be >="),
        (
            {"min_pct": 40, "max_pct": 41, "step_pct": 1, "tolerance_pct": 1e-12},
            "tolerance_pct must be >=",
        ),
        ({"min_pct": 1, "max_pct": 100, "step_pct": 0.000001}, "grid points"),
    ],
)
def test_unrepresentable_or_oversized_grids_are_refused(
    tmp_path, monkeypatch, search, message
):
    request_path = _setup(tmp_path, monkeypatch, {**search, "max_trials": 1})

    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request_path)


def test_a_new_run_inherits_nothing_from_the_previous_one(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    root = _stage_root(tmp_path)
    _stub_search_openroad(monkeypatch)
    run_place_and_route(request_path)
    assert _published(root) == ["gcd.def", "gcd.gds", "gcd.v"]

    # A routed trial rejected on slack: no winner, so no artifact survives
    # and the report carries no provenance for `--check` to match.
    slack = dict.fromkeys((30.0, 40.0, 50.0), -1.0)
    _stub_search_openroad(monkeypatch, setup_slack_at=slack)
    report = run_place_and_route(request_path)
    assert report["utilization_search"]["outcome"] == "no_winner"
    assert _published(root) == []
    assert "provenance" not in report
    path = _write(tmp_path / "report.json", json.dumps(report))
    assert check_place_and_route_report(path, request_path)["status"] == "drifted"

    # The old checkpoints are gone, so the failure names this run's stage.
    _stub_search_openroad(monkeypatch, place_fail_at=frozenset({30.0}))
    first = run_place_and_route(request_path)["utilization_search"]["trials"][0]
    assert first["failed_stage"] == "place"
    assert first["hard_stage_failure"] is True


def test_an_input_the_run_would_remove_is_refused(tmp_path, monkeypatch):
    netlist = tmp_path / ".klt" / "place-and-route" / "gcd.v"
    netlist.parent.mkdir(parents=True)
    netlist.write_text("// fake mapped netlist\n")
    request_path = _setup(
        tmp_path, monkeypatch, _SEARCH, netlist=".klt/place-and-route/gcd.v"
    )
    _stub_search_openroad(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match="would overwrite"):
        run_place_and_route(request_path)
    assert netlist.is_file()


def test_failed_publication_leaves_neither_artifacts_nor_report(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    _stub_search_openroad(monkeypatch)
    real_copy = outputs.shutil.copy2

    def copy(source, target):
        if str(target).endswith(".gds"):
            raise OSError("disk full")
        return real_copy(source, target)

    monkeypatch.setattr(outputs.shutil, "copy2", copy)

    with pytest.raises(PlaceAndRouteError, match="disk full"):
        run_place_and_route(request_path)
    assert _published(_stage_root(tmp_path)) == []
    assert not (_stage_root(tmp_path) / REPORT_FILENAME).exists()


def test_unknown_sweep_corner_is_a_request_error(tmp_path, monkeypatch):
    request_path = _setup(
        tmp_path,
        monkeypatch,
        _SEARCH,
        pdk={"cell_library": "sky130_fd_sc_hd", "sweep_corners": ["nope"]},
    )
    _stub_search_openroad(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match="unknown corner"):
        run_place_and_route(request_path)
    assert not (_stage_root(tmp_path) / TRIALS_DIRNAME).exists()


def test_a_delay_only_macro_lib_is_refused_before_anything_is_cleared(
    tmp_path, monkeypatch
):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    _stub_search_openroad(monkeypatch)
    run_place_and_route(request_path)

    _write_macro_lef(tmp_path / "m.lef")
    _one_arc_lib(tmp_path / "m.lib", ("cell_rise", "cell_fall"))
    macro = {
        "instance": "u1",
        "lef": "m.lef",
        "lib": {"default": "m.lib"},
        "x_um": 1,
        "y_um": 2,
    }
    _setup(tmp_path, monkeypatch, _SEARCH, macros=[macro])
    _stub_search_openroad(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match="rise_transition"):
        run_place_and_route(request_path)
    assert _published(_stage_root(tmp_path)) == ["gcd.def", "gcd.gds", "gcd.v"]


def test_the_winners_macro_views_are_published_and_check(tmp_path, monkeypatch):
    corners = ["ss_100C_1v60", "tt_025C_1v80"]
    request_path = _setup(
        tmp_path,
        monkeypatch,
        _SEARCH,
        macro_views=True,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": corners,
        },
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=corners[0])
    _stub_search_openroad(monkeypatch)
    _stub_view_writers(monkeypatch)
    root = _stage_root(tmp_path)

    report = run_place_and_route(request_path)

    for key, name in (("lef", "gcd.abstract.lef"), ("lib", "gcd.timing.lib")):
        assert report["macro_views"][key]["path"] == str(root / name)
    # Issue #11290: the winner's per-corner timing models are published too,
    # beside the trial directory they were written in.
    assert [
        (m["corner"], m["lib"]["path"]) for m in report["macro_views"]["timing_models"]
    ] == [(c, str(root / "gcd.timing_models" / f"gcd__{c}.lib")) for c in corners]
    assert all(
        (root / "gcd.timing_models" / f"gcd__{c}.lib").is_file() for c in corners
    )
    path = _write(tmp_path / "report.json", json.dumps(report))
    assert check_place_and_route_report(path, request_path)["status"] == "match"

    # A later search with no winner leaves no stale view behind.
    _stub_search_openroad(
        monkeypatch, setup_slack_at=dict.fromkeys((30.0, 40.0, 50.0), -1.0)
    )
    _stub_view_writers(monkeypatch)
    run_place_and_route(request_path)
    assert _published(root) == []
    assert not list(root.glob("gcd.timing_models/*.lib"))


def test_an_unlaunchable_engine_is_not_a_density_failure(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    _stub_search_openroad(monkeypatch)

    def replace(script, run):
        raise FileNotFoundError("openroad")

    _wrap_openroad(monkeypatch, replace)

    with pytest.raises(PlaceAndRouteError, match="could not launch openroad"):
        run_place_and_route(request_path)


def test_failed_global_route_keeps_its_measured_overflow(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    _stub_search_openroad(monkeypatch)

    def replace(script, run):
        if re.search(r"_route\.tcl$", script):
            return fake_completed(
                returncode=1,
                stdout=fakes._GRT_REPORT.format(overflow=7),
                stderr="[ERROR GRT-0116] congestion",
            )
        return run()

    _wrap_openroad(monkeypatch, replace)

    trial = run_place_and_route(request_path)["utilization_search"]["trials"][0]

    assert trial["global_route_overflow"] == 7
    assert "global_route_overflow" in trial["failed_gates"]
    assert "total_overflow" not in trial["unavailable_measurements"]


def test_pdn_core_fit_failure_cuts_the_scan(tmp_path, monkeypatch):
    request_path = _setup(tmp_path, monkeypatch, _SEARCH)
    _stub_search_openroad(monkeypatch)
    monkeypatch.setattr(
        place_and_route,
        "check_pdn_core_fit",
        lambda *, floorplan, **_: (
            "straps do not fit" if floorplan["utilization_pct"] >= 40 else None
        ),
    )

    search = run_place_and_route(request_path)["utilization_search"]

    assert [t["outcome"] for t in search["trials"]] == [
        "evaluated",
        "evaluated",
        "skipped",
    ]
    assert search["trials"][1]["failed_stage"] == "floorplan"
    assert search["trials"][1]["hard_stage_failure"] is True


def test_submit_only_refuses_a_search_before_launching(fake):
    request_path = _single(fake, utilization_search=_SEARCH)

    with pytest.raises(
        PlaceAndRouteError, match="not supported with the batch backend"
    ):
        run_place_and_route_async(request_path, backend="batch", submit_only=True)
    assert fake.launched == []
