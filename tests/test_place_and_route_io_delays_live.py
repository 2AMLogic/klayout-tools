"""Live (real OpenROAD + real gf180mcu) checks for the per-port I/O delays
(issue #10678).

``klt sta``'s port check had only run in ``klt sta`` sessions. Here it runs
after ``link_design`` in ``floorplan`` and after ``read_db`` in every later
session, the entry's ``clock`` is shown to pick the period an input is timed
against, and a rejected key stops the first session as a request error.
Gated like the other real-toolchain tests (skipped, never failed, without
OpenROAD and the GF180 7-track PDK).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_io_delays import io_delay_port_error
from klayout_tools.post_route_sta_io_constraints import _PORT_CHECK_BEGIN
from test_place_and_route import (
    _REAL_GF180MCU_7T_PNR_VARIANT,
    HAVE_OPENROAD,
    _write_request,
)
from test_place_and_route_io_delays import CLOCKS, REJECTED_MESSAGE

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

NETLIST = """module pair(input clk_slow, input clk_fast, input da, input db,
                   output qa, output qb);
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 a(.CLK(clk_slow), .D(da), .Q(qa));
  gf180mcu_fd_sc_mcu7t5v0__dffq_1 b(.CLK(clk_fast), .D(db), .Q(qb));
endmodule
"""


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


def _pair_request(pair, constraints, stage="route"):
    return _write_request(
        pair / "pair.json",
        {
            "netlist": "pair.v",
            "hdl_toplevel": "pair",
            "pdk": {
                "cell_library": "gf180mcu_fd_sc_mcu7t5v0",
                "corner": "tt_025C_3v30",
                "sweep_corners": ["tt_025C_3v30"],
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
            "outputs": {"dir": "out"},
        },
    )


@pytest.mark.parametrize(
    ("entry", "echo", "loses_the_period_gap"),
    [
        ({"max_ns": 35}, {"max_ns": 35.0}, False),
        (
            {"max_ns": 35, "clock": "clk_fast"},
            {"max_ns": 35.0, "clock": "clk_fast"},
            True,
        ),
    ],
    ids=["first-clock", "named-clock"],
)
def test_live_entry_clock_decides_which_period_times_the_input(
    pair, entry, echo, loses_the_period_gap
):
    """``da`` feeds a register on the 40 ns clock. The same 35 ns arrival
    leaves slack when it is timed against that clock and loses the 30 ns
    period gap when the entry names ``clk_fast``."""
    request = _pair_request(
        pair, {"clocks": CLOCKS, "input_delays": {"da": entry}}, "floorplan"
    )
    report = run_place_and_route(request)
    assert report["input_delays"] == {"da": echo}
    slack = report["stages"][0]["worst_slack_ns"]
    assert (slack < -20) if loses_the_period_gap else (slack > 0)


def test_live_port_check_runs_in_every_session_after_read_db(pair):
    report = run_place_and_route(
        _pair_request(
            pair,
            {
                "clocks": CLOCKS,
                "input_delay_ns": 1,
                "input_delays": {"da": {"max_ns": 2}, "db": {"max_ns": 0.5}},
                "output_delays": {"qb": {"max_ns": 0.4}},
            },
        )
    )
    assert report["stage_reached"] == "route"
    assert report["input_delays"] == {"da": {"max_ns": 2.0}, "db": {"max_ns": 0.5}}
    assert report["output_delays"] == {"qb": {"max_ns": 0.4}}
    checked = 0
    for log in report["engine_logs"]:
        stdout = (
            pair / "out" / "openroad-logs" / log["invocation_id"] / "stdout.log"
        ).read_text()
        if _PORT_CHECK_BEGIN in stdout:
            checked += 1
            assert io_delay_port_error(stdout) is None
    assert checked == len(report["engine_logs"]) == 5


def test_live_rejected_key_stops_the_floorplan_session(pair):
    request = _pair_request(
        pair, {"clocks": CLOCKS, "input_delays": {"nope": {"max_ns": 0.3}}}
    )
    with pytest.raises(PlaceAndRouteError, match=REJECTED_MESSAGE):
        run_place_and_route(request)
