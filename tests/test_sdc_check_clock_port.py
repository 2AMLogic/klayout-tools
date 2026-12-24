"""SDC drift check: input delays on declared clock ports (issue #10687)."""

from __future__ import annotations

import json

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from test_sdc_check import _block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ONE_CLOCK = [{"port": "clk_a", "period_ns": 2.0}]
TWO_CLOCKS = [*ONE_CLOCK, {"port": "clk_b", "period_ns": 2.0}]
THREE_CLOCKS = [*TWO_CLOCKS, {"port": "clk_c", "period_ns": 2.0}]

ALL_INPUTS = "set_input_delay 0.5 -clock clk_a [all_inputs]"
_BOUNDS = [("", ("min", "max")), ("-max ", ("max",))]
# An entry that agrees with ALL_INPUTS on both bounds.
_AGREE = {"min_ns": 0.5, "max_ns": 0.5}


def _drift(tmp_path, lines, clocks=ONE_CLOCK, **kw):
    """The drift block for an SDC of one ``create_clock`` per port clock and
    then the I/O-delay ``lines``. ``kw`` overrides the ``0.5`` scalar input
    delay."""
    created = [f"create_clock -period 2 [get_ports {c['port']}]" for c in clocks]
    sdc = "".join(f"{line}\n" for line in [*created, *lines])
    kw.setdefault("input_delay_ns", 0.5)
    return _block(tmp_path, sdc, clocks=clocks, clock_port="clk_a", **kw)


def _left_out(port, side, value, line):
    """The record for a bound the SDC delays and the session leaves alone."""
    return {
        "command": "set_input_delay",
        "subject": port,
        "sdc_value": value,
        "request_value": None,
        "bound": side,
        "line": line,
    }


# (the port the explicit line names, the request it is declared on, and what
# keeps the other secondary port of a two-clock request out of the report)
_NAMED = [
    ("clk_a", ONE_CLOCK, {}),
    ("clk_a", TWO_CLOCKS, {"input_delays": {"clk_b": _AGREE}}),
    ("clk_b", TWO_CLOCKS, {}),
]


@pytest.mark.parametrize("value", [0.5, 1.5], ids=["equals-scalar", "other"])
@pytest.mark.parametrize("flag, bounds", _BOUNDS, ids=["both", "max"])
@pytest.mark.parametrize(
    "port, clocks, kw", _NAMED, ids=["one-clock-primary", "primary", "secondary"]
)
def test_input_delay_naming_a_clock_port_without_entry_is_drift(
    tmp_path, clocks, port, kw, value, flag, bounds
):
    out = _drift(
        tmp_path,
        [ALL_INPUTS, f"set_input_delay {value} -clock clk_a {flag}[get_ports {port}]"],
        clocks,
        **kw,
    )
    assert out["status"] == "drift"
    explicit = [_left_out(port, side, value, len(clocks) + 2) for side in bounds]
    # A secondary port keeps the [all_inputs] report for a bound the explicit
    # line does not set.
    wildcard = [
        _left_out(port, side, 0.5, len(clocks) + 1)
        for side in ("min", "max")
        if side not in bounds and port != "clk_a"
    ]
    assert out["mismatches"] == explicit + wildcard


def test_input_delay_on_clock_port_with_entry_compares_the_entry(tmp_path):
    kw = {"input_delays": {"clk_b": _AGREE}}
    lines = [ALL_INPUTS, "set_input_delay 1.5 -clock clk_a [get_ports clk_b]"]
    out = _drift(tmp_path, lines, TWO_CLOCKS, **kw)
    assert out["status"] == "drift"
    assert {m["request_value"] for m in out["mismatches"]} == {0.5}
    assert [
        (m["subject"], m["bound"], m["sdc_value"], m["line"])
        for m in out["mismatches"]
        if "line" in m
    ] == [("clk_b", side, 1.5, len(TWO_CLOCKS) + 2) for side in ("min", "max")]
    lines[1] = "set_input_delay 0.5 -clock clk_a [get_ports clk_b]"
    out = _drift(tmp_path, lines, TWO_CLOCKS, **kw)
    assert out["status"] == "match"
    assert out["mismatches"] == []


@pytest.mark.parametrize("flag, bounds", _BOUNDS, ids=["both", "max"])
def test_all_inputs_reports_each_secondary_clock_port_left_out(tmp_path, flag, bounds):
    out = _drift(
        tmp_path,
        [f"set_input_delay 0.5 -clock clk_a {flag}[all_inputs]"],
        THREE_CLOCKS,
    )
    assert out["status"] == "drift"
    # A -max line leaves the scalar's min bound out of the SDC altogether.
    unbound = [
        {
            "command": "set_input_delay",
            "subject": "*",
            "sdc_value": None,
            "request_value": 0.5,
            "bound": side,
        }
        for side in ("min", "max")
        if side not in bounds
    ]
    left_out = [
        _left_out(port, side, 0.5, len(THREE_CLOCKS) + 1)
        for port in ("clk_b", "clk_c")
        for side in bounds
    ]
    assert out["mismatches"] == left_out + unbound


@pytest.mark.parametrize("explicit_first", [True, False], ids=["first", "last"])
def test_explicit_line_replaces_the_all_inputs_report_for_its_bound(
    tmp_path, explicit_first
):
    explicit = "set_input_delay 1.5 -clock clk_a -max [get_ports clk_b]"
    lines = [explicit, ALL_INPUTS] if explicit_first else [ALL_INPUTS, explicit]
    first = len(TWO_CLOCKS) + 1
    wildcard_line, explicit_line = (
        (first + 1, first) if explicit_first else (first, first + 1)
    )
    out = _drift(tmp_path, lines, TWO_CLOCKS)
    assert out["status"] == "drift"
    assert out["mismatches"] == [
        _left_out("clk_b", "max", 1.5, explicit_line),
        _left_out("clk_b", "min", 0.5, wildcard_line),
    ]


def test_all_inputs_with_one_port_clock_is_match(tmp_path):
    out = _drift(tmp_path, [ALL_INPUTS])
    assert out["status"] == "match"
    assert out["mismatches"] == []


@pytest.mark.parametrize("explicit", [False, True], ids=["entry", "entry-and-line"])
def test_all_inputs_is_match_when_each_secondary_port_has_an_agreeing_entry(
    tmp_path, explicit
):
    lines = [ALL_INPUTS]
    if explicit:
        lines.append("set_input_delay 0.5 -clock clk_a [get_ports clk_b]")
    out = _drift(
        tmp_path,
        lines,
        THREE_CLOCKS,
        input_delays={"clk_b": _AGREE, "clk_c": _AGREE},
    )
    assert out["status"] == "match"
    assert out["mismatches"] == []


@pytest.mark.parametrize("clocks", [ONE_CLOCK, TWO_CLOCKS], ids=["one", "two"])
def test_output_delay_comparison_is_unchanged(tmp_path, clocks):
    lines = [
        "set_output_delay 0.5 -clock clk_a [all_outputs]",
        "set_output_delay 0.5 -clock clk_a [get_ports clk_a]",
        "set_output_delay 0.5 -clock clk_a [get_ports clk_b]",
    ]
    kw = {"input_delay_ns": None, "output_delay_ns": 0.5}
    match = _drift(tmp_path, lines, clocks, **kw)
    assert match["status"] == "match"
    assert match["mismatches"] == []
    lines[2] = "set_output_delay 1.5 -clock clk_a [get_ports clk_b]"
    drift = _drift(tmp_path, lines, clocks, **kw)
    assert [
        (m["command"], m["subject"], m["sdc_value"], m["request_value"])
        for m in drift["mismatches"]
    ] == [("set_output_delay", "clk_b", 1.5, 0.5)] * 2


def test_run_sta_passes_every_port_clock_to_the_drift_check(tmp_path, monkeypatch):
    monkeypatch.setattr(post_route_sta, "_dispatch_sta", lambda **_: {"status": "ok"})
    (tmp_path / "top.def").write_text("# def\n", encoding="utf-8")
    (tmp_path / "c.sdc").write_text(
        "create_clock -name clk_a -period 2 [get_ports clk_a]\n"
        "create_clock -name clk_b -period 2 [get_ports clk_b]\n"
        "set_input_delay 0.5 -clock clk_a [all_inputs]\n",
        encoding="utf-8",
    )
    request = {
        "def": "top.def",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {"clocks": TWO_CLOCKS, "input_delay_ns": 0.5},
        "sdc_check": {"path": "c.sdc"},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    out = run_sta(str(path))["sdc_drift"]
    assert out["status"] == "drift"
    assert out["mismatches"] == [
        _left_out("clk_b", "min", 0.5, 3),
        _left_out("clk_b", "max", 0.5, 3),
    ]
