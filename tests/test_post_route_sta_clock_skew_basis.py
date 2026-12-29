"""``klt sta``'s ``clock_skew_basis`` (issue #11856).

``report_clock_skew_metric`` propagates the clock network whichever clock mode
the session is in, so the response has to say whether the slacks beside
``clock_skew_ns`` were timed with that network.
"""

from __future__ import annotations

import pytest

from klayout_tools.cli import sta_cmd
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _STA_METRICS,
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _stub_openroad_success,
    _write,
    _write_request,
)

_NOT_IN_SLACKS = "propagated_not_in_slacks"
_IN_SLACKS = "propagated_in_slacks"
_PROPAGATED = {
    "clock_port": "clk",
    "clock_period_ns": 1.1,
    "propagated_clock": True,
}
_MODES = pytest.mark.parametrize(
    ("setup", "overrides", "clock_mode", "basis"),
    [
        (_setup_verilog_success_env, {}, "ideal", _NOT_IN_SLACKS),
        (_setup_success_env, {}, "ideal", _NOT_IN_SLACKS),
        (_setup_success_env, {"constraints": _PROPAGATED}, "propagated", _IN_SLACKS),
    ],
    ids=["verilog-ideal", "def-ideal", "def-propagated"],
)


def _skew_lines(report: dict, capsys) -> list[str]:
    sta_cmd._print_text(report)
    return [
        line.strip()
        for line in capsys.readouterr().out.splitlines()
        if line.strip().startswith("clock_skew_ns:")
    ]


def _expected_line(value: object, basis: str | None) -> str:
    caveat = sta_cmd.IDEAL_CLOCK_SKEW_CAVEAT if basis == _NOT_IN_SLACKS else ""
    return f"clock_skew_ns: {value}{caveat}"


@_MODES
def test_skew_keeps_its_value_and_states_its_basis(
    tmp_path, monkeypatch, capsys, setup, overrides, clock_mode, basis
):
    request_path = setup(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    assert report["clock_mode"] == clock_mode
    assert report["clock_skew_ns"] == 0.021
    assert report["clock_skew_basis"] == basis
    assert _skew_lines(report, capsys) == [_expected_line(0.021, basis)]


@pytest.mark.parametrize(
    ("constraints", "basis"),
    [(None, _NOT_IN_SLACKS), (_PROPAGATED, _IN_SLACKS)],
    ids=["ideal", "propagated"],
)
def test_every_corner_entry_states_its_basis(
    tmp_path, monkeypatch, capsys, constraints, basis
):
    overrides = {} if constraints is None else {"constraints": constraints}
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    assert [entry["clock_skew_basis"] for entry in report["corners"]] == [basis] * 2
    assert _skew_lines(report, capsys) == [_expected_line(0.021, basis)] * 2


@_MODES
def test_no_skew_metric_means_no_basis(
    tmp_path, monkeypatch, capsys, setup, overrides, clock_mode, basis
):
    request_path = setup(tmp_path, monkeypatch, **overrides)
    metrics = {k: v for k, v in _STA_METRICS.items() if k != "clock__skew__setup"}
    _stub_openroad_success(monkeypatch, metrics=metrics)

    report = run_sta(request_path)

    assert report["clock_skew_ns"] is None
    assert report["clock_skew_basis"] is None
    assert _skew_lines(report, capsys) == ["clock_skew_ns: None"]


def _gated_netlist(sinks: int) -> str:
    """A clock gate driving *sinks* flops, fed by one flop wired to ``clk``."""
    lines = [
        "module top(clk, en, d, q);",
        "  input clk, en, d;",
        "  output q;",
        "  wire gclk, n0;",
        "  sky130_fd_sc_hd__dfxtp_1 src(.CLK(clk), .D(d), .Q(n0));",
        "  sky130_fd_sc_hd__dlclkp_1 cg(.CLK(clk), .GATE(en), .GCLK(gclk));",
    ]
    for i in range(sinks):
        q = "q" if i == 0 else f"q{i}"
        if i:
            lines.append(f"  wire {q};")
        lines.append(f"  sky130_fd_sc_hd__dfxtp_1 f{i}(.CLK(gclk), .D(n0), .Q({q}));")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


@_LIVE_ONLY
def test_live_gated_ideal_clock_skew_is_not_in_the_slacks(tmp_path):
    """The engine reports the gate's delay as skew while the path it times
    carries none of it: the setup slack still covers nearly the whole period."""
    _write(tmp_path / "gated.v", _gated_netlist(64))
    request = {
        "verilog": "gated.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {
            "clock_port": "clk",
            "clock_period_ns": 10,
            "input_delay_ns": 0,
            "output_delay_ns": 0,
        },
    }
    request_path = _write_request(tmp_path / "request.json", request)

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["clock_mode"] == "ideal"
    assert report["clock_skew_ns"] > 0.5
    assert report["clock_skew_basis"] == _NOT_IN_SLACKS
