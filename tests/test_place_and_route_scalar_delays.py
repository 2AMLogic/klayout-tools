"""Scalar I/O delays in place-and-route reports (issue #12512)."""

import pytest

from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_rerun import (
    canonicalize_place_and_route_report_for_rerun_diff,
)
from test_place_and_route import (
    _make_pdk_install,
    _setup_success_env,
    _stub_openroad_success,
)
from test_place_and_route_io_delays import _run, _setup

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

PORT_CLOCK = {"clock_port": "clk", "clock_period_ns": 10}
DELAYS = {"input_delay_ns": 0.25, "output_delay_ns": 0.5}


@pytest.mark.parametrize(
    ("clock", "given", "omitted"),
    [
        (PORT_CLOCK, "input_delay_ns", "output_delay_ns"),
        ({"clock_period_ns": 10}, "output_delay_ns", "input_delay_ns"),
    ],
)
def test_rerun_detects_a_change_to_an_explicit_zero_delay(
    tmp_path, monkeypatch, clock, given, omitted
):
    report = _run(tmp_path, monkeypatch, {**clock, given: 0})
    assert report["schema_version"] == 1
    assert isinstance(report[given], float)
    assert report[given] == 0.0
    assert omitted not in report

    # Identical stubbed metrics make the edited delay the only difference.
    edited = _run(tmp_path, monkeypatch, {**clock, given: 3.5})
    before = canonicalize_place_and_route_report_for_rerun_diff(report)
    after = canonicalize_place_and_route_report_for_rerun_diff(edited)
    assert before != after
    assert {**before, given: 3.5} == after


def test_resumed_stages_keep_the_scalar_delays(tmp_path, monkeypatch):
    request = _setup(tmp_path, monkeypatch, {**PORT_CLOCK, **DELAYS})
    run_place_and_route(request)
    resumed = run_place_and_route(request, resume=True)
    assert "route" in resumed["resume"]["resumed_stages"]
    assert {key: resumed[key] for key in DELAYS} == DELAYS


def test_each_rebuilt_corner_reports_the_scalar_delays(tmp_path, monkeypatch):
    corners = ["tt_025C_1v80", "ss_100C_1v60"]
    request = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        constraints={**PORT_CLOCK, **DELAYS},
        pdk={"cell_library": "sky130_fd_sc_hd", "rebuild_corners": corners},
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=corners[1])
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request)
    assert report["status"] == "ok"
    assert [run["corner"] for run in report["corner_runs"]] == corners
    for run in report["corner_runs"]:
        assert {key: run[key] for key in DELAYS} == DELAYS
