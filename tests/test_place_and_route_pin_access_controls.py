"""Opt-in ``request.route_pin_access`` across the request boundary (#10349)."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import (
    _base_request,
    _script_lines,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_library import _unknown_lib_request
from test_post_route_sta import _LIVE_ONLY
from test_sta_multicycle_run import _feedback_netlist

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ALL = {
    "via_access_layer": "met2",
    "via_in_pin_bottom_layer": "met1",
    "via_in_pin_top_layer": "met3",
    "min_access_points": 4,
    "no_pin_access": True,
}
ALL_FLAGS = (
    "-via_access_layer met2 -via_in_pin_bottom_layer met1 "
    "-via_in_pin_top_layer met3 -min_access_points 4 -no_pin_access"
)
PLAIN = re.compile(r"detailed_route -output_drc \S+ -output_maze \S+ -or_seed 1")


def _route(request_path: str, monkeypatch) -> list[str]:
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    run_place_and_route(request_path)
    return [
        line
        for line in _script_lines(_stage_script(request_path, "route"))
        if line.startswith("detailed_route ")
    ]


def _refuse_launch(cmd, **kwargs):
    raise AssertionError(f"OpenROAD launched for a rejected request: {cmd}")


@pytest.mark.parametrize("repairs", [0, 1, 2])
def test_omitted_block_emits_the_unchanged_detailed_route_lines(
    tmp_path, monkeypatch, repairs
):
    """An omitted block leaves every pass's `detailed_route` line as it was."""
    path = _setup_success_env(
        tmp_path, monkeypatch, max_antenna_repair_iterations=repairs
    )
    lines = _route(path, monkeypatch)
    assert len(lines) == repairs + 1
    for line in lines:
        assert PLAIN.fullmatch(line)


@pytest.mark.parametrize("repairs", [0, 1, 2])
@pytest.mark.parametrize(
    "block,flags",
    [
        (ALL, ALL_FLAGS),
        ({"via_access_layer": "li1"}, "-via_access_layer li1"),
        ({"min_access_points": 1}, "-min_access_points 1"),
        ({"min_access_points": 2147483647}, "-min_access_points 2147483647"),
        ({"no_pin_access": False}, ""),
        ({}, ""),
        (
            {
                "via_access_layer": None,
                "min_access_points": None,
                "no_pin_access": None,
            },
            "",
        ),
    ],
)
def test_set_options_reach_the_initial_and_every_reroute_pass(
    tmp_path, monkeypatch, repairs, block, flags
):
    """The initial pass and each antenna reroute carry the same arguments,
    appended after the seed so the report paths keep their positions, and
    each pass still owns its own report. `false` and `null` are bare
    switches that add nothing."""
    path = _setup_success_env(
        tmp_path,
        monkeypatch,
        max_antenna_repair_iterations=repairs,
        route_pin_access=block,
    )
    calls = [shlex.split(line) for line in _route(path, monkeypatch)]
    assert len(calls) == repairs + 1
    for call in calls:
        assert call[1:7:2] == ["-output_drc", "-output_maze", "-or_seed"]
        assert call[6] == "1"
        assert " ".join(call[7:]) == flags
    assert len({call[2] for call in calls}) == repairs + 1
    assert Path(calls[-1][2]).name == "gcd_route_drc.rpt"


_LAYER_NAME = r"request\.route_pin_access\.via_access_layer must be a layer name"
_NOT_A_NUMBER = (
    r"request\.route_pin_access\.min_access_points must be an integer "
    r"in 1\.\.2147483647"
)
_NOT_A_BOOLEAN = r"request\.route_pin_access\.no_pin_access must be a boolean"
_STACK = r"\(bottom to top: li1, met1, met2, met3, met4, met5\)"
MALFORMED = [
    ("met2", r"request\.route_pin_access must be a JSON object"),
    ([], r"request\.route_pin_access must be a JSON object"),
    ({"no_pin_acces": True}, r"unknown key\(s\): no_pin_acces"),
    *[
        ({"via_access_layer": value}, _LAYER_NAME)
        for value in (2, "", "met1-met3", "met2;exit", "met2\n", "met 2")
    ],
    *[
        (
            {"via_in_pin_bottom_layer": "met1"} | top,
            "via_in_pin_bottom_layer and via_in_pin_top_layer must be given together",
        )
        for top in ({}, {"via_in_pin_top_layer": None})
    ],
    (
        {"via_in_pin_top_layer": "met2"},
        "via_in_pin_bottom_layer and via_in_pin_top_layer must be given together",
    ),
    (
        {"via_in_pin_bottom_layer": "met3", "via_in_pin_top_layer": "met1"},
        "reversed via-in-pin layer range 'met3-met1'",
    ),
    (
        {"via_access_layer": "met9"},
        r"request\.route_pin_access\.via_access_layer: unknown routing layer 'met9' "
        + _STACK,
    ),
    (
        {"via_in_pin_bottom_layer": "met1", "via_in_pin_top_layer": "via1"},
        r"request\.route_pin_access\.via_in_pin_top_layer: unknown routing layer "
        r"'via1'",
    ),
    *[
        ({"min_access_points": value}, _NOT_A_NUMBER)
        for value in (-1, 0, 2147483648, 10**12, 1.5, "3", True)
    ],
    *[({"no_pin_access": value}, _NOT_A_BOOLEAN) for value in ("yes", 0, 1)],
]


@pytest.mark.parametrize("block,message", MALFORMED)
def test_malformed_values_fail_before_openroad_runs(
    tmp_path, monkeypatch, block, message
):
    """Each malformed value is a field-specific request error, raised
    before any OpenROAD process is launched."""
    path = _setup_success_env(tmp_path, monkeypatch, route_pin_access=block)
    patch_openroad_run(monkeypatch, _refuse_launch)
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(path)


@pytest.mark.parametrize("layer,error", [("M10", None), ("VIA", "VIA"), ("M3", "M3")])
def test_custom_tech_lef_checks_routing_layers_in_the_stack(
    tmp_path, monkeypatch, layer, error
):
    """A library outside the reference table is checked against its own tech
    LEF: a declared routing layer passes, a cut layer and an undeclared name
    do not."""
    path = _unknown_lib_request(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        route_pin_access={"via_access_layer": layer},
    )
    tech = next((tmp_path / "install").rglob("*.tlef"))
    tech.write_text(
        "LAYER M2\n TYPE ROUTING ;\nEND M2\nLAYER VIA\n TYPE CUT ;\nEND VIA\n"
        "LAYER M10\n TYPE ROUTING ;\nEND M10\n"
    )
    _stub_openroad_success(monkeypatch)
    if error:
        with pytest.raises(
            PlaceAndRouteError,
            match=rf"request\.route_pin_access\.via_access_layer: unknown routing "
            rf"layer '{error}' \(bottom to top: M2, M10\)",
        ):
            run_place_and_route(path)
    else:
        assert run_place_and_route(path)["status"] == "ok"


@_LIVE_ONLY
def test_live_pin_access_flags_are_accepted(tmp_path, monkeypatch):
    """A real route accepts the generated arguments and resolves every named
    layer: OpenROAD only warns (DRT-0606/0607/0609) about a layer it cannot
    find, so a transcript without those warnings is the evidence."""
    monkeypatch.setenv("PDK", "sky130A")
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
        route_pin_access={
            "via_access_layer": "li1",
            "via_in_pin_bottom_layer": "li1",
            "via_in_pin_top_layer": "met1",
            "min_access_points": 1,
        },
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    report = run_place_and_route(str(path))
    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    flags = (
        "-via_access_layer li1 -via_in_pin_bottom_layer li1 "
        "-via_in_pin_top_layer met1 -min_access_points 1"
    )
    calls = [
        shlex.split(line)
        for line in _script_lines(_stage_script(str(path), "route", "top"))
        if line.startswith("detailed_route ")
    ]
    assert calls
    for call in calls:
        assert " ".join(call[7:]) == flags
    logs = report["engine_logs"]
    route_script = _stage_script(str(path), "route", "top")
    (route,) = [log for log in logs if log["script_name"] == "pnr_top_route.tcl"]
    transcript = (
        Path(route_script).parent
        / "openroad-logs"
        / route["invocation_id"]
        / "stdout.log"
    ).read_text()
    assert "DRT-0166" in transcript
    assert not re.search(r"DRT-060[679]", transcript)
