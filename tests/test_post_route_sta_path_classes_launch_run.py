"""`klt sta` `path_classes` against the real engine (issue #11747): launch
kinds that share an endpoint or fall outside the classes' start sets -- an
output launched by both an input port and a register, a clock port used as
data, one endpoint captured by two clocks -- and a failing lookup inside the
block. The other live cases are in `test_post_route_sta_path_classes_run.py`.
"""

from __future__ import annotations

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_path_classes import CLASSES, OUTSIDE
from test_post_route_sta import _LIVE_ONLY, _write, _write_request
from test_post_route_sta_path_classes_run import (
    _PASSING,
    _classes_request,
    _counts,
    _identity,
    _live_request,
)
from test_post_route_sta_worst_paths_live import _TWO_CLOCK_NETLIST
from test_sta_edge_exceptions_run import _sampler_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _violating(block: dict, side: str) -> int:
    return sum(block[name][side]["violating_endpoints"] for name in (*CLASSES, OUTSIDE))


@_LIVE_ONLY
def test_live_engine_input_to_output_path_behind_a_worse_register_path(tmp_path):
    """`y` is launched by the input `i` and by a register, and the register
    path is the worse one: the failing input-to-output path is still
    disclosed, not hidden behind the endpoint's overall worst path."""
    _write(
        tmp_path / "mixed.v",
        "module top (input clk, i, d, output y);\n"
        "  wire q;\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(d), .Q(q));\n"
        "  sky130_fd_sc_hd__or2_1 g (.A(i), .B(q), .X(y));\n"
        "endmodule\n",
    )
    request_path = _live_request(
        tmp_path,
        {"verilog": "mixed.v", "hdl_toplevel": "top"},
        input_delay_ns=0.05,
        output_delay_ns=2.5,
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    outside = block[OUTSIDE]["setup"]
    assert (outside["timed_endpoints"], outside["violating_endpoints"]) == (1, 1)
    assert _identity(outside["worst_path"]) == ("output_setup", "i", "y")
    register = block["reg_to_output"]["setup"]["worst_path"]
    assert _identity(register) == ("output_setup", "ff/Q", "y")
    assert register["slack_ns"] < outside["worst_path"]["slack_ns"] < 0


@_LIVE_ONLY
def test_live_engine_clock_port_used_as_data_is_outside_the_classes(tmp_path):
    """`clk_in -> ff_cap/D` launches from a clock port, which no input class
    starts from: its hold violation is the complement's, and the paths of the
    registers `clk_in` clocks stay in their own class."""
    request_path = _sampler_request(tmp_path, report_path_classes=True)

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    outside = block[OUTSIDE]["hold"]
    assert (outside["timed_endpoints"], outside["violating_endpoints"]) == (1, 1)
    assert _identity(outside["worst_path"]) == ("hold", "clk_in", "ff_cap/D")
    assert outside["worst_path"]["slack_ns"] < 0
    assert report["hold_violation_count"] == 1 == _violating(block, "hold")
    assert _counts(block, "reg_to_reg", "hold") == (1, 1, 0)


@_LIVE_ONLY
def test_live_engine_two_capture_clocks_on_one_endpoint_are_consistent(tmp_path):
    """The engine returns one path end per capture clock's path group; the
    block counts, and cross-checks, the one endpoint."""
    _write(tmp_path / "top.v", _TWO_CLOCK_NETLIST)
    request_path = _write_request(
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
                "report_path_classes": True,
            },
        },
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    for side in ("setup", "hold"):
        assert _counts(block, "input_to_reg", side) == (1, 1, 0)
        assert block[OUTSIDE][side]["timed_endpoints"] == 0


@_LIVE_ONLY
def test_live_engine_failed_lookup_is_unavailable_not_an_outside_path(
    tmp_path, monkeypatch
):
    """A lookup the engine refuses while bucketing a path end fails the whole
    block; it is never read as a path outside the classes."""
    emit = post_route_sta._path_class_lines
    endpoint = "[get_property $klt_pe endpoint]"
    monkeypatch.setattr(
        post_route_sta,
        "_path_class_lines",
        lambda enabled: [
            line.replace(endpoint, "[get_property $klt_pe no_such_property]")
            for line in emit(enabled)
        ],
    )
    request_path = _classes_request(tmp_path, "classes.v", **_PASSING)

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert block["status"] == "unavailable"
    assert block["reason"].startswith("engine path-class introspection failed: ")
    for name in (*CLASSES, OUTSIDE):
        for side in ("setup", "hold"):
            assert set(block[name][side].values()) == {None}, (name, side)


@_LIVE_ONLY
def test_live_engine_generated_clock_used_as_data_behind_a_covered_endpoint(tmp_path):
    """`b/X -> y` launches from a generated clock on an internal pin, and the
    input `din` also reaches `y`: the hold violation of the clock is disclosed,
    not hidden because another launch kind covers the endpoint."""
    _write(
        tmp_path / "forwarded.v",
        "module top (input clk, din, output y);\n"
        "  wire gclk;\n"
        "  sky130_fd_sc_hd__buf_1 b (.A(clk), .X(gclk));\n"
        "  sky130_fd_sc_hd__or2_1 g (.A(gclk), .B(din), .X(y));\n"
        "endmodule\n",
    )
    request_path = _live_request(
        tmp_path,
        {"verilog": "forwarded.v", "hdl_toplevel": "top"},
        input_delay_ns=0.9,
        output_delay_ns=0.1,
        clock_uncertainty_ns={"hold_ns": 0.35},
        generated_clocks=[
            {"source": "clk", "pin": "b/X", "divide_by": 1, "name": "fwd"}
        ],
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    outside = block[OUTSIDE]["hold"]
    assert (outside["timed_endpoints"], outside["violating_endpoints"]) == (1, 1)
    assert _identity(outside["worst_path"]) == ("output_hold", "b/X", "y")
    assert outside["worst_path"]["slack_ns"] < 0
    assert report["hold_violation_count"] == 1 == _violating(block, "hold")


@_LIVE_ONLY
def test_live_engine_generated_clock_on_a_register_output_stays_a_register_launch(
    tmp_path,
):
    """A divider's output is a clock source and a register output: its paths
    are counted once, as register launches."""
    _write(
        tmp_path / "divider.v",
        "module top (input clk, din, output y);\n"
        "  wire q, qn;\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(qn), .Q(q));\n"
        "  sky130_fd_sc_hd__inv_1 i (.A(q), .Y(qn));\n"
        "  sky130_fd_sc_hd__or2_1 g (.A(q), .B(din), .X(y));\n"
        "endmodule\n",
    )
    request_path = _live_request(
        tmp_path,
        {"verilog": "divider.v", "hdl_toplevel": "top"},
        input_delay_ns=0.3,
        output_delay_ns=0.1,
        generated_clocks=[
            {"source": "clk", "pin": "ff/Q", "divide_by": 2, "name": "div"}
        ],
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    for side in ("setup", "hold"):
        assert _identity(block[OUTSIDE][side]["worst_path"])[1:] == ("din", "y")
        assert _counts(block, "reg_to_reg", side) == (1, 1, 0)
        assert _counts(block, "reg_to_output", side) == (1, 1, 0)


@_LIVE_ONLY
@pytest.mark.parametrize(("cut", "timed"), [([], 1), (["din"], 0)])
def test_live_engine_register_behind_a_clock_fed_gate_stays_reachable(
    tmp_path, cut, timed
):
    """The engine infers a clock-gating check on an OR gate fed by the clock
    and `din`, and its structural walk stops there: the register behind the
    gate is still reachable from `din`, cut or not."""
    _write(
        tmp_path / "gated.v",
        "module top (input clk, din, output q);\n"
        "  wire n;\n"
        "  sky130_fd_sc_hd__or2_1 g (.A(clk), .B(din), .X(n));\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(n), .Q(q));\n"
        "endmodule\n",
    )
    request_path = _live_request(
        tmp_path,
        {"verilog": "gated.v", "hdl_toplevel": "top"},
        input_delay_ns=0.9,
        output_delay_ns=0.1,
        false_path_from=cut,
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert (block["status"], block["reason"]) == ("ok", None)
    for side in ("setup", "hold"):
        assert _counts(block, "input_to_reg", side) == (1, timed, 0)


@_LIVE_ONLY
def test_live_engine_violation_no_launch_query_follows_is_inconsistent(tmp_path):
    """Data reaches `ff/D` through a transparent latch, which no `-from` query
    follows. At a 0.4 ns period that path violates and the clock-launched
    `lat/Q -> ff/D` path passes: the block must not read `ok` with the
    violation in no bucket."""
    _write(
        tmp_path / "latch.v",
        "module top (input clk, lat_in, output q);\n"
        "  wire latq;\n"
        "  sky130_fd_sc_hd__dlxtp_1 lat (.GATE(clk), .D(lat_in), .Q(latq));\n"
        "  sky130_fd_sc_hd__dfxtp_1 ff (.CLK(clk), .D(latq), .Q(q));\n"
        "endmodule\n",
    )
    request_path = _live_request(
        tmp_path,
        {"verilog": "latch.v", "hdl_toplevel": "top"},
        input_delay_ns=0.1,
        output_delay_ns=0.1,
        clock_period_ns=0.4,
    )

    report = run_sta(request_path, pdk_variant="sky130A")

    block = report["path_classes"]
    assert report["setup_violation_count"] > _violating(block, "setup")
    assert block["status"] == "inconsistent"
    assert block["reason"].startswith("setup: the launch queries timed ")
