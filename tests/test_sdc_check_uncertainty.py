"""SDC drift check: clock uncertainty on every clock of the session (issue #10934)."""

from __future__ import annotations

import json

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from test_sdc_check import _block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PORT_CLOCKS = [{"port": "clk", "period_ns": 2.0}, {"port": "aux", "period_ns": 4.0}]
_SIDES = {"setup_ns": 0.1, "hold_ns": 0.04}
_CREATED = (
    "create_clock -period 2 [get_ports clk]\ncreate_clock -period 4 [get_ports aux]\n"
)
_CONSTRAINTS = {
    "clocks": _PORT_CLOCKS,
    "virtual_clocks": [{"name": "ext", "period_ns": 8.0}],
    "generated_clocks": [
        {"source": "clk", "pin": "div_ff/Q", "divide_by": 2},
        {"source": "aux", "pin": "div2/Q", "divide_by": 2, "name": "div"},
    ],
    "clock_uncertainty_ns": _SIDES,
}
#: Every clock the session creates, in creation order.
_DERATED = ["clk", "aux", "ext", "klt_gen_clk_0", "div"]


def _sdc(*clocks: str) -> str:
    """The port clocks plus both uncertainty sides for each of *clocks*."""
    return _CREATED + "".join(
        f"set_clock_uncertainty -{side[:-3]} {value} [get_clocks {clock}]\n"
        for clock in clocks
        for side, value in _SIDES.items()
    )


def _drift(tmp_path, sdc: str):
    """The uncertainty mismatches of *sdc* against a request that derates
    every clock of `_CONSTRAINTS`, and the whole drift block."""
    extras = post_route_sta._validate_clock_extras(_CONSTRAINTS)
    out = _block(
        tmp_path,
        sdc,
        clocks=_PORT_CLOCKS,
        clock_port="clk",
        clock_uncertainty={"setup_ns": 0.1, "hold_ns": 0.04},
        clock_extras=extras,
    )
    return [
        m for m in out["mismatches"] if m["command"] == "set_clock_uncertainty"
    ], out


def _omitted(*clocks: str) -> list[dict]:
    """Per clock, the record for each side the request derates it with and
    the SDC leaves alone."""
    return [
        {
            "command": "set_clock_uncertainty",
            "subject": clock,
            "sdc_value": None,
            "request_value": value,
            "bound": side[:-3],
        }
        for clock in clocks
        for side, value in _SIDES.items()
    ]


def test_same_value_on_every_clock_is_match(tmp_path):
    mismatches, out = _drift(tmp_path, _sdc(*_DERATED))
    assert mismatches == [] and out["unchecked"] == []
    assert out["status"] == "match"


@pytest.mark.parametrize("clock", _DERATED[1:])
def test_secondary_virtual_or_generated_clock_left_out_is_drift(tmp_path, clock):
    """A secondary port clock, a virtual clock and a generated clock under
    either name: the one the SDC omits is reported per side, and nothing
    else is."""
    mismatches, out = _drift(tmp_path, _sdc(*[c for c in _DERATED if c != clock]))
    assert mismatches == _omitted(clock)
    assert out["status"] == "drift"


def test_value_on_a_secondary_clock_is_compared(tmp_path):
    sdc = _sdc(*_DERATED).replace(
        "set_clock_uncertainty -setup 0.1 [get_clocks aux]",
        "set_clock_uncertainty -setup 0.2 [get_clocks aux]",
    )
    mismatches, out = _drift(tmp_path, sdc)
    (m,) = mismatches
    assert (m["subject"], m["bound"], m["sdc_value"], m["request_value"]) == (
        "aux",
        "setup",
        0.2,
        0.1,
    )
    assert m["line"] == 5 and out["status"] == "drift"


def test_clock_the_request_does_not_derate_stays_drift(tmp_path):
    """A clock no session creates gets no uncertainty from the request, so
    an SDC line that derates it is still a mismatch with a null request."""
    sdc = _sdc(*_DERATED) + "set_clock_uncertainty -setup 0.1 [get_clocks ghost]\n"
    mismatches, out = _drift(tmp_path, sdc)
    (m,) = mismatches
    assert (m["subject"], m["sdc_value"], m["request_value"], m["line"]) == (
        "ghost",
        0.1,
        None,
        13,
    )
    assert out["status"] == "drift"


def test_line_naming_no_clock_is_read_as_the_primary_clock(tmp_path):
    """As on a single-clock request: it covers the primary clock alone, so
    every other derated clock is still left out."""
    sdc = (
        _CREATED
        + "set_clock_uncertainty -setup 0.1\nset_clock_uncertainty -hold 0.04\n"
    )
    mismatches, out = _drift(tmp_path, sdc)
    assert mismatches == _omitted(*_DERATED[1:])
    assert out["status"] == "drift"


def test_request_without_extras_compares_the_primary_clock_alone(tmp_path):
    """``clock_extras`` omitted: the primary clock alone is derated, as
    every request was before, so a line on another clock has no request."""
    unc = "set_clock_uncertainty -setup 0.1 [get_clocks clk]\n"
    request = dict(
        clocks=_PORT_CLOCKS, clock_port="clk", clock_uncertainty={"setup_ns": 0.1}
    )
    ok = _block(tmp_path, _CREATED + unc, **request)
    assert ok["mismatches"] == [] and ok["status"] == "match"
    named = _block(
        tmp_path,
        _CREATED + unc + "set_clock_uncertainty -setup 0.1 [get_clocks aux]\n",
        **request,
    )
    assert [
        (m["subject"], m["sdc_value"], m["request_value"]) for m in named["mismatches"]
    ] == [("aux", 0.1, None)]


def test_run_sta_passes_every_session_clock_to_the_drift_check(tmp_path, monkeypatch):
    monkeypatch.setattr(post_route_sta, "_dispatch_sta", lambda **_: {"status": "ok"})
    (tmp_path / "top.def").write_text("# def\n", encoding="utf-8")
    (tmp_path / "c.sdc").write_text(_sdc("clk", "aux", "ext", "klt_gen_clk_0"))
    request = {
        "def": "top.def",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _CONSTRAINTS,
        "sdc_check": {"path": "c.sdc"},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    out = run_sta(str(path))["sdc_drift"]
    assert out["status"] == "drift"
    assert out["mismatches"] == _omitted("div")
