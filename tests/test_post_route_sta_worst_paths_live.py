"""The worst-*N* entries of ``constraints.report_paths`` (issue #11198)
against the real engine: ranked data paths with stage fields, register ends
that leave hard macros out, and the read-only guarantee."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _LIVE_ONLY, _write, _write_request
from test_post_route_sta_selected_paths_run import _comparable

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# -- live engine: issue #11198 ------------------------------------------------- #

#: A register with an asynchronous reset driven by a register (`ff_r`), a
#: six-fanout net (`ff0/Q`), and four register data endpoints.
_WN_NETLIST = """module top (input clk, input rst_n, input d_in, output q3, output q_r);
  wire n0, nb;
  sky130_fd_sc_hd__dfrtp_1 ff0 (.CLK(clk), .D(d_in), .RESET_B(rst_n), .Q(n0));
  sky130_fd_sc_hd__inv_1 u_inv (.A(n0), .Y(nb));
  sky130_fd_sc_hd__dfrtp_1 ff1 (.CLK(clk), .D(n0), .RESET_B(rst_n), .Q());
  sky130_fd_sc_hd__dfrtp_1 ff2 (.CLK(clk), .D(n0), .RESET_B(rst_n), .Q());
  sky130_fd_sc_hd__dfrtp_1 ff3 (.CLK(clk), .D(nb), .RESET_B(rst_n), .Q(q3));
  sky130_fd_sc_hd__dfrtp_1 ff_r (.CLK(clk), .D(n0), .RESET_B(n0), .Q(q_r));
{extra}endmodule
"""

_MACROS = [
    {
        "cell": "toy_reg",
        "lef": str(
            Path(__file__).parent / "fixtures" / "sta_reg_to_reg" / "toy_reg.lef"
        ),
        "lib": {
            "tt_025C_1v80": str(
                Path(__file__).parent / "fixtures" / "sta_reg_to_reg" / "toy_reg.lib"
            )
        },
    }
]


def _wn_request(folder: Path, report_paths, *, extra: str = "", macros=(), **more):
    """A netlist-mode request over :data:`_WN_NETLIST`; every input port but
    the reset is timed, so `d_in` launches paths."""
    folder.mkdir(parents=True)
    _write(folder / "top.v", _WN_NETLIST.format(extra=extra))
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 4.0,
        "input_delay_ns": 0.5,
        "output_delay_ns": 0.0,
        "report_ports": ["q3"],
        **more,
    }
    if report_paths is not None:
        constraints["report_paths"] = report_paths
    return _write_request(
        folder / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "macros": list(macros),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": constraints,
        },
    )


def _wn_report(tmp_path, name: str, **kwargs) -> dict:
    return run_sta(_wn_request(tmp_path / name, **kwargs), pdk_variant="sky130A")


def _identities(block: dict, side: str) -> list[tuple]:
    return [
        (row["check_type"], row["startpoint"], row["endpoint"]) for row in block[side]
    ]


def _assert_ranked(block: dict, side: str, bound: int) -> None:
    rows = block[side]
    assert 0 < len(rows) <= bound
    slacks = [row["slack_ns"] for row in rows]
    assert slacks == sorted(slacks)  # worst first
    assert len({row["endpoint"] for row in rows}) == len(rows)  # one per endpoint
    assert all(
        row["check_type"] not in ("recovery", "removal") for row in rows
    )  # data pins only


@_LIVE_ONLY
def test_live_engine_worst_n_paths_are_ranked_data_paths_with_stage_fields(tmp_path):
    """The issue's case on the pinned engine: N worst paths per side, worst
    first, one per endpoint, each with its own stage table carrying fanout,
    cap and slew; register ends are data pins, so the async reset a register
    launches is not among them while the unbounded entry still reports it;
    the rest of the report is the plain request's own."""
    selections = [
        {"from_registers": True, "to_registers": True, "max_paths": 2},
        {"from": "ff0", "to": "ff_r", "max_paths": 3},
        {"from_port": "d_in", "to_registers": True, "max_paths": 4},
        {"from": "ff0", "to": "ff_r"},
    ]
    plain = _wn_report(tmp_path, "plain", report_paths=None, report_path_stages=True)
    query = _wn_report(
        tmp_path, "query", report_paths=selections, report_path_stages=True
    )
    assert _comparable(query) == _comparable(plain)
    regs, ff_r, d_in, unbounded = query["selected_paths"]

    for record, bound in ((regs, 2), (ff_r, 3), (d_in, 4)):
        block = record["worst_paths"]
        assert block["status"] == "ok" and block["reason"] is None
        for side in ("setup", "hold"):
            _assert_ranked(block, side, bound)
            assert (
                record[side]["endpoint"],
                record[side]["slack_ns"],
            ) == (block[side][0]["endpoint"], block[side][0]["slack_ns"])
            for row in block[side]:
                assert row["stages"]["status"] == "ok", row["stages"]["reason"]
                (launch, *_, capture) = row["stages"]["stages"]
                assert launch["pin"] == row["startpoint"]
                assert capture["pin"] == row["endpoint"]
                assert capture["fanout"] is None and capture["cap_pf"] is None
                assert launch["slew_ns"] is not None and capture["slew_ns"] is not None

    # every non-hard-macro register: ff0/Q launches into four data endpoints
    # (ff_r/RESET_B is not one), one of them through the inverter
    setup = {(r["startpoint"], r["endpoint"]) for r in regs["worst_paths"]["setup"]}
    assert setup <= {
        ("ff0/Q", "ff1/D"),
        ("ff0/Q", "ff2/D"),
        ("ff0/Q", "ff3/D"),
        ("ff0/Q", "ff_r/D"),
    }
    assert regs["worst_paths"]["setup"][0]["startpoint"] == "ff0/Q"
    driver = regs["worst_paths"]["setup"][0]["stages"]["stages"][0]
    # ff0/Q drives ff1/D, ff2/D, ff_r/D, ff_r/RESET_B and the inverter: an
    # unbuffered net shows its fanout and its load
    assert driver["fanout"] == 5 and driver["cap_pf"] > 0
    assert all(r["check_type"] == "setup" for r in regs["worst_paths"]["setup"])
    assert all(r["check_type"] == "hold" for r in regs["worst_paths"]["hold"])
    assert regs["hold"]["endpoint"] in {"ff1/D", "ff2/D", "ff_r/D"}

    # a bounded pattern over a register: data pins, so no removal row; the
    # same entry unbounded still reports the reset's removal check
    assert _identities(ff_r["worst_paths"], "setup") == [("setup", "ff0/Q", "ff_r/D")]
    assert _identities(ff_r["worst_paths"], "hold") == [("hold", "ff0/Q", "ff_r/D")]
    assert (
        ff_r["setup"]["check_type"] == "hold"
        if False
        else ff_r["hold"]["check_type"] == "hold"
    )
    assert _identity(unbounded["hold"]) == ("removal", "ff0/Q", "ff_r/RESET_B")
    assert unbounded["setup"]["check_type"] == "setup"

    # a port launches into the registers' data pins
    assert _identities(d_in["worst_paths"], "setup") == [("setup", "d_in", "ff0/D")]

    # report_path_stages: the three fields on the global worst paths too
    launch = query["worst_setup_path"]["stages"]["stages"][0]
    assert {"fanout", "cap_pf", "slew_ns"} <= launch.keys()
    assert (
        "stages"
        not in _wn_report(tmp_path, "bare", report_paths=None)["worst_setup_path"]
    )


def _identity(record: dict) -> tuple:
    return record["check_type"], record["startpoint"], record["endpoint"]


@_LIVE_ONLY
def test_live_engine_bounded_wildcard_and_explicit_reset_pin(tmp_path):
    report = _wn_report(
        tmp_path,
        "wildcard",
        report_paths=[
            {"from_registers": True, "to": pattern, "max_paths": 1}
            for pattern in ("*", "ff_r/RESET_B")
        ],
    )
    wildcard, reset = report["selected_paths"]
    (data_row,) = wildcard["worst_paths"]["hold"]
    assert _identity(data_row) == _identity(wildcard["hold"])
    # The three directly connected D pins tie for worst data hold slack.
    assert data_row["check_type"] == "hold" and data_row["startpoint"] == "ff0/Q"
    assert data_row["endpoint"] in {"ff1/D", "ff2/D", "ff_r/D"}
    assert _identities(reset["worst_paths"], "hold") == [
        ("removal", "ff0/Q", "ff_r/RESET_B")
    ]
    assert reset["hold"]["slack_ns"] < data_row["slack_ns"]


@_LIVE_ONLY
@pytest.mark.parametrize(
    "launch",
    [
        {"from": "ff0"},
        {"from_registers": True, "through": "u_inv/Y"},
        {"from": "ff0", "through": "ff0/CLK"},
    ],
    ids=["register", "all-registers-through-inverter", "through-launch-clock-pin"],
)
def test_live_engine_ranked_stages_preserve_register_launch_edge(tmp_path, launch):
    # A rising clock edge launches falling data at Q to reach ff3/D rising.
    report = _wn_report(
        tmp_path,
        "launch_edge",
        report_paths=[
            {
                **launch,
                "from_edge": "rise",
                "to": "ff3",
                "to_edge": "rise",
                "max_paths": 1,
            }
        ],
    )
    (selection,) = report["selected_paths"]
    for side in ("setup", "hold"):
        (row,) = selection["worst_paths"][side]
        assert _identity(row) == (side, "ff0/Q", "ff3/D")
        stages = row["stages"]
        assert stages["status"] == "ok", stages["reason"]
        assert [stage["pin"] for stage in stages["stages"]] == [
            "ff0/Q",
            "u_inv/Y",
            "ff3/D",
        ]


@_LIVE_ONLY
def test_live_engine_register_ends_leave_hard_macros_out(tmp_path):
    """`*_registers` is the engine's register list without the hard macros:
    `u_mac`, a `request.macros` cell with a clocked output arc, is not an
    endpoint of `to_registers` while the same request names it explicitly."""
    extra = "  toy_reg u_mac (.CLK(clk), .D(n0), .Q(mac_q));\n"
    report = _wn_report(
        tmp_path,
        "macro",
        extra=extra,
        macros=_MACROS,
        report_paths=[
            {"from": "ff0", "to_registers": True, "max_paths": 10},
            {"from": "ff0", "to": "u_mac", "max_paths": 1},
        ],
    )
    registers, explicit = report["selected_paths"]
    endpoints = {row["endpoint"] for row in registers["worst_paths"]["setup"]}
    assert {"ff1/D", "ff2/D", "ff_r/D"} <= endpoints and "u_mac/D" not in endpoints
    assert _identities(explicit["worst_paths"], "setup") == [
        ("setup", "ff0/Q", "u_mac/D")
    ]
    assert explicit["setup"]["endpoint"] == "u_mac/D"


#: One flop whose clock pin a mux feeds from two ports, so both capture clocks
#: reach ``ff/D`` and ``report_checks`` prints one table per path group.
_TWO_CLOCK_NETLIST = """module top (input a_slow, input z_fast, input sel,
            input din, output q);
  wire ck;
  sky130_fd_sc_hd__mux2_1 u_mux (.A0(a_slow), .A1(z_fast), .S(sel), .X(ck));
  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(ck), .D(din), .Q(q));
endmodule
"""


@_LIVE_ONLY
def test_live_engine_stage_table_is_the_ranked_path_when_two_clocks_capture(tmp_path):
    """Two capture clocks on one endpoint: the ranked row comes from the
    faster clock's group (``z_fast``, not the group printed first), and its
    stage table is that path's, not the other group's."""
    _write(tmp_path / "top.v", _TWO_CLOCK_NETLIST)
    request = _write_request(
        tmp_path / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {
                "clocks": [
                    {"port": "a_slow", "period_ns": 10.0},
                    {"port": "z_fast", "period_ns": 2.0},
                ],
                "input_delays": {"din": {"min_ns": 0.5, "max_ns": 0.5}},
                "report_paths": [
                    {"from_port": "din", "to_registers": True, "max_paths": 1}
                ],
                "report_path_stages": True,
            },
        },
    )
    report = run_sta(request, pdk_variant="sky130A")

    (record,) = report["selected_paths"]
    block = record["worst_paths"]
    assert block["status"] == "ok", block["reason"]
    # against z_fast (2 ns), not a_slow (10 ns)
    assert 0 < record["setup"]["slack_ns"] < 2.0
    for side in ("setup", "hold"):
        (row,) = block[side]
        assert (row["startpoint"], row["endpoint"]) == ("din", "ff/D")
        assert row["stages"]["status"] == "ok", row["stages"]["reason"]
    # the design-wide worst paths are captured by two groups too
    for key in ("worst_setup_path", "worst_hold_path"):
        stages = report[key]["stages"]
        assert stages["status"] == "ok", stages["reason"]
