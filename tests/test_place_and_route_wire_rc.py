"""SG13G2 default wire RC (issue #12167): the PDK fit each parasitic estimate
reads, what ``request.library.wire_rc`` overrides, and how the response names
the model behind each estimate. The checks are the RC settings the generated
sessions hand OpenROAD, against a stubbed engine."""

from __future__ import annotations

import glob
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
from klayout_tools.place_and_route_wire_rc import applied_wire_rc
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
# `LAYERS_RC`/`VIAS_R`, in the Liberty's kohm and in pF.
_FIT = [
    "set_layer_rc -layer Metal1 -resistance 0.00854576 -capacitance 1e-10",
    "set_layer_rc -layer Metal2 -resistance 0.00253519 -capacitance 0.000169121",
    "set_layer_rc -layer Metal3 -resistance 0.00154329 -capacitance 0.000182832",
    "set_layer_rc -layer Metal4 -resistance 0.000631424 -capacitance 0.000166454",
    "set_layer_rc -layer Metal5 -resistance 0.000684051 -capacitance 8.57431e-05",
    "set_layer_rc -via Cont -resistance 0.0022",
    "set_layer_rc -via Via1 -resistance 0.002",
    "set_layer_rc -via Via2 -resistance 0.002",
    "set_layer_rc -via Via3 -resistance 0.002",
    "set_layer_rc -via Via4 -resistance 0.002",
    "set_layer_rc -via TopVia1 -resistance 0.0004",
    "set_layer_rc -via TopVia2 -resistance 0.00022",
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


def _run(tmp_path, monkeypatch, *, setup=_setup_sg13g2_success_env, **overrides):
    """A stubbed full run: its report, and the RC and estimate lines of every
    session that estimates parasitics, keyed ``place``/``cts``/``route``/
    ``corners``."""
    request_path = setup(tmp_path, monkeypatch, **overrides)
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


def test_override_keeps_signal_and_clock_rc(tmp_path, monkeypatch):
    report, sessions = _run(tmp_path, monkeypatch, library={"wire_rc": _OVERRIDE})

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
            "resistance_kohm_per_um": 0.0123,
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
                    "eco.electrical_checks.before",
                    "eco.electrical_checks.after",
                ],
            },
        }
    }
    directory = Path(report["odb_path"]).parent
    for name in ("top_eco.tcl", "top_eco_after.tcl"):
        rc = [line for line in _rc(str(directory / name)) if "global_route" not in line]
        assert rc == [
            *_FIT,
            "set_wire_rc -layer Metal2",
            "estimate_parasitics -global_routing",
        ]
