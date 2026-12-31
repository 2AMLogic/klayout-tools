"""Live (real OpenROAD + real gf180mcu) checks for the boundary data constraints
of ``klt place-and-route`` (issue #11785).

What the stubbed tests cannot show: the engine accepts the generated commands
in every session, the flow repairs for a declared load, the sign-off verb times
the routed block to the same slack under the same ``constraints``, and no
timing model carries them. Gated like the other real-toolchain tests (skipped,
never failed, without OpenROAD and the GF180 7-track PDK).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_io_delays import io_delay_port_error
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_io_constraints import _PORT_CHECK_BEGIN
from test_place_and_route import (
    _REAL_GF180MCU_7T_PNR_VARIANT,
    HAVE_OPENROAD,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

LIBRARY = "gf180mcu_fd_sc_mcu7t5v0"
CORNER = "tt_025C_3v30"
NETLIST = f"""module pair(input clk_slow, input clk_fast, input [1:0] d,
                   output [1:0] q);
  {LIBRARY}__dffq_1 a(.CLK(clk_slow), .D(d[0]), .Q(q[0]));
  {LIBRARY}__dffq_1 b(.CLK(clk_fast), .D(d[1]), .Q(q[1]));
endmodule
"""
CLOCKS = [{"port": "clk_slow", "period_ns": 40}, {"port": "clk_fast", "period_ns": 10}]
DELAYS = {"clocks": CLOCKS, "input_delay_ns": 1, "output_delay_ns": 1}
BOUNDARY = {
    "driving_cell": {"cell": f"{LIBRARY}__buf_2", "pin": "Z"},
    "driving_cells": {
        "d[0]": {"cell": f"{LIBRARY}__inv_2", "pin": "ZN", "input_pin": "I"}
    },
    "input_transitions": {"d[1]": 0.4},
    "output_load_pf": 0.05,
    "output_loads": {"q[1]": 0.5},
}


@pytest.fixture
def pair(tmp_path, monkeypatch):
    if not HAVE_OPENROAD or _REAL_GF180MCU_7T_PNR_VARIANT is None:
        pytest.skip("requires OpenROAD and the GF180 7-track PDK")
    root, variant = _REAL_GF180MCU_7T_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv(
        "PDK", "gf180mcuD" if (Path(root) / "gf180mcuD").exists() else variant
    )
    (tmp_path / "pair.v").write_text(NETLIST)
    return tmp_path


def _run(pair, constraints, stage="route", name="out", **extra):
    request = _write_request(
        pair / f"{name}.json",
        {
            "netlist": "pair.v",
            "hdl_toplevel": "pair",
            "pdk": {
                "cell_library": LIBRARY,
                "corner": CORNER,
                "sweep_corners": [CORNER],
            },
            "floorplan": {
                "method": "explicit",
                "die_area_um": [0, 0, 100, 100],
                "core_area_um": [8, 8, 92, 92],
                "site": "GF018hv5v_mcu_sc7",
            },
            "io": {"layer_h": "Metal3", "layer_v": "Metal2"},
            "constraints": constraints,
            "seed": 1,
            "target_stage": stage,
            "outputs": {"dir": name},
            **extra,
        },
    )
    return run_place_and_route(request)


def test_live_output_load_is_timed_and_repaired_in_flow(pair):
    bare = _run(pair, DELAYS, "place", name="bare")
    loaded = _run(pair, {**DELAYS, "output_load_pf": 1.0}, "place", name="loaded")
    slack = [report["stages"][0]["worst_slack_ns"] for report in (bare, loaded)]
    assert slack[1] < slack[0] - 5
    # `repair_design` answers the load: the drivers no longer are the netlist's.
    assert f"{LIBRARY}__dffq_1" in (pair / "bare/pair.place.def").read_text()
    assert f"{LIBRARY}__dffq_1" not in (pair / "loaded/pair.place.def").read_text()


def test_live_routed_timing_matches_klt_sta_and_models_stay_clean(pair):
    constraints = {**DELAYS, "input_delays": {"d[0]": {"max_ns": 2}}, **BOUNDARY}
    report = _run(pair, constraints, post_route_spef=True, macro_views=True)
    assert {key: report[key] for key in BOUNDARY} == BOUNDARY

    checked = 0
    for log in report["engine_logs"]:
        stdout = (
            pair / "out/openroad-logs" / log["invocation_id"] / "stdout.log"
        ).read_text()
        if _PORT_CHECK_BEGIN in stdout:
            checked += 1
            assert io_delay_port_error(stdout) is None
    # Every session but the two model ones (`lib` and the one swept corner).
    assert checked == len(report["engine_logs"]) - 2

    request = {
        "def": report["def_path"],
        "hdl_toplevel": "pair",
        "spef": report["spef_sta"]["spef_path"],
        "pdk": {"cell_library": LIBRARY, "corner": CORNER},
        "constraints": constraints,
    }
    (pair / "sta.json").write_text(json.dumps(request))
    signoff = run_sta(str(pair / "sta.json"))
    assert signoff["worst_slack_ns"] == pytest.approx(
        report["spef_sta"]["worst_slack_ns"], abs=1e-3
    )

    views = report["macro_views"]
    tables = [
        re.findall(r'values\("([^"]*)"', Path(model["path"]).read_text())
        for model in (views["lib"], views["timing_models"][0]["lib"])
    ]
    assert tables[0] == tables[1]


@pytest.mark.parametrize(
    "clock", [{}, {"clock_period_ns": 20}], ids=["no-clock", "virtual-clock"]
)
def test_live_port_less_run_applies_the_defaults(pair, clock):
    constraints = {**clock, "input_transition_ns": 0.2, "output_load_pf": 0.1}
    assert _run(pair, constraints, "place")["stage_reached"] == "place"


@pytest.mark.parametrize(
    ("field", "value", "problem"),
    [
        ("output_loads", {"q": 0.1}, "no port with exactly this name"),
        ("input_transitions", {"q[0]": 0.1}, "port direction is 'output'"),
    ],
)
def test_live_bad_mapped_port_stops_the_floorplan_session(pair, field, value, problem):
    with pytest.raises(PlaceAndRouteError, match=rf"constraints\.{field}.*{problem}"):
        _run(pair, {**DELAYS, field: value})
    assert not (pair / "out/pnr_pair_place.tcl").exists()
