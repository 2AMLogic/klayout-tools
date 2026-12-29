"""A generated clock whose tree ``cts`` did not build, on a live engine (issue
#10707): the ``route`` stage and ``post_route_spef`` report what ``klt sta``
with propagated clocks does on the same routed design."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.post_route_sta import run_sta
from test_place_and_route import _base_request, _write_request
from test_place_and_route_clock_mode import CORNERS, DIVIDED, _all, _modes
from test_post_route_sta import _LIVE_ONLY

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _divider_request(tmp_path, feedback: bool, constraints: dict) -> str:
    """Two flops at 5% utilization: `div_ff` divides `clk` onto `dq`, which
    clocks `one`. With `feedback` the divider's D is its own Q through an
    inverter (the toggle flip-flop of issue #10098); without it, the port `e`."""
    d, body = "e", "  wire dq;\n"
    if feedback:
        d = "dn"
        body += "  wire dn;\n  sky130_fd_sc_hd__inv_1 inv(.A(dq), .Y(dn));\n"
    body += f"  sky130_fd_sc_hd__dfxtp_1 div_ff (.CLK(clk), .D({d}), .Q(dq));\n"
    body += "  sky130_fd_sc_hd__dfxtp_1 one (.CLK(dq), .D(d), .Q(q));\n"
    (tmp_path / "top.v").write_text(
        f"module top(input clk, input d, input e, output q);\n{body}endmodule\n"
    )
    request = _base_request(
        netlist="top.v",
        hdl_toplevel="top",
        constraints=constraints,
        post_route_spef=True,
        outputs={"dir": "out"},
    )
    request["pdk"]["sweep_corners"] = CORNERS
    request["floorplan"]["utilization_pct"] = 5
    return _write_request(tmp_path / "top.json", request)


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("feedback", "period"), [(False, 2), (True, 0.5)], ids=["no-feedback", "feedback"]
)
def test_live_generated_clock_without_a_tree_reports_what_klt_sta_does(
    tmp_path, monkeypatch, feedback, period
):
    """Before the fix ``route`` timed both designs with ideal clocks, which
    leave out the divider's CLK->Q delay: the no-feedback design reported
    +0.22778 ns of hold and no violation where ``klt sta`` with propagated
    clocks gave -0.06215 ns and one, and the 0.5 ns feedback design reported
    neither of its setup and hold violations."""
    monkeypatch.setenv("PDK", "sky130A")
    monkeypatch.chdir(tmp_path)
    constraints = {
        **DIVIDED,
        "clock_period_ns": period,
        "input_delay_ns": 0.2,
        "output_delay_ns": 0.2,
    }
    report = run_place_and_route(_divider_request(tmp_path, feedback, constraints))
    assert _modes(report) == _all("propagated")
    spef = report["spef_sta"]
    assert spef["clock_mode"] == "propagated"
    sta = run_sta(
        _write_request(
            tmp_path / "sta.json",
            {
                "def": report["def_path"],
                "spef": spef["spef_path"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": CORNERS[1]},
                "constraints": {**constraints, "propagated_clock": True},
            },
        )
    )
    route = report["stages"][-1]
    assert route["nominal_hold_slack_ns"] == pytest.approx(
        sta["worst_hold_slack_ns"], abs=0.01
    )
    assert route["hold_violation_count"] == sta["hold_violation_count"]
    assert spef["worst_slack_ns"] == sta["worst_slack_ns"]
    if feedback:
        # Hold repair will not worsen a setup path that is already violated,
        # so the hold violation stays, and is now reported.
        assert (route["hold_violation_count"], route["setup_violation_count"]) == (1, 1)
    else:
        # Hold repair saw the divider's delay and inserted a hold cell.
        assert route["hold_violation_count"] == 0
        assert "dlygate" in Path(report["verilog_path"]).read_text()
