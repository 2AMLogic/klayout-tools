"""SDC drift check: a one-bound entry against an all-ports line (issue #10863)."""

from __future__ import annotations

import pytest

from test_sdc_check import _block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ONE_CLOCK = [{"port": "clk_a", "period_ns": 2.0}]
TWO_CLOCKS = [*ONE_CLOCK, {"port": "clk_b", "period_ns": 2.0}]

# (request scalar, request map, SDC command, its all-ports getter, a port)
_DIRECTIONS = [
    ("input_delay_ns", "input_delays", "set_input_delay", "[all_inputs]", "d0"),
    ("output_delay_ns", "output_delays", "set_output_delay", "[all_outputs]", "q0"),
]
# (the key the entry gives, the bound it omits, the SDC flag that sets only it)
_BOUNDS = [("max_ns", "min", " -max"), ("min_ns", "max", " -min")]


def _drift(tmp_path, direction, lines, clocks=ONE_CLOCK, **kw):
    """The drift block for an SDC of one ``create_clock`` per port clock and
    then the I/O-delay ``lines``, on a request whose ``direction`` scalar is
    ``0.5``."""
    scalar, field, _command, _all_ports, _port = direction
    created = [f"create_clock -period 2 [get_ports {c['port']}]" for c in clocks]
    sdc = "".join(f"{line}\n" for line in [*created, *lines])
    kw.setdefault(scalar, 0.5)
    return _block(tmp_path, sdc, clocks=clocks, clock_port="clk_a", **kw)


def _left_out(command, port, side, value, line):
    """The record for a bound the SDC delays and the session leaves alone."""
    return {
        "command": command,
        "subject": port,
        "sdc_value": value,
        "request_value": None,
        "bound": side,
        "line": line,
    }


@pytest.mark.parametrize("direction", _DIRECTIONS, ids=["input", "output"])
@pytest.mark.parametrize(
    "given, omitted, flag", _BOUNDS, ids=["max-entry", "min-entry"]
)
def test_all_ports_line_reports_the_bound_an_entry_omits(
    tmp_path, direction, given, omitted, flag
):
    _scalar, field, command, all_ports, port = direction
    line = f"{command} 0.5 -clock clk_a {all_ports}"
    out = _drift(tmp_path, direction, [line], **{field: {port: {given: 0.5}}})
    assert out["status"] == "drift"
    assert out["mismatches"] == [_left_out(command, port, omitted, 0.5, 2)]
    assert out["unchecked_supported_count"] == 0


@pytest.mark.parametrize(
    "given, omitted, flag", _BOUNDS, ids=["max-entry", "min-entry"]
)
def test_secondary_clock_port_entry_is_reported_too(tmp_path, given, omitted, flag):
    out = _drift(
        tmp_path,
        _DIRECTIONS[0],
        ["set_input_delay 0.5 -clock clk_a [all_inputs]"],
        TWO_CLOCKS,
        input_delays={"clk_b": {given: 0.5}},
    )
    assert out["status"] == "drift"
    assert out["mismatches"] == [
        _left_out("set_input_delay", "clk_b", omitted, 0.5, len(TWO_CLOCKS) + 1)
    ]


# (the entry, what the all-ports line adds to its command, the bounds of the
# scalar's "*" records -- a -max line leaves the scalar's min bound out)
_AGREEING = [
    ({"min_ns": 0.5, "max_ns": 0.5}, "", []),
    ({"max_ns": 0.5}, " -max", ["min"]),
    ({"min_ns": 0.5}, " -min", ["max"]),
]


@pytest.mark.parametrize("direction", _DIRECTIONS, ids=["input", "output"])
@pytest.mark.parametrize(
    "entry, extra, unbound", _AGREEING, ids=["both-bounds", "max-line", "min-line"]
)
def test_no_record_for_the_port_when_nothing_is_left_out(
    tmp_path, direction, entry, extra, unbound
):
    _scalar, field, command, all_ports, port = direction
    line = f"{command} 0.5 -clock clk_a{extra} {all_ports}"
    out = _drift(tmp_path, direction, [line], **{field: {port: entry}})
    assert [(m["subject"], m["bound"]) for m in out["mismatches"]] == [
        ("*", side) for side in unbound
    ]


@pytest.mark.parametrize("explicit_first", [True, False], ids=["first", "last"])
@pytest.mark.parametrize("direction", _DIRECTIONS, ids=["input", "output"])
def test_explicit_line_for_the_omitted_bound_is_reported_once(
    tmp_path, direction, explicit_first
):
    _scalar, field, command, all_ports, port = direction
    wildcard = f"{command} 0.5 -clock clk_a {all_ports}"
    explicit = f"{command} 0.3 -clock clk_a -min [get_ports {port}]"
    lines = [explicit, wildcard] if explicit_first else [wildcard, explicit]
    out = _drift(tmp_path, direction, lines, **{field: {port: {"max_ns": 0.5}}})
    assert out["status"] == "drift"
    assert out["mismatches"] == [
        _left_out(command, port, "min", 0.3, 2 if explicit_first else 3)
    ]


def test_all_inputs_reports_omitted_bounds_per_line_with_mixed_entries(tmp_path):
    clocks = [*TWO_CLOCKS, {"port": "clk_c", "period_ns": 2.0}]
    command = "set_input_delay"
    out = _drift(
        tmp_path,
        _DIRECTIONS[0],
        [
            f"{command} 0.5 -clock clk_a [all_inputs]",
            f"{command} 0.3 -clock clk_a -max [get_ports d0]",
            f"{command} 0.5 -clock clk_a -max [all_inputs]",
        ],
        clocks,
        input_delays={"d0": {"min_ns": 0.5}, "clk_c": {"min_ns": 0.5}},
    )
    assert out["status"] == "drift"
    assert out["mismatches"] == [
        _left_out(command, "d0", "max", 0.3, 5),
        _left_out(command, "clk_b", "min", 0.5, 4),
        _left_out(command, "clk_b", "max", 0.5, 4),
        _left_out(command, "clk_c", "max", 0.5, 4),
        _left_out(command, "clk_b", "max", 0.5, 6),
        _left_out(command, "clk_c", "max", 0.5, 6),
    ]


def test_derived_entry_is_applied_so_no_bound_is_left_out(tmp_path):
    """Issue #10952: the session delays a derived port itself, so the all-ports
    line leaves neither of its bounds unapplied."""
    out = _drift(
        tmp_path,
        _DIRECTIONS[0],
        ["set_input_delay 0.5 -clock clk_a [all_inputs]"],
        input_delays={"d0": {"after_port": "q0", "delay_ns": 0.25}},
    )
    assert out["mismatches"] == []
    assert [row["subject"] for row in out["not_compared"]] == ["d0"]
