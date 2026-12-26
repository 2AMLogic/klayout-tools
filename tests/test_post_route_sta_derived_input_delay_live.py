"""Live OpenROAD checks for ``after_port`` input delays (issue #10952, #10956).

``tests/test_post_route_sta_derived_input_delay.py`` covers the request, the
emitted Tcl and the response offline. These run the real engine (the
``live_openroad`` lane): the applied delay equals the output port's data
arrival plus the external delay at each corner of a ``verilog`` request with
a wire-load model, the input port's own arrival
is that same value with clock latency counted once -- a source latency under
an ideal clock, a propagated clock tree, and a propagated tree with a SPEF --
and a derivation the engine cannot time is refused by name. Each arrival is
read by a second run of the session's own generated script with two extra
``find_timing_paths`` queries appended after the applied delays.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from klayout_tools import post_route_sta_derived_input_delay as derived
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import _CLOCK_CAPTURES, _LIVE_ONLY, _write, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: ``d_out`` is launched by ``clk`` through ``u_ff``; ``o_feed`` is the same
#: derived input combinationally; ``o_float`` has no driver; ``o_clk2`` is
#: launched by a second clock.
_LOOP = """\
module top (
  input  wire clk,
  input  wire clk2,
  input  wire rst_n,
  input  wire d_in,
  input  wire x_in,
  output wire d_out,
  output wire o_feed,
  output wire o_float,
  output wire o_clk2
);
  sky130_fd_sc_hd__dfrtp_1 u_ff (.CLK(clk), .D(d_in), .RESET_B(rst_n), .Q(ff_q));
  sky130_fd_sc_hd__inv_1 u_o (.A(ff_q), .Y(d_out));
  sky130_fd_sc_hd__inv_1 u_feed (.A(d_in), .Y(o_feed));
  sky130_fd_sc_hd__dfxtp_1 u_f2 (.CLK(clk2), .D(x_in), .Q(o_clk2));
endmodule
"""
_TWO_CLOCKS = [
    {"port": "clk", "period_ns": 10.0},
    {"port": "clk2", "period_ns": 8.0},
]
_DERIVED = {"after_port": "d_out", "delay_ns": 0.25}


def _loop_request(tmp_path, entries) -> str:
    return _write_request(
        tmp_path / "request.json",
        {
            "verilog": _write(tmp_path / "loop.v", _LOOP),
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {"clocks": _TWO_CLOCKS, "input_delays": entries},
        },
    )


def _probe(script: Path, out: str, pin: str, port: str) -> dict[str, float]:
    """``{(max|min, out|in): arrival_ns}``: re-run ``script`` up to its applied
    delays, then read the output port's data arrival and the input port's own
    arrival (the first pin of its path, ahead of any wire delay)."""
    lines = script.read_text(encoding="utf-8").splitlines()
    marker = f'puts "{derived.DERIVED_END}"'
    end = len(lines) - 1 - lines[::-1].index(marker)
    query = "-path_delay $klt_side -group_path_count 1 -endpoint_path_count 1] {"
    probe = script.with_name("probe.tcl")
    probe.write_text(
        "\n".join(
            [
                *lines[: end + 1],
                "foreach klt_side {max min} {",
                f"    foreach klt_pe [find_timing_paths -to [get_ports {out}] "
                f"-unconstrained {query}",
                '        puts "PROBE out $klt_side '
                '[expr {[$klt_pe data_arrival_time] * 1e9}]"',
                "    }",
                f"    foreach klt_pe [find_timing_paths -from [get_ports {port}] "
                f"-to [get_pins {pin}] {query}",
                '        puts "PROBE in $klt_side '
                '[expr {[[[$klt_pe path] start_path] arrival] * 1e9}]"',
                "    }",
                "}",
                "exit",
            ]
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["openroad", "-no_init", str(probe)],
        cwd=script.parent,
        capture_output=True,
        text=True,
        check=True,
    )
    rows = [
        line.split() for line in proc.stdout.splitlines() if line.startswith("PROBE ")
    ]
    return {(side, where): float(value) for _, where, side, value in rows}


def _assert_latency_counted_once(
    record: dict, probe: dict[str, float], rise_ns: float = 0.0
) -> None:
    """The input port's own arrival is the output's arrival plus the external
    delay, and is the applied value measured from the entry clock's rising
    edge (at ``rise_ns``)."""
    for side in ("min", "max"):
        arrival = record[f"{side}_ns"] + rise_ns
        assert arrival == pytest.approx(
            probe[(side, "out")] + record["delay_ns"], abs=1e-6
        )
        assert probe[(side, "in")] == pytest.approx(arrival, abs=1e-6)


@_LIVE_ONLY
def test_live_engine_derived_delay_follows_the_output_at_each_corner(tmp_path):
    work = tmp_path / "wd"
    request_path = _write_request(
        tmp_path / "corners.json",
        {
            "verilog": _write(tmp_path / "loop.v", _LOOP),
            "hdl_toplevel": "top",
            "pdk": {
                "cell_library": "sky130_fd_sc_hd",
                "corners": ["tt_025C_1v80", "ss_100C_1v60"],
            },
            "constraints": {
                "clocks": _TWO_CLOCKS,
                "wire_load_model": "Small",
                "wire_load_mode": "top",
                "input_delays": {"d_in": dict(_DERIVED)},
            },
        },
    )
    report = run_sta(request_path, pdk_variant="sky130A", work_dir=str(work))
    arrivals = {}
    for entry in report["corners"]:
        (record,) = entry["derived_input_delays"]
        assert (record["port"], record["clock"]) == ("d_in", "clk")
        probe = _probe(
            work / f"sta_loop__{entry['corner']}.tcl", "d_out", "u_ff/D", "d_in"
        )
        _assert_latency_counted_once(record, probe)
        arrivals[entry["corner"]] = record["max_ns"] - record["delay_ns"]
    assert arrivals["ss_100C_1v60"] > arrivals["tt_025C_1v80"] > 0
    assert "derived_input_delays" not in report


@_LIVE_ONLY
def test_live_engine_derived_delay_counts_clock_latency_once(tmp_path):
    """``d2`` follows ``q1`` on the buffered post-CTS tree fixture."""

    def case(name: str, *, spef: str | None = None, **constraints) -> dict:
        request = {
            "def": _write(
                tmp_path / f"{name}.def", _CLOCK_CAPTURES["defs"]["buffered"]
            ),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {
                "clock_port": "clk",
                "clock_period_ns": 10.0,
                **constraints,
            },
        }
        if spef is not None:
            request["spef"] = spef
        report = run_sta(
            _write_request(tmp_path / f"{name}.json", request),
            pdk_variant="sky130A",
            work_dir=str(tmp_path / "wd"),
        )
        (record,) = report["derived_input_delays"]
        probe = _probe(tmp_path / "wd" / f"sta_{name}.tcl", "q1", "ff2/D", "d2")
        _assert_latency_counted_once(record, probe)
        return {"report": report, "out": probe[("max", "out")]}

    entry = {"after_port": "q1", "delay_ns": 0.3}
    ideal = case(
        "ideal",
        generated_clocks=[
            {
                "source": "clk",
                "pin": "b1/X",
                "divide_by": 1,
                "name": "gen",
                "source_latency_ns": 0.7,
            }
        ],
        input_delays={"d2": {**entry, "clock": "gen"}},
    )
    propagated = case("propagated", propagated_clock=True, input_delays={"d2": entry})
    annotated = case(
        "annotated",
        spef=_write(tmp_path / "buffered.spef", _CLOCK_CAPTURES["spef"]),
        propagated_clock=True,
        input_delays={"d2": entry},
    )
    # The source latency is inside the output's arrival (so the input's
    # arrival, which equals the applied delay, carries it exactly once).
    assert ideal["report"]["clock_mode"] == "ideal" and ideal["out"] > 0.7
    assert propagated["report"]["clock_mode"] == "propagated"
    assert propagated["out"] > ideal["out"] - 0.7
    latency = [
        run["report"]["clock_propagation"]["max_network_latency_ns"]
        for run in (annotated, propagated)
    ]
    assert annotated["report"]["spef_annotation"] is not None
    assert latency[0] > latency[1] > 0
    assert annotated["out"] > propagated["out"]


@_LIVE_ONLY
@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (
            {"d_in": {"after_port": "o_feed", "delay_ns": 0.2}},
            "a combinational path runs from input port 'd_in' to this output",
        ),
        (
            {
                "d_in": dict(_DERIVED),
                "x_in": {"after_port": "o_feed", "delay_ns": 0.2},
            },
            r"\['x_in'\].after_port 'o_feed': a combinational path runs "
            "from input port 'd_in'",
        ),
        ({"x_in": {"after_port": "o_feed", "delay_ns": 0.2}}, "launched with no clock"),
        ({"x_in": {"after_port": "o_float", "delay_ns": 0.2}}, "no max path arrives"),
        (
            {"d_in": {"after_port": "rst_n", "delay_ns": 0.2}},
            "direction is 'input', not an output",
        ),
        (
            {"d_in": {"after_port": "nope", "delay_ns": 0.2}},
            "no port with exactly this name",
        ),
        (
            {"d_in": {"after_port": "o_clk2", "delay_ns": 0.2}},
            "launched by clock 'clk2', not by the entry's clock 'clk'",
        ),
    ],
)
def test_live_engine_derived_rejections(tmp_path, entries, message):
    request_path = _loop_request(tmp_path, entries)
    with pytest.raises(PostRouteStaError, match=message) as exc:
        run_sta(request_path, pdk_variant="sky130A", work_dir=str(tmp_path / "wd"))
    assert str(exc.value).startswith("derived input delay constraint(s) rejected: ")


#: ``addr`` collects a long path from ``slow_ff`` (the latest arrival), a short
#: one from ``fast_ff`` (the earliest) and, with ``async_ff`` on ``clk2``, one
#: of a second clock that sets neither extreme.
_FAN_IN = """\
module top (
  input  wire clk,
  input  wire clk2,
  input  wire d_in,
  input  wire x_in,
  input  wire rd,
  output wire addr
);
  wire s0, s1, s2, s3, fq, aq, m;
  sky130_fd_sc_hd__dfxtp_1 slow_ff (.CLK(clk), .D(d_in), .Q(s0));
  sky130_fd_sc_hd__dlygate4sd3_1 u_d0 (.A(s0), .X(s1));
  sky130_fd_sc_hd__dlygate4sd3_1 u_d1 (.A(s1), .X(s2));
  sky130_fd_sc_hd__dlygate4sd3_1 u_d2 (.A(s2), .X(s3));
  sky130_fd_sc_hd__dfxtp_1 fast_ff (.CLK(clk), .D(d_in), .Q(fq));
  sky130_fd_sc_hd__dfxtp_1 async_ff (.CLK(clk2), .D(x_in), .Q(aq));
  sky130_fd_sc_hd__dlygate4sd3_1 u_a (.A(aq), .X(m));
  sky130_fd_sc_hd__or3_1 u_or (.A(s3), .B(fq), .C(m), .X(addr));
  sky130_fd_sc_hd__dfxtp_1 cap (.CLK(clk), .D(rd), .Q());
endmodule
"""
_ONE_CLOCK = _FAN_IN.replace(".CLK(clk2)", ".CLK(clk)")
_AFTER_ADDR = {"after_port": "addr", "delay_ns": 1.0}
_MULTICYCLE = [
    {"from": name, "to_port": "addr", "setup": 2, "hold": 1}
    for name in ("slow_ff", "fast_ff")
]


def _run_verilog(tmp_path, name: str, verilog: str, constraints: dict) -> dict:
    """One ``tt`` run of ``verilog``, with its own scripts under ``name``."""
    request = {
        "verilog": _write(tmp_path / f"{name}.v", verilog),
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": constraints,
    }
    return run_sta(
        _write_request(tmp_path / f"{name}.json", request),
        pdk_variant="sky130A",
        work_dir=str(tmp_path / name),
    )


@_LIVE_ONLY
@pytest.mark.parametrize(
    "outputs",
    [
        {"output_delay_ns": 1.0},
        {
            "virtual_clocks": [{"name": "ext", "period_ns": 10.0}],
            "output_delays": {"addr": {"min_ns": 0.1, "max_ns": 1.0, "clock": "ext"}},
        },
    ],
    ids=["scalar", "per_port"],
)
def test_live_engine_derived_delay_ignores_how_the_output_is_constrained(
    tmp_path, outputs
):
    """With an output delay and multicycle paths the slack-worst end of
    ``addr`` is not its latest or earliest arrival. The applied values are
    those of the unconstrained output, and the output delay is back before
    the reports: literal input delays of the same values time the same."""
    base = {"clock_port": "clk", "clock_period_ns": 10.0}
    constrained = {**base, **outputs, "multicycle_paths": _MULTICYCLE}
    plain = _run_verilog(
        tmp_path,
        "plain",
        _ONE_CLOCK,
        {**base, "input_delays": {"rd": dict(_AFTER_ADDR)}},
    )
    report = _run_verilog(
        tmp_path,
        "constrained",
        _ONE_CLOCK,
        {**constrained, "input_delays": {"rd": dict(_AFTER_ADDR)}},
    )
    (expected,) = plain["derived_input_delays"]
    (record,) = report["derived_input_delays"]
    assert record == pytest.approx(expected)
    assert record["max_ns"] - record["min_ns"] > 1.0
    literal = _run_verilog(
        tmp_path,
        "literal",
        _ONE_CLOCK,
        {
            **constrained,
            "input_delays": {
                "rd": {side: record[side] for side in ("min_ns", "max_ns")}
            },
        },
    )
    for field in ("worst_slack_ns", "worst_hold_slack_ns", "total_negative_slack_ns"):
        assert report[field] == pytest.approx(literal[field], abs=1e-6)


@_LIVE_ONLY
@pytest.mark.parametrize("outputs", [{}, {"output_delay_ns": 1.0}])
def test_live_engine_derived_delay_refuses_an_asynchronous_launch(tmp_path, outputs):
    """``clk2`` sets neither extreme of ``addr``, and with an output delay its
    path is no constrained end at all. It is refused either way."""
    constraints = {
        "clocks": _TWO_CLOCKS,
        "clock_groups": [["clk"], ["clk2"]],
        "input_delays": {"rd": dict(_AFTER_ADDR)},
        **outputs,
    }
    with pytest.raises(PostRouteStaError) as exc:
        _run_verilog(tmp_path, "async", _FAN_IN, constraints)
    for side in ("max", "min"):
        assert (
            f"its {side} path is launched by clock 'clk2', "
            "not by the entry's clock 'clk'"
        ) in str(exc.value)


#: Every register on the buffered clock, so a generated clock on ``u_cb/X``
#: launches the path to ``addr``.
_BUFFERED = """\
module top (
  input  wire clk,
  input  wire d_in,
  input  wire rd,
  output wire addr
);
  wire gclk, q;
  sky130_fd_sc_hd__clkbuf_1 u_cb (.A(clk), .X(gclk));
  sky130_fd_sc_hd__dfxtp_1 u_ff (.CLK(gclk), .D(d_in), .Q(q));
  sky130_fd_sc_hd__inv_1 u_o (.A(q), .Y(addr));
  sky130_fd_sc_hd__dfxtp_1 cap (.CLK(gclk), .D(rd), .Q());
endmodule
"""


@_LIVE_ONLY
def test_live_engine_derived_delay_counts_a_late_clock_edge_once(tmp_path):
    """``-edges {2 4 6}`` of a 10 ns clock first rises at 5 ns. That edge is
    in the output's arrival and ``set_input_delay -clock`` adds it again."""
    generated = {"source": "clk", "pin": "u_cb/X", "edges": [2, 4, 6], "name": "gen"}
    report = _run_verilog(
        tmp_path,
        "edges",
        _BUFFERED,
        {
            "clock_port": "clk",
            "clock_period_ns": 10.0,
            "generated_clocks": [generated],
            "input_delays": {
                "rd": {"after_port": "addr", "delay_ns": 0.25, "clock": "gen"}
            },
        },
    )
    (record,) = report["derived_input_delays"]
    (script,) = (tmp_path / "edges").glob("sta_*.tcl")
    probe = _probe(script, "addr", "cap/D", "rd")
    assert probe[("min", "out")] > 5.0
    _assert_latency_counted_once(record, probe, rise_ns=5.0)


#: ``_BUFFERED`` with ``rd`` also gated into its own ``addr``.
_GATED_LOOP = _BUFFERED.replace(
    "sky130_fd_sc_hd__inv_1 u_o (.A(q), .Y(addr));",
    "sky130_fd_sc_hd__or2_1 u_o (.A(q), .B(rd), .X(addr));",
)
_CUTS = {
    "uncut": {},
    "false_path_from": {"false_path_from": ["rd"]},
    "false_path_edges": {
        "false_path_edges": [{"port": "rd", "edge": edge} for edge in ("rise", "fall")]
    },
}


@_LIVE_ONLY
@pytest.mark.parametrize("cut", list(_CUTS.values()), ids=list(_CUTS))
def test_live_engine_derived_delay_loop_is_refused_under_a_false_path(tmp_path, cut):
    """A false path removes the loop from timing, not from the circuit."""
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 10.0,
        "input_delays": {"rd": dict(_AFTER_ADDR)},
        **cut,
    }
    with pytest.raises(PostRouteStaError) as exc:
        _run_verilog(tmp_path, "loop", _GATED_LOOP, constraints)
    assert "a combinational path runs from input port 'rd'" in str(exc.value)
    registered = _run_verilog(tmp_path, "registered", _BUFFERED, constraints)
    (record,) = registered["derived_input_delays"]
    assert record["max_ns"] > record["delay_ns"]


@_LIVE_ONLY
def test_live_engine_derived_delay_accepts_a_clock_named_unclocked(tmp_path):
    """The launch clock is read as a clock object, so its name is free; a
    path launched by no clock at all is still refused."""
    verilog = _BUFFERED.replace("wire clk,", "wire unclocked,").replace(
        ".A(clk)", ".A(unclocked)"
    )
    constraints = {
        "clock_port": "unclocked",
        "clock_period_ns": 10.0,
        "input_delays": {"rd": dict(_AFTER_ADDR)},
    }
    assert "wire unclocked," in verilog and "(clk)" not in verilog
    report = _run_verilog(tmp_path, "named", verilog, constraints)
    (record,) = report["derived_input_delays"]
    assert record["clock"] == "unclocked"
    assert record["max_ns"] > record["delay_ns"]
    bare = verilog.replace(".A(q), .Y(addr)", ".A(d_in), .Y(addr)")
    with pytest.raises(PostRouteStaError) as exc:
        _run_verilog(tmp_path, "bare", bare, constraints)
    for side in ("max", "min"):
        assert (
            f"its {side} path is launched with no clock, "
            "not by the entry's clock 'unclocked'"
        ) in str(exc.value)
