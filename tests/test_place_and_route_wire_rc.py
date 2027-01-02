"""SG13G2 default wire RC (issue #12167): the PDK fit each parasitic estimate
reads, what ``request.library.wire_rc`` overrides, and how the response names
the model behind each estimate. The checks are the RC settings the generated
sessions hand OpenROAD, against a stubbed engine."""

from __future__ import annotations

import glob
import gzip
import json
import os
from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.place_and_route_clock import ClockConstraints
from klayout_tools.place_and_route_eco import run_eco
from klayout_tools.place_and_route_eco_request import _wire_rc
from klayout_tools.place_and_route_macro_models import _script_lines as _model_lines
from klayout_tools.place_and_route_request import _validate_library
from klayout_tools.place_and_route_sta import _spef_sta_script_lines
from klayout_tools.place_and_route_wire_rc import (
    _layer_rc_lines,
    _liberty_units,
    applied_wire_rc,
)
from test_place_and_route import (
    _script_lines,
    _setup_sg13g2_success_env,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_eco import _document
from test_place_and_route_eco_run import _stub_engine

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# IHP-Open-PDK v0.3.0 `ihp-sg13g2/libs.tech/librelane/config.tcl`,
# `LAYERS_RC`/`VIAS_R`, as physical values: ohm and F, per um and per cut.
_LAYERS = {
    "Metal1": ("8.54576", "1e-22"),
    "Metal2": ("2.53519", "1.69121e-16"),
    "Metal3": ("1.54329", "1.82832e-16"),
    "Metal4": ("0.631424", "1.66454e-16"),
    "Metal5": ("0.684051", "8.57431e-17"),
}
_VIAS = {
    "Cont": "2.2",
    "Via1": "2",
    "Via2": "2",
    "Via3": "2",
    "Via4": "2",
    "TopVia1": "0.4",
    "TopVia2": "0.22",
}
_FIT = [
    f"set_layer_rc -layer {name} -resistance [sta::resistance_sta_ui {res}] "
    f"-capacitance [sta::capacitance_sta_ui {cap}]"
    for name, (res, cap) in _LAYERS.items()
] + [
    f"set_layer_rc -via {name} -resistance [sta::resistance_sta_ui {res}]"
    for name, res in _VIAS.items()
]
_OVERRIDE = {"resistance_ohm_per_um": 0.0123, "capacitance_pf_per_um": 0.000045}
_OVERRIDE_LINES = [
    f"set_wire_rc -{kind} -resistance 0.0123 -capacitance 4.5e-05"
    for kind in ("signal", "clock")
]
_MODEL = "ihp-sg13g2-v0.3.0-fit"
_GLOBAL_ROUTING = {
    "estimates": ["route", "corners"],
    "model": _MODEL,
    "tech_lef_layers": ["TopMetal1", "TopMetal2"],
}


def _run(
    tmp_path,
    monkeypatch,
    *,
    setup=_setup_sg13g2_success_env,
    liberty=None,
    **overrides,
):
    """A stubbed full run: its report, and the RC and estimate lines of every
    session that estimates parasitics, keyed ``place``/``cts``/``route``/
    ``corners``."""
    request_path = setup(tmp_path, monkeypatch, **overrides)
    if liberty is not None:
        for deck in tmp_path.rglob("*.lib"):
            deck.write_text(f"library (c) {{\n  {liberty}\n}}\n", encoding="utf-8")
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = place_and_route.run_place_and_route(request_path)
    directory = os.path.dirname(_stage_script(request_path, "route"))
    sweeps = sorted(glob.glob(os.path.join(directory, "pnr_gcd_route_corner*.tcl")))
    assert sweeps
    scripts = {s: _stage_script(request_path, s) for s in ("place", "cts", "route")}
    sessions = {name: [_rc(path)] for name, path in scripts.items()}
    sessions["corners"] = [_rc(path) for path in sweeps]
    return report, sessions


def _rc(script_path: str) -> list[str]:
    return _rc_only(_script_lines(script_path))


def _rc_only(lines) -> list[str]:
    prefixes = ("set_layer_rc", "set_wire_rc", "estimate_parasitics", "global_route")
    return [line for line in lines if line.startswith(prefixes)]


def test_default_fit_reaches_every_estimator(tmp_path, monkeypatch):
    report, sessions = _run(tmp_path, monkeypatch)

    placement = [*_FIT, "set_wire_rc -layer Metal2", "estimate_parasitics -placement"]
    assert sessions["place"] == [placement]
    # `cts` estimates again once the tree exists, on the same settings.
    assert sessions["cts"] == [[*placement, "estimate_parasitics -placement"]]
    # The global-routing estimate reads layer RC, so no `set_wire_rc` at `route`.
    [route] = sessions["route"]
    assert route[: len(_FIT)] == _FIT
    assert route[len(_FIT)].startswith("global_route")
    assert route[-1] == "estimate_parasitics -global_routing"
    assert not any(line.startswith("set_wire_rc") for line in route)
    for sweep in sessions["corners"]:
        assert sweep == [
            *_FIT,
            "set_wire_rc -layer Metal2",
            "estimate_parasitics -global_routing",
        ]

    assert report["applied"]["wire_rc"] == {
        "placement": {
            "estimates": ["place", "cts"],
            "model": _MODEL,
            "layer": "Metal2",
            "resistance_kohm_per_um": 0.00253519,
            "capacitance_pf_per_um": 0.000169121,
            "via_resistance_model": _MODEL,
        },
        "global_routing": _GLOBAL_ROUTING,
    }


@pytest.mark.parametrize("ohm_per_unit", [1.0, 1000.0])
def test_fit_is_the_same_physical_rc_in_any_command_unit(ohm_per_unit):
    """The generated lines, run by a real Tcl interpreter against stand-ins
    for the engine's unit conversions, for a 1 ohm and a 1 kohm Liberty."""
    tkinter = pytest.importorskip("tkinter")
    tcl = tkinter.Tcl()
    tcl.eval(f"set r_unit {ohm_per_unit}; set c_unit 1e-15")
    tcl.eval("namespace eval sta {}")
    tcl.eval("proc sta::resistance_sta_ui v {expr {$v / $::r_unit}}")
    tcl.eval("proc sta::capacitance_sta_ui v {expr {$v / $::c_unit}}")
    tcl.eval(
        "proc set_layer_rc {kind name args} {"
        " dict set ::rc $name ohm [expr {[dict get $args -resistance] * $::r_unit}]\n"
        " if {[dict exists $args -capacitance]} {"
        " dict set ::rc $name farad"
        " [expr {[dict get $args -capacitance] * $::c_unit}] } }"
    )
    for line in _layer_rc_lines(_validate_library(None, "sg13g2_stdcell")):
        tcl.eval(line)

    def applied(name, key):
        return float(tcl.eval(f"dict get $::rc {name} {key}"))

    assert applied("Metal2", "ohm") == pytest.approx(2.53519)
    assert applied("Metal2", "farad") == pytest.approx(1.69121e-16)
    assert applied("Via1", "ohm") == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("header", "clock", "kohm", "pf"),
    [
        ('pulling_resistance_unit : "1kohm";', True, 1.0, 1.0),
        ('pulling_resistance_unit : "1ohm";', True, 1e-3, 1.0),
        ('pulling_resistance_unit : "100ohm";', True, 0.1, 1.0),
        # Without a clock no `set_cmd_units` runs, so the Liberty's applies.
        ("capacitive_load_unit (1, ff);", False, None, 1e-3),
        ('capacitive_load_unit(1.0, "pf");', False, None, 1.0),
        ("", False, None, None),
    ],
)
def test_override_is_reported_in_kohm_and_pf(tmp_path, header, clock, kohm, pf):
    deck = tmp_path / "c.lib"
    deck.write_text(f"library (c) {{\n  {header}\n  cell (a) {{}}\n}}\n")
    library = _validate_library({"wire_rc": _OVERRIDE}, "sg13g2_stdcell")

    block = applied_wire_rc(
        library,
        {"layer_v": "Metal2"},
        placement=["place"],
        global_routing=[],
        liberty_path=str(deck),
        capacitance_in_pf=clock,
    )["wire_rc"]["placement"]

    expected = (
        None if kohm is None else pytest.approx(0.0123 * kohm),
        None if pf is None else pytest.approx(0.000045 * pf),
    )
    assert (
        block["resistance_kohm_per_um"],
        block["capacitance_pf_per_um"],
    ) == expected


def test_unreadable_liberty_reports_no_resistance(tmp_path):
    assert _liberty_units(str(tmp_path / "absent.lib")) == (None, None)
    packed = tmp_path / "c.lib.gz"
    with gzip.open(packed, "wt", encoding="utf-8") as deck:
        deck.write('pulling_resistance_unit : "1kohm";\n')
    assert _liberty_units(str(packed)) == (1.0, None)


def test_override_keeps_signal_and_clock_rc(tmp_path, monkeypatch):
    report, sessions = _run(
        tmp_path,
        monkeypatch,
        library={"wire_rc": _OVERRIDE},
        liberty='pulling_resistance_unit : "1ohm";',
    )

    for name in ("place", "cts", "corners"):
        for lines in sessions[name]:
            assert lines[: len(_FIT) + 2] == [*_FIT, *_OVERRIDE_LINES]
            assert "set_wire_rc -layer Metal2" not in lines
    # Layer RC, which the global-routing estimate reads, keeps the fit.
    [route] = sessions["route"]
    assert route[: len(_FIT)] == _FIT
    assert not any(line.startswith("set_wire_rc") for line in route)

    assert report["applied"]["wire_rc"] == {
        "placement": {
            "estimates": ["place", "cts"],
            "model": "request.library.wire_rc",
            "layer": None,
            "resistance_kohm_per_um": pytest.approx(0.0123e-3),
            "capacitance_pf_per_um": 0.000045,
            "via_resistance_model": _MODEL,
        },
        "global_routing": _GLOBAL_ROUTING,
    }


def test_other_library_keeps_the_tech_lef_model(tmp_path, monkeypatch):
    report, sessions = _run(tmp_path, monkeypatch, setup=_setup_success_env)

    every = [line for runs in sessions.values() for lines in runs for line in lines]
    assert not any(line.startswith("set_layer_rc") for line in every)
    assert "set_wire_rc -layer met2" in sessions["place"][0]
    assert "set_wire_rc -layer met2" in sessions["corners"][0]
    assert not any(line.startswith("set_wire_rc") for line in sessions["route"][0])
    assert "wire_rc" not in report["applied"]
    assert _validate_library(None, "sky130_fd_sc_hd") is None
    assert _validate_library(None, "sg13cmos5l_stdcell") is None


@pytest.mark.parametrize(
    ("target_stage", "placement_estimates"),
    [("floorplan", None), ("place", ["place"]), ("cts", ["place", "cts"])],
)
def test_response_names_only_estimates_that_ran(
    tmp_path, monkeypatch, target_stage, placement_estimates
):
    request_path = _setup_sg13g2_success_env(
        tmp_path, monkeypatch, target_stage=target_stage
    )
    _stub_openroad_success(monkeypatch)
    block = place_and_route.run_place_and_route(request_path)["applied"]["wire_rc"]

    assert block["global_routing"] is None
    placement = block["placement"]
    assert (placement and placement["estimates"]) == placement_estimates


def test_disabled_sweep_lists_only_the_route_estimate(tmp_path, monkeypatch):
    request_path = _setup_sg13g2_success_env(tmp_path, monkeypatch)
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["pdk"]["sweep_corners"] = []
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["stages"][-1]["corners"] == []
    assert report["applied"]["wire_rc"]["global_routing"]["estimates"] == ["route"]


def test_unfitted_io_layer_is_reported_as_tech_lef():
    library = _validate_library(None, "sg13g2_stdcell")
    block = applied_wire_rc(
        library, {"layer_v": "TopMetal1"}, placement=["place"], global_routing=[]
    )["wire_rc"]["placement"]

    assert block["model"] == "tech_lef"
    assert block["layer"] == "TopMetal1"
    assert block["resistance_kohm_per_um"] is None
    assert block["capacitance_pf_per_um"] is None


def test_fit_is_not_a_request_field():
    with pytest.raises(PlaceAndRouteError, match="unknown key.*layer_rc"):
        _validate_library({"layer_rc": {}}, "sg13g2_stdcell")


def test_only_the_route_stage_drops_its_own_routes_before_estimating(
    tmp_path, monkeypatch
):
    """Issue #12633: the route session estimates from the saved guides, as the
    corner sweep's fresh session does. The sweep holds no routes to drop."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    place_and_route.run_place_and_route(request_path)

    drop = "read_global_route_segments /dev/null"
    route_script = _stage_script(request_path, "route")
    route = _script_lines(route_script)
    dropped = route.index(drop)
    assert route.count(drop) == 1
    assert route[dropped + 1] == "estimate_parasitics -global_routing"
    # After the last routing step, before the numbers it has to reach.
    guides = next(i for i, x in enumerate(route) if x.startswith("write_guides "))
    assert guides < dropped < route.index("report_worst_slack_metric -setup")
    others = [_stage_script(request_path, stage) for stage in ("place", "cts")]
    directory = os.path.dirname(route_script)
    others += glob.glob(os.path.join(directory, "pnr_gcd_route_corner*.tcl"))
    assert len(others) > 2
    assert not any(drop in _script_lines(path) for path in others)


def test_eco_and_timing_model_sessions_use_the_fit():
    library = _validate_library(None, "sg13g2_stdcell")
    io_spec = {"layer_v": "Metal2"}
    expected = [*_FIT, "set_wire_rc -layer Metal2"]

    assert list(_wire_rc(io_spec, library)) == expected
    model = {
        "views": None,
        "corner": {"path": "c.lib"},
        "checkpoint_in": "in.odb",
        "macro_libs": [],
        "clocks": ClockConstraints("clk", 10.0),
        "io_spec": io_spec,
        "library": library,
        "model_line": "write_timing_model m.lib",
    }
    estimated = _rc_only(_model_lines(**model, spef_path=None))
    assert estimated == [*expected, "estimate_parasitics -global_routing"]
    assert _rc_only(_model_lines(**model, spef_path="top.spef")) == []


def test_spef_sta_stays_extracted_timing():
    lines = _spef_sta_script_lines(
        checkpoint_in="in.odb",
        liberty_path="c.lib",
        clock_port="clk",
        clock_period_ns=10.0,
        spef_path="top.spef",
        net_names=["a"],
    )
    assert any(line.startswith("read_spef ") for line in lines)
    assert _rc_only(lines) == []


def test_eco_response_names_the_global_routing_model(tmp_path, monkeypatch):
    request = _setup_sg13g2_success_env(tmp_path, monkeypatch, hdl_toplevel="top")
    (tmp_path / "top.spef").write_text("*D_NET a 1.0\n", encoding="utf-8")
    eco = tmp_path / "eco.json"
    eco.write_text(json.dumps(_document(tmp_path, spef="top.spef")), encoding="utf-8")
    _stub_engine(monkeypatch, tmp_path)

    report = run_eco(request, str(eco))

    assert report["applied"] == {
        "wire_rc": {
            "placement": None,
            "global_routing": {
                **_GLOBAL_ROUTING,
                "estimates": [
                    "eco.electrical_checks.before.global_routing_estimate",
                    "eco.electrical_checks.after",
                ],
            },
        }
    }
    # Each named path resolves to a measurement in the report.
    for path in report["applied"]["wire_rc"]["global_routing"]["estimates"]:
        node = report
        for key in path.split("."):
            node = node[key]
        assert node is not None
    directory = Path(report["odb_path"]).parent
    for name in ("top_eco.tcl", "top_eco_after.tcl"):
        rc = [line for line in _rc(str(directory / name)) if "global_route" not in line]
        assert rc == [
            *_FIT,
            "set_wire_rc -layer Metal2",
            "estimate_parasitics -global_routing",
        ]
