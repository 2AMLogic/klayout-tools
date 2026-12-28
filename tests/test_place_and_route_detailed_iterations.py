"""Bounded detailed-route iterations across the request boundary (#11677).

``request.route_detailed_iterations`` and ``request.route_disable_via_gen``
reach every ``detailed_route`` call the flow emits -- the initial pass, each
antenna-repair reroute and the ``--eco`` route -- as ``-droute_end_iter`` and
``-disable_via_gen``. Omitted, the generated Tcl is unchanged. The real-engine
tier is the ``_LIVE_ONLY`` tests at the end.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_detailed_route import DetailedRouteSettings
from test_place_and_route import (
    _base_request,
    _script_lines,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_post_route_sta import _LIVE_ONLY
from test_sta_multicycle_run import _feedback_netlist

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

PLAIN = re.compile(r"detailed_route -output_drc \S+ -output_maze \S+ -or_seed 1")
SET = {"route_detailed_iterations": 4, "route_disable_via_gen": True}
SET_FLAGS = "-droute_end_iter 4 -disable_via_gen"
APPLIED_KEYS = ("route_detailed_iterations", "route_disable_via_gen")
OMITTED = {"route_detailed_iterations": None, "route_disable_via_gen": False}


def _route_calls(lines: list[str]) -> list[list[str]]:
    """Every ``detailed_route`` call in a generated script, tokenized."""
    return [shlex.split(line) for line in lines if line.startswith("detailed_route ")]


def _route(request_path: str, monkeypatch) -> tuple[dict, list[list[str]]]:
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    script = _stage_script(request_path, "route")
    return report, _route_calls(_script_lines(script))


def _refuse_launch(cmd, **kwargs):
    raise AssertionError(f"OpenROAD launched for a rejected request: {cmd}")


def _applied(report: dict) -> dict:
    return {key: report["applied"][key] for key in APPLIED_KEYS}


def test_an_empty_setting_adds_nothing():
    """The unit the script composes: no flag for an omitted or false setting."""
    assert DetailedRouteSettings().tcl_flags() == ""
    assert DetailedRouteSettings(iterations=0).tcl_flags() == " -droute_end_iter 0"
    assert DetailedRouteSettings(disable_via_gen=True).tcl_flags() == (
        " -disable_via_gen"
    )
    assert DetailedRouteSettings(4, True).tcl_flags() == f" {SET_FLAGS}"
    assert DetailedRouteSettings().applied_fields() == OMITTED


@pytest.mark.parametrize("repairs", [0, 1, 2])
def test_omitted_fields_leave_every_pass_unchanged(tmp_path, monkeypatch, repairs):
    """Both fields omitted: each pass's `detailed_route` line is the
    pre-#11677 one, and `applied` states that nothing was set."""
    path = _setup_success_env(
        tmp_path, monkeypatch, max_antenna_repair_iterations=repairs
    )
    report, calls = _route(path, monkeypatch)
    assert len(calls) == repairs + 1
    for call in calls:
        assert PLAIN.fullmatch(" ".join(call))
    assert _applied(report) == OMITTED


@pytest.mark.parametrize("repairs", [0, 1, 2])
@pytest.mark.parametrize(
    "fields,flags",
    [
        (SET, SET_FLAGS),
        ({"route_detailed_iterations": 0}, "-droute_end_iter 0"),
        ({"route_detailed_iterations": 64}, "-droute_end_iter 64"),
        ({"route_detailed_iterations": None}, ""),
        ({"route_disable_via_gen": True}, "-disable_via_gen"),
        ({"route_disable_via_gen": False}, ""),
        ({"route_disable_via_gen": None}, ""),
        (
            SET | {"route_pin_access": {"min_access_points": 2}},
            f"-min_access_points 2 {SET_FLAGS}",
        ),
    ],
)
def test_set_fields_reach_the_initial_and_every_reroute_pass(
    tmp_path, monkeypatch, repairs, fields, flags
):
    """The initial pass and each antenna reroute carry the same arguments,
    after the seed (and after any pin-access flag) so the report paths keep
    their positions; each pass still owns its own report. `applied` echoes
    the request, `None` and `False` included."""
    path = _setup_success_env(
        tmp_path, monkeypatch, max_antenna_repair_iterations=repairs, **fields
    )
    report, calls = _route(path, monkeypatch)
    assert len(calls) == repairs + 1
    for call in calls:
        assert call[1:7:2] == ["-output_drc", "-output_maze", "-or_seed"]
        assert call[6] == "1"
        assert " ".join(call[7:]) == flags
    assert len({call[2] for call in calls}) == repairs + 1
    assert Path(calls[-1][2]).name == "gcd_route_drc.rpt"
    assert _applied(report) == {
        "route_detailed_iterations": fields.get("route_detailed_iterations"),
        "route_disable_via_gen": fields.get("route_disable_via_gen") is True,
    }


_ITERATIONS = r"request\.route_detailed_iterations"
_NOT_AN_INTEGER = f"{_ITERATIONS} must be an integer"
_OUT_OF_RANGE = f"{_ITERATIONS} must be between 0 and 64"
_NOT_A_BOOLEAN = r"request\.route_disable_via_gen must be a boolean"
MALFORMED = [
    *[
        ({"route_detailed_iterations": value}, _NOT_AN_INTEGER)
        for value in ("4", 1.5, 4.0, True, False, [], {})
    ],
    *[
        ({"route_detailed_iterations": value}, _OUT_OF_RANGE)
        for value in (-1, 65, 2**31)
    ],
    *[
        ({"route_disable_via_gen": value}, _NOT_A_BOOLEAN)
        for value in ("yes", "false", 0, 1, [], {})
    ],
]


@pytest.mark.parametrize("fields,message", MALFORMED)
def test_malformed_values_fail_before_openroad_runs(
    tmp_path, monkeypatch, fields, message
):
    """A wrong type (a boolean is not an iteration count) or an out-of-range
    value is a request error naming the field, raised before any OpenROAD
    process is launched."""
    path = _setup_success_env(tmp_path, monkeypatch, **fields)
    patch_openroad_run(monkeypatch, _refuse_launch)
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(path)


def _eco_fields(tmp_path: Path, monkeypatch, **fields):
    """The validated ``--eco`` request fields over a request carrying
    ``fields``."""
    from klayout_tools.place_and_route_eco_request import resolve_fields

    path = _setup_success_env(tmp_path, monkeypatch, hdl_toplevel="top", **fields)
    request = json.loads(Path(path).read_text(encoding="utf-8"))
    return resolve_fields(
        request, str(tmp_path), pdk_variant=None, pdk_root=str(tmp_path / "install")
    )


@pytest.mark.parametrize(
    "fields,flags",
    [
        ({}, ""),
        ({"route_detailed_iterations": 1}, "-droute_end_iter 1"),
        (SET | {"route_pin_access": {"no_pin_access": False}}, SET_FLAGS),
    ],
)
def test_eco_route_carries_the_fields(tmp_path, monkeypatch, fields, flags):
    """The `--eco` repair's one `detailed_route` gets the same arguments."""
    from klayout_tools.place_and_route_eco_edits import parse_eco_request
    from klayout_tools.place_and_route_eco_request import build_session, resolve_liberty
    from klayout_tools.place_and_route_eco_script import repair_script_lines

    (tmp_path / "top_route.odb").write_bytes(b"odb")
    eco = parse_eco_request(
        {
            "odb": "top_route.odb",
            "edits": [{"op": "resize", "instance": "a", "cell": "c"}],
        },
        str(tmp_path),
    )
    resolved = _eco_fields(tmp_path, monkeypatch, **fields)
    liberty, corner, pdk = resolve_liberty(
        resolved, pdk_variant=None, pdk_root=str(tmp_path / "install")
    )
    session = build_session(
        eco,
        resolved,
        liberty_path=liberty,
        corner=corner,
        pdk_info=pdk,
        tech_lef="tech.lef",
        cell_lef="cell.lef",
        output_dir=str(tmp_path / "artifacts"),
    )
    (call,) = _route_calls(repair_script_lines(session))
    assert call[1:7:2] == ["-output_drc", "-output_maze", "-or_seed"]
    assert call[2].endswith("top_eco_route_drc.rpt")
    assert call[6] == "1"
    assert " ".join(call[7:]) == flags


def test_eco_request_rejects_a_malformed_value(tmp_path, monkeypatch):
    with pytest.raises(PlaceAndRouteError, match=_OUT_OF_RANGE):
        _eco_fields(tmp_path, monkeypatch, route_detailed_iterations=65)
    with pytest.raises(PlaceAndRouteError, match=_NOT_A_BOOLEAN):
        _eco_fields(tmp_path, monkeypatch, route_disable_via_gen="yes")


def _live_request(tmp_path: Path, **extra) -> str:
    (tmp_path / "top.v").write_text(_feedback_netlist(stages=12))
    request = _base_request(
        netlist="top.v",
        hdl_toplevel="top",
        pdk={"cell_library": "sky130_fd_sc_hd", "sweep_corners": ["tt_025C_1v80"]},
        constraints={"clock_port": "clk", "clock_period_ns": 20},
        floorplan={
            "method": "explicit",
            "site": "unithd",
            "die_area_um": [0, 0, 100, 100],
            "core_area_um": [5, 5, 95, 95],
        },
        max_antenna_repair_iterations=0,
        **extra,
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


@_LIVE_ONLY
def test_live_bounded_route_reports_its_residual_violations(tmp_path, monkeypatch):
    """A real route bounded to the initial pass leaves the 12-stage fixture's
    first-pass violations in place and reports them -- `status: "ok"`, a
    non-null `route_drc_violation_count`, `converged: false` -- instead of
    failing. Measured 2026-12-28 on OpenROAD `26Q3-1510-g6cb3f2b704`, sky130A:
    `[3]` bounded, `[3, 0]` for the unbounded control."""
    monkeypatch.setenv("PDK", "sky130A")
    path = _live_request(tmp_path, route_detailed_iterations=0)
    report = run_place_and_route(path)
    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert _applied(report) == {"route_detailed_iterations": 0} | {
        "route_disable_via_gen": False
    }
    detailed = report["congestion"]["detailed_route"]
    assert detailed["iteration_count"] == 1
    assert detailed["drc_violations_per_iteration"][0] > 0
    assert detailed["converged"] is False
    remaining = detailed["drc_violations_per_iteration"][0]
    assert report["route_drc_violation_count"] == remaining
    (call,) = _route_calls(_script_lines(_stage_script(path, "route", "top")))
    assert " ".join(call[7:]) == "-droute_end_iter 0"


@_LIVE_ONLY
def test_live_engine_accepts_both_flags(tmp_path, monkeypatch):
    """The engine accepts the generated arguments: a route with both flags
    set completes, the iteration count honours the bound, and the transcript
    carries neither the wrapper's clamp (`DRT 518`) nor its argument error
    (`STA-0574`)."""
    monkeypatch.setenv("PDK", "sky130A")
    path = _live_request(tmp_path, **SET)
    report = run_place_and_route(path)
    assert report["status"] == "ok"
    assert report["congestion"]["detailed_route"]["iteration_count"] <= 5
    (call,) = _route_calls(_script_lines(_stage_script(path, "route", "top")))
    assert " ".join(call[7:]) == SET_FLAGS
    (route,) = [
        log
        for log in report["engine_logs"]
        if log["script_name"] == "pnr_top_route.tcl"
    ]
    transcript = (
        Path(_stage_script(path, "route", "top")).parent
        / "openroad-logs"
        / route["invocation_id"]
        / "stdout.log"
    ).read_text()
    assert "DRT-0199" in transcript
    assert not re.search(r"DRT-0518|STA-0574|STA-0564", transcript)
