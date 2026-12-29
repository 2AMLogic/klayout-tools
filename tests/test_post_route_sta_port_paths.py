"""``klt sta``'s ``port_paths``: the per-port row parser (issue #3042) and the
arrival, transition, slew and launch clock of the path end behind each record
(issue #11786). The module is ``klayout_tools/post_route_sta_port_paths.py``;
the ``run_sta`` wiring tests stay in ``test_post_route_sta.py``."""

from __future__ import annotations

import shutil
import subprocess

import pytest

from klayout_tools import post_route_sta
from klayout_tools import post_route_sta_port_paths as port_paths
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _WORST_PATH_CAPTURES,
    _direct_port_rows,
    _port_block,
    _write,
    _write_request,
)


def test_parse_port_paths_matches_direct_engine_values():
    direct = _WORST_PATH_CAPTURES["direct_queries"]["tt_025C_1v80"]["from"]
    stdout = _port_block(*_direct_port_rows("a_in"), *_direct_port_rows("b_in"))

    result = post_route_sta._port_paths(stdout, ["a_in", "b_in"])

    assert list(result) == ["a_in", "b_in"]
    for port in ("a_in", "b_in"):
        entry = result[port]
        assert entry["direction"] == "input"
        for side, key in (("setup", "max"), ("hold", "min")):
            role, slack_s, endpoint = direct[port][key]
            record = entry[side]
            assert record["status"] == "ok"
            assert record["engine_check_role"] == role
            assert record["startpoint"] == port
            assert record["endpoint"] == endpoint
            assert record["slack_ns"] == round(slack_s * 1e9, 5)
            assert record["consistent_with_aggregate"] is None
    assert result["a_in"]["hold"]["slack_ns"] == pytest.approx(0.33, abs=0.01)
    assert result["b_in"]["hold"]["slack_ns"] == pytest.approx(0.08, abs=0.01)


def test_parse_port_paths_side_without_constrained_path_is_no_paths():
    # `bus[1]` has a min-only delay: the engine reports no setup path at all.
    stdout = _port_block(*_direct_port_rows("bus[1]"))

    entry = post_route_sta._port_paths(stdout, ["bus[1]"])["bus[1]"]

    assert entry["setup"] == {
        **post_route_sta._empty_path_record("no_paths", None),
        **port_paths.PORT_ARRIVAL_FIELDS,
    }
    assert entry["hold"]["status"] == "ok"
    assert entry["hold"]["slack_ns"] < 0


def test_parse_port_paths_output_port_reports_path_to_it():
    stdout = _port_block(
        "DIR\tq_a\toutput",
        "PATH\tq_a\tmax\toutput setup\t1.5e-09\tff_a/CLK\tq_a",
    )

    entry = post_route_sta._port_paths(stdout, ["q_a"])["q_a"]

    assert entry["direction"] == "output"
    assert entry["setup"]["endpoint"] == "q_a"
    assert entry["setup"]["check_type"] == "output_setup"
    assert entry["hold"]["status"] == "no_paths"


def test_parse_port_paths_inout_takes_minimum_over_both_directions():
    stdout = _port_block(
        "DIR\tio\tbidirect",
        "PATH\tio\tmax\tsetup\t2e-09\tio\tff/D",
        "PATH\tio\tmax\toutput setup\t5e-10\tff/CLK\tio",
        "PATH\tio\tmin\thold\t1e-10\tio\tff/D",
    )

    entry = post_route_sta._port_paths(stdout, ["io"])["io"]

    assert entry["direction"] == "inout"
    assert (entry["setup"]["startpoint"], entry["setup"]["endpoint"]) == (
        "ff/CLK",
        "io",
    )
    assert entry["setup"]["slack_ns"] == 0.5
    assert entry["hold"]["startpoint"] == "io"


def test_parse_port_paths_engine_error_is_unavailable_for_that_port_only():
    stdout = _port_block(
        "warning: something unrelated",
        *_direct_port_rows("a_in"),
        "ERROR\tb_in\tboom",
    )

    result = post_route_sta._port_paths(stdout, ["a_in", "b_in", "c_in"])

    assert result["a_in"]["setup"]["status"] == "ok"
    for side in ("setup", "hold"):
        assert result["b_in"][side]["status"] == "unavailable"
        assert "boom" in result["b_in"][side]["reason"]
        assert result["b_in"][side]["startpoint"] is None
        assert result["c_in"][side]["status"] == "unavailable"
    assert result["b_in"]["direction"] is None


@pytest.mark.parametrize(
    "row",
    [
        "PATH\ta_in\tmax\tsetup\tnotanumber\ta_in\tff/D",
        "PATH\ta_in\tmax\tsetup\tinf\ta_in\tff/D",
        "PATH\ta_in\tbogus\tsetup\t1e-9\ta_in\tff/D",
        "PATH\ta_in\tmax\tsetup\t1e-9\ta_in",
    ],
)
def test_parse_port_paths_malformed_row_is_unavailable(row):
    stdout = _port_block("DIR\ta_in\tinput", row)
    entry = post_route_sta._port_paths(stdout, ["a_in"])["a_in"]
    assert entry["setup"]["status"] == "unavailable"
    assert entry["hold"]["status"] == "unavailable"


def test_parse_port_paths_absent_block_is_unavailable_for_every_port():
    result = post_route_sta._port_paths("no markers here\n", ["a_in", "b_in"])
    assert all(
        entry[side]["status"] == "unavailable"
        for entry in result.values()
        for side in ("setup", "hold")
    )


# -- issue #11786: the arrival side of the minimum-slack path end ------------ #

_FIELDS = tuple(port_paths.PORT_ARRIVAL_FIELDS)


def _block(*rows: str) -> str:
    """A marker block of complete rows, unlike ``_port_block``, which pads."""
    return "\n".join(
        [port_paths._PORT_PATHS_BEGIN, *rows, port_paths._PORT_PATHS_END, ""]
    )


def _hex(text: str) -> str:
    return text.encode().hex()


def _row(side: str, slack_s: str, *arrival: str, start: str = "p", end: str = "ff/D"):
    """One ``PATH`` row; the clock and tag columns are given as plain text."""
    columns = [*arrival[:3], *map(_hex, arrival[3:])]
    return "\t".join(["PATH", "p", side, "setup", slack_s, start, end, *columns])


def _values(record: dict) -> tuple:
    return tuple(record[field] for field in _FIELDS)


def test_arrival_fields_come_from_the_minimum_slack_path_end():
    """An ``inout`` port with ends from both directions and two path groups:
    each record takes all five values from the one end with its slack."""
    stdout = _block(
        "DIR\tp\tbidirect",
        _row("max", "3e-9", "1e-9", "^", "1e-11", "a", "1 s ^max a ^ x"),
        _row("max", "1e-9", "2e-9", "v", "2e-11", "b", "2 s vmax b v x"),
        _row("max", "2e-9", "3e-9", "^", "3e-11", "c", "3 s ^max c ^ x"),
        _row("min", "5e-10", "4e-9", "^", "4e-11", "d", "4 s ^min d v x"),
        _row("min", "7e-10", "5e-9", "v", "5e-11", "e", "5 s vmin e ^ x"),
    )

    entry = post_route_sta._port_paths(stdout, ["p"])["p"]

    assert entry["setup"]["slack_ns"] == 1.0
    assert _values(entry["setup"]) == (2.0, "fall", 0.02, "b", "fall")
    assert entry["hold"]["slack_ns"] == 0.5
    assert _values(entry["hold"]) == (4.0, "rise", 0.04, "d", "fall")


def test_values_the_engine_cannot_give_are_null_and_keep_the_slack():
    stdout = _block(
        "DIR\tp\tinput",
        _row("max", "1e-9", "", "", "", "", ""),
        # An unclocked launch: timed, with no clock and so no clock edge.
        _row("min", "1e-9", "1.1e-11", "^", "0.0", "", ""),
    )

    entry = post_route_sta._port_paths(stdout, ["p"])["p"]

    assert entry["setup"]["status"] == "ok"
    assert entry["setup"]["slack_ns"] == 1.0
    assert _values(entry["setup"]) == (None, None, None, None, None)
    # A measured zero slew stays 0.0; only an absent value is null.
    assert _values(entry["hold"]) == (0.011, "rise", 0.0, None, None)


@pytest.mark.parametrize("text", ["1e+30", "-1e+30", "inf", "nan", "NULL"])
def test_engine_sentinel_or_unreadable_time_is_null(text):
    stdout = _block("DIR\tp\tinput", _row("max", "1e-9", text, "x", text, "", ""))

    record = post_route_sta._port_paths(stdout, ["p"])["p"]["setup"]

    assert record["status"] == "ok"
    assert (record["arrival_ns"], record["arrival_edge"], record["slew_ns"]) == (
        None,
        None,
        None,
    )


@pytest.mark.parametrize(
    ("tag", "clock", "edge"),
    [
        # Tag strings as OpenROAD 26Q3-1510 prints them.
        ("35 default vmax clk ^ clk_src clk crpr_pin null", "clk", "rise"),
        ("53 default ^min clk v clk_src clk crpr_pin null", "clk", "fall"),
        # A virtual clock has no `clk_src`.
        ("43 default vmax vclk ^ crpr_pin null", "vclk", "rise"),
        ("9 default vmax clk[0] v clk_src clk\\[0\\] crpr_pin null", "clk[0]", "fall"),
        # Anything else is null: an unexpected shape, or the clock name found
        # only further on, in an exception's selection.
        ("default unclocked", "clk", None),
        ("7 default ^max other ^ crpr_pin null Filter -from {clk v}", "clk", None),
    ],
)
def test_launch_clock_edge_is_read_from_the_path_tag(tag, clock, edge):
    assert port_paths._launch_clock_edge(tag, clock) == edge


def test_no_paths_and_unavailable_records_have_null_arrival_fields():
    stdout = _block(
        "DIR\tp\tinput",
        _row("max", "1e-9", "1e-9", "^", "1e-11", "clk", "1 s ^max clk ^"),
        "ERROR\tq\tboom",
    )

    result = post_route_sta._port_paths(stdout, ["p", "q"])

    for record, status in (
        (result["p"]["hold"], "no_paths"),
        (result["q"]["setup"], "unavailable"),
        (result["q"]["hold"], "unavailable"),
    ):
        assert record["status"] == status
        assert _values(record) == (None, None, None, None, None)


def test_path_row_without_its_arrival_columns_is_unavailable():
    row = _row("max", "1e-9")
    stdout = _block("DIR\tp\tinput", row)

    record = post_route_sta._port_paths(stdout, ["p"])["p"]["setup"]

    assert record["status"] == "unavailable"
    assert record["reason"] == f"malformed port path record: {row!r}"


def test_only_a_report_ports_session_defines_the_arrival_proc():
    assert port_paths._port_path_lines(None) == []
    assert "proc klt_port_arrival {pe side} {" in port_paths._port_path_lines(["a"])


#: Engine commands for one input port ``p`` whose path ends are the command
#: ``pe``; ``$broken`` names the one engine call that raises.
_TCL_ENGINE_STUBS = r"""
proc get_ports {name} { return port }
proc get_property {object property} {
    fail $property
    switch $property {
        direction { return input }
        startpoint_clock { return $::launch }
        default { return $property }
    }
}
proc get_full_name {object} { return $object }
proc find_timing_paths {args} { return pe }
proc klt_note_path_pins {path_end} {}
proc fail {name} { if {$name eq $::broken} { error "no $name" } }
proc pe {method} {
    fail $method
    switch $method {
        check_role { return setup }
        slack { return 1e-9 }
        data_arrival_time { return 2e-9 }
        end_transition { return v }
        vertex { return vertex }
        path { return path }
    }
}
proc vertex {method rf side} {
    fail $method
    return [expr {$rf eq "fall" ? 3e-11 : 9e-11}]
}
proc path {method} {
    fail $method
    return "1 default vmax $::launch ^\tclk_src"
}
"""


def _run_port_tcl(tmp_path, broken: str, launch: str = "clk") -> str:
    """Stdout of the generated port block under a real ``tclsh``."""
    tclsh = shutil.which("tclsh")
    if tclsh is None:
        pytest.skip("needs tclsh")
    script = tmp_path / "ports.tcl"
    script.write_text(
        f"set broken {{{broken}}}\nset launch {launch}\n{_TCL_ENGINE_STUBS}"
        + "\n".join(port_paths._port_path_lines(["p"])),
        encoding="utf-8",
    )
    done = subprocess.run([tclsh, str(script)], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.parametrize(
    ("broken", "launch", "expected"),
    [
        ("", "clk", (2.0, "fall", 0.03, "clk", "rise")),
        ("", "NULL", (2.0, "fall", 0.03, None, None)),
        ("data_arrival_time", "clk", (None, "fall", 0.03, "clk", "rise")),
        # Without the transition there is no slew to pick either.
        ("end_transition", "clk", (2.0, None, None, "clk", "rise")),
        ("vertex", "clk", (2.0, "fall", None, "clk", "rise")),
        ("slew", "clk", (2.0, "fall", None, "clk", "rise")),
        ("startpoint_clock", "clk", (2.0, "fall", 0.03, None, None)),
        ("tag", "clk", (2.0, "fall", 0.03, "clk", None)),
    ],
)
def test_one_failing_engine_call_nulls_only_its_own_values(
    tmp_path, broken, launch, expected
):
    stdout = _run_port_tcl(tmp_path, broken, launch)
    record = post_route_sta._port_paths(stdout, ["p"])["p"]["setup"]

    assert (record["status"], record["slack_ns"]) == ("ok", 1.0)
    assert _values(record) == expected


@pytest.mark.parametrize("column", ["zz", "ff", "abc"])
def test_undecodable_clock_column_is_null(column):
    row = f"PATH\tp\tmax\tsetup\t1e-9\tp\tff/D\t1e-9\t^\t0\t{column}\t{column}"
    stdout = _block("DIR\tp\tinput", row)

    record = post_route_sta._port_paths(stdout, ["p"])["p"]["setup"]

    assert record["status"] == "ok"
    assert (record["launch_clock"], record["launch_clock_edge"]) == (None, None)


# -- live engine -------------------------------------------------------------- #

#: Ports whose launch edge is not the plain "rise of the clock at time 0":
#: `q_n` launches through a clock inverter, `q_s` on a 6 ns clock captured by
#: the 4 ns one. `a_in` ends in two path groups, `io` is an `inout`, and
#: `u_in` has no input delay, so `u_out`'s path is unclocked.
_NETLIST = """module top (input clk, input clk2, input a_in, input s_in,
            input u_in, input oe, inout io, output q_a, output q_n,
            output q_s, output u_out);
  wire na, clkb;
  sky130_fd_sc_hd__buf_1 u_b (.A(a_in), .X(na));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(na), .Q(q_a));
  sky130_fd_sc_hd__clkinv_1 u_ci (.A(clk), .Y(clkb));
  sky130_fd_sc_hd__dfxtp_1 ff_n (.CLK(clkb), .D(a_in), .Q(q_n));
  sky130_fd_sc_hd__dfxtp_1 ff_2 (.CLK(clk2), .D(na), .Q());
  sky130_fd_sc_hd__dfxtp_1 ff_s (.CLK(clk2), .D(s_in), .Q(q_s));
  sky130_fd_sc_hd__inv_2 u_u (.A(u_in), .Y(u_out));
  sky130_fd_sc_hd__ebufn_1 u_t (.A(q_a), .TE_B(oe), .Z(io));
  sky130_fd_sc_hd__dfxtp_1 ff_io (.CLK(clk), .D(io), .Q());
endmodule
"""

_PORTS = {"a_in", "s_in", "u_in", "oe", "io", "q_a", "q_n", "q_s", "u_out"}
_REPORTED = ["a_in", "io", "q_a", "q_n", "q_s", "u_out"]


def _live_request(folder, *, bounded, **constraints):
    delay = {"min_ns": 0.5, "max_ns": 0.5}
    load = {"min_ns": 0.2, "max_ns": 0.2}
    path_delays = [{"from_port": "u_in", "to_port": "u_out", "max": 3.0}]
    if bounded:
        path_delays.append({"from": "ff_n", "to_port": "q_n", "max": 0.8})
    _write(folder / "top.v", _NETLIST)
    return _write_request(
        folder / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            "constraints": {
                "clocks": [
                    {"port": "clk", "period_ns": 4.0},
                    {"port": "clk2", "period_ns": 6.0},
                ],
                "input_delays": {port: delay for port in ("a_in", "s_in", "oe", "io")},
                "output_delays": {port: load for port in ("q_a", "q_n", "q_s", "io")},
                "input_transition_ns": 0.1,
                "path_delays": path_delays,
                "report_ports": _REPORTED,
                **constraints,
            },
        },
    )


def _selection(record: dict) -> dict:
    """The ``report_paths`` entry naming the same ends and end transition."""
    start, end = record["startpoint"], record["endpoint"]
    return {
        **({"from_port": start} if start in _PORTS else {"from": start.split("/")[0]}),
        **({"to_port": end} if end in _PORTS else {"to": end}),
        "to_edge": record["arrival_edge"],
        "max_paths": 1,
    }


@_LIVE_ONLY
@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("bounded", [False, True], ids=["clock-relative", "max-delay"])
def test_live_engine_port_arrival_matches_report_paths(tmp_path, bounded):
    """Issue #11786: each record's ``arrival_ns`` / ``slew_ns`` is the last
    stage of the equivalent ``report_paths`` query's one path."""
    report = run_sta(_live_request(tmp_path, bounded=bounded), pdk_variant="sky130A")
    records = {
        (port, side): report["port_paths"][port][side]
        for port in _REPORTED
        for side in ("setup", "hold")
    }
    timed = {key: rec for key, rec in records.items() if rec["status"] == "ok"}

    again = run_sta(
        _live_request(
            tmp_path,
            bounded=bounded,
            report_paths=[_selection(r) for r in timed.values()],
        ),
        pdk_variant="sky130A",
    )

    # `u_out` has only a `set_max_delay`, so no hold path.
    assert set(records) - set(timed) == {("u_out", "hold")}
    assert _values(records["u_out", "hold"]) == (None, None, None, None, None)
    for ((port, side), record), selected in zip(
        timed.items(), again["selected_paths"], strict=True
    ):
        (path,) = selected["worst_paths"][side]
        last = path["stages"]["stages"][-1]
        assert last["pin"] == record["endpoint"], (port, side)
        assert path["slack_ns"] == record["slack_ns"], (port, side)
        assert record["arrival_ns"] == pytest.approx(last["path_ns"], abs=1e-5)
        assert record["slew_ns"] == pytest.approx(last["slew_ns"], abs=1e-6)

    clocks = {
        key: (rec["launch_clock"], rec["launch_clock_edge"])
        for key, rec in timed.items()
    }
    assert clocks["q_a", "setup"] == ("clk", "rise")
    assert clocks["q_n", "setup"] == ("clk", "fall")
    assert clocks["q_s", "setup"] == ("clk2", "rise")
    assert clocks["u_out", "setup"] == (None, None)
    # The max delay measures from the falling edge at 2 ns, so its time drops out.
    q_n_arrival = timed["q_n", "setup"]["arrival_ns"]
    if bounded:
        assert 0.0 < q_n_arrival < 0.8
    else:
        assert 2.0 < q_n_arrival < 3.0
    assert 6.0 < timed["q_s", "setup"]["arrival_ns"] < 7.0
    assert 0.5 < timed["a_in", "hold"]["arrival_ns"] < 1.0
    assert timed["a_in", "hold"]["slew_ns"] > 0
