"""Global routing capacity and clock layer controls across the request boundary."""

from __future__ import annotations

import json
import subprocess

import pytest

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

CLOCK = {"route_clock_layers": "met3-met5"}
CAPACITY = {"route_layer_adjustments": {"met1-met5": 0.2}}


@pytest.mark.parametrize(
    "settings,signal,adjustments",
    [
        ({}, "met1-met5", []),
        (CLOCK, "met1-met5 -clock met3-met5", []),
        (CAPACITY, "met1-met5", ["met1-met5 0.2"]),
        (CLOCK | CAPACITY, "met1-met5 -clock met3-met5", ["met1-met5 0.2"]),
        (
            {
                "library": {"route_layers": {"low": "met2", "high": "met5"}},
                "route_layer_adjustments": {"met2": 0, "met3-met4": 1},
                **CLOCK,
            },
            "met2-met5 -clock met3-met5",
            ["met2 0.0", "met3-met4 1.0"],
        ),
    ],
)
def test_route_layer_commands_precede_first_global_route(
    tmp_path, monkeypatch, settings, signal, adjustments
):
    path = _setup_success_env(tmp_path, monkeypatch, **settings)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(path)
    lines = _script_lines(_stage_script(path, "route"))
    commands = [f"set_routing_layers -signal {signal}"] + [
        f"set_global_routing_layer_adjustment {entry}" for entry in adjustments
    ]
    assert [
        line
        for line in lines
        if line.startswith(
            ("set_routing_layers ", "set_global_routing_layer_adjustment ")
        )
    ] == commands
    assert lines.index(commands[-1]) < lines.index("global_route -verbose")
    for field in ("route_clock_layers", "route_layer_adjustments"):
        assert report["applied"].get(field) == settings.get(field)


@pytest.mark.parametrize(
    "field,value",
    [
        ("route_clock_layers", value)
        for value in (
            None,
            True,
            "met1",
            "-met3",
            "met3-",
            "met2-met3-met4",
            "met5-met3",
            "met1-MET3",
            "met1-met6",
            "met1-met3\n",
            "met1-[exit]",
        )
    ]
    + [
        ("route_layer_adjustments", value)
        for value in (
            None,
            [],
            {"met1": True},
            {"met1": "0.2"},
            {"met1": float("nan")},
            {"met1": float("inf")},
            {"met1": -0.1},
            {"met1": 1.01},
            {"met1": 10**400},
            {"met3-met1": 0.2},
            {"met6": 0.2},
            {"*": 0.2},
            {"met3;exit": 0.2},
            {"met1-met3": 0.2, "met3": 0.1},
        )
    ],
)
def test_invalid_route_layer_settings_fail_preflight(
    tmp_path, monkeypatch, field, value
):
    path = _setup_success_env(tmp_path, monkeypatch, **{field: value})
    with pytest.raises(PlaceAndRouteError, match=rf"request\.{field}"):
        run_place_and_route(path)


@pytest.mark.parametrize(
    "clock,error",
    [("M2-M10", None), ("M10-M2", "range"), ("M2-VIA", "VIA"), ("M2-M3", "M3")],
)
def test_custom_tech_lef_uses_routing_layers_in_declaration_order(
    tmp_path, monkeypatch, clock, error
):
    path = _unknown_lib_request(
        tmp_path, monkeypatch, target_stage="floorplan", route_clock_layers=clock
    )
    tech = next((tmp_path / "install").rglob("*.tlef"))
    tech.write_text(
        "LAYER M2\n TYPE ROUTING ;\nEND M2\nLAYER VIA\n TYPE CUT ;\nEND VIA\n"
        "LAYER M10\n TYPE ROUTING ;\nEND M10\n"
    )
    _stub_openroad_success(monkeypatch)
    if error:
        with pytest.raises(PlaceAndRouteError, match=error):
            run_place_and_route(path)
    else:
        assert run_place_and_route(path)["applied"]["route_clock_layers"] == clock


def test_custom_stack_without_metadata_names_the_request_field(tmp_path, monkeypatch):
    path = _unknown_lib_request(
        tmp_path, monkeypatch, target_stage="floorplan", **CAPACITY
    )
    with pytest.raises(PlaceAndRouteError, match="route_layer_adjustments.*tech LEF"):
        run_place_and_route(path)


@_LIVE_ONLY
def test_live_route_layer_settings(tmp_path, monkeypatch):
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
        **CLOCK,
        **CAPACITY,
    )
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    report = run_place_and_route(str(path))
    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"

    # Read the engine's saved settings from the routed database. A successful
    # route alone would also pass if either command had silently been omitted.
    verify = tmp_path / "verify_layers.tcl"
    verify.write_text("""\
read_db .klt/place-and-route/top_route.odb
set tech [ord::get_db_tech]
set block [ord::get_db_block]
foreach {getter layer} {getMinLayerForClock met3 getMaxLayerForClock met5} {
  if {[$block $getter] != [[$tech findLayer $layer] getRoutingLevel]} {
    error "$getter does not match $layer"
  }
}
foreach layer {met1 met2 met3 met4 met5} {
  if {abs([[$tech findLayer $layer] getLayerAdjustment] - 0.2) > 1e-6} {
    error "unexpected capacity adjustment for $layer"
  }
}
""")
    subprocess.run(["openroad", "-exit", str(verify)], check=True, cwd=tmp_path)
