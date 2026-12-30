"""Tests for `klt sta`'s `power_breakdown_mw` (issue #11113): the internal /
switching / leakage / total terms read from the session's `-metrics` file, and
the by-group split parsed from `report_power -format json`.

They live in their own module because ``tests/test_post_route_sta.py`` sits at
its file-size ratchet ceiling.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_power_report, post_route_sta
from klayout_tools.cli import main
from klayout_tools.cli.sta_power_text import _print_power_breakdown
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _setup_multi_corner_env,
    _setup_success_env,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BEGIN = _sta_power_report.POWER_GROUPS_BEGIN
_END = _sta_power_report.POWER_GROUPS_END

_TERMS = ("internal", "switching", "leakage", "total")

#: Real `report_power -format json` output, OpenROAD 26Q3-1510-g6cb3f2b704 on a
#: flop, inverter and buffer in sky130_fd_sc_hd (tt_025C_1v80, 10 ns clock),
#: in watts. `_METRICS` is the `-metrics` file of the same session.
_CAPTURED_REPORT = """\
{
  "Sequential": {
    "internal": 4.29e-06,
    "switching": 3.87e-08,
    "leakage": 8.44e-12,
    "total": 4.33e-06
  },
  "Combinational": {
    "internal": 1.06e-07,
    "switching": 3.55e-08,
    "leakage": 6.51e-12,
    "total": 1.42e-07
  },
  "Clock": {
    "internal": 0.00e+00,
    "switching": 0.00e+00,
    "leakage": 0.00e+00,
    "total": 0.00e+00
  },
  "Macro": {
    "internal": 0.00e+00,
    "switching": 0.00e+00,
    "leakage": 0.00e+00,
    "total": 0.00e+00
  },
  "Pad": {
    "internal": 0.00e+00,
    "switching": 0.00e+00,
    "leakage": 0.00e+00,
    "total": 0.00e+00
  },
  "Total": {
    "internal": 4.39e-06,
    "switching": 7.42e-08,
    "leakage": 1.49e-11,
    "total": 4.47e-06
  }
}
"""

_METRICS = {
    "power__internal__total": 4.39441e-06,
    "power__switching__total": 7.42122e-08,
    "power__leakage__total": 1.49463e-11,
    "power__total": 4.46864e-06,
}

_TERMS_MW = {
    "internal": 0.00439441,
    "switching": 0.0000742122,
    "leakage": 0.0000000149463,
    "total": 0.00446864,
}

_SEQUENTIAL_MW = {
    "internal": 0.00429,
    "switching": 0.0000387,
    "leakage": 0.00000000844,
    "total": 0.00433,
}

_NO_POWER = dict.fromkeys(_TERMS)


def _stub_engine(
    monkeypatch,
    metrics_by_corner: dict[str, dict[str, Any]],
    report: str | None = _CAPTURED_REPORT,
) -> None:
    """One `openroad` run per session: writes that corner's metrics and, unless
    `report` is `None`, prints the marked by-group block."""

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1510-g6cb3f2b704 \n")
        script = Path(cmd[5]).read_text(encoding="utf-8")
        corner = next(c for c in metrics_by_corner if f"__{c}.lib" in script)
        Path(cmd[4]).write_text(json.dumps(metrics_by_corner[corner]), "utf-8")
        stdout = "" if report is None else f"{_BEGIN}\n{report}{_END}\n"
        return fake_completed(stdout=stdout)

    patch_openroad_run(monkeypatch, fake_run)


def _run_single(tmp_path, monkeypatch, metrics, **stub) -> dict[str, Any]:
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, {"tt_025C_1v80": metrics}, **stub)
    return run_sta(request_path)


def test_single_corner_reports_the_four_terms_in_mw(tmp_path, monkeypatch):
    report = _run_single(tmp_path, monkeypatch, _METRICS)

    breakdown = report["power_breakdown_mw"]
    assert {term: breakdown[term] for term in _TERMS} == _TERMS_MW
    # `estimated_power_mw` keeps its own four-decimal rounding of that total.
    assert report["estimated_power_mw"] == 0.0045
    assert round(breakdown["total"], 4) == report["estimated_power_mw"]
    keys = list(report)
    assert keys.index("power_breakdown_mw") == keys.index("power_basis") + 1


def test_tiny_leakage_is_not_rounded_to_zero(tmp_path, monkeypatch):
    report = _run_single(
        tmp_path, monkeypatch, {**_METRICS, "power__leakage__total": 1.49463e-11}
    )
    assert report["power_breakdown_mw"]["leakage"] == 1.49463e-08


def test_large_total_keeps_estimated_power_precision(tmp_path, monkeypatch):
    report = _run_single(tmp_path, monkeypatch, {"power__total": 1.23457})
    assert report["estimated_power_mw"] == 1234.57
    assert report["power_breakdown_mw"]["total"] == 1234.57


@pytest.mark.parametrize("absent", _TERMS)
def test_term_the_engine_did_not_emit_is_null(tmp_path, monkeypatch, absent):
    metrics = dict(_METRICS)
    del metrics["power__total" if absent == "total" else f"power__{absent}__total"]
    breakdown = _run_single(tmp_path, monkeypatch, metrics)["power_breakdown_mw"]
    assert breakdown[absent] is None
    assert all(breakdown[term] == _TERMS_MW[term] for term in _TERMS if term != absent)


def test_no_power_metrics_and_no_report_is_all_null(tmp_path, monkeypatch):
    report = _run_single(tmp_path, monkeypatch, {}, report=None)
    assert report["estimated_power_mw"] is None
    assert report["power_breakdown_mw"] == {**_NO_POWER, "by_group": None}


@pytest.mark.parametrize("value", ["inf", float("nan"), True, None])
def test_non_finite_term_is_null(value):
    fields = _sta_power_report.response_fields(
        {"power__leakage__total": value}, "", None, False
    )
    assert fields["power_breakdown_mw"]["leakage"] is None


def test_corners_entries_carry_their_own_breakdown(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    hot = {key: value * 2 for key, value in _METRICS.items()}
    _stub_engine(monkeypatch, {"tt_025C_1v80": _METRICS, "ss_100C_1v60": hot})

    report = run_sta(request_path)

    assert "power_breakdown_mw" not in report
    tt, ss = report["corners"]
    assert tt["power_breakdown_mw"]["internal"] == 0.00439441
    assert ss["power_breakdown_mw"]["internal"] == 0.00878882
    for entry in (tt, ss):
        assert entry["power_breakdown_mw"]["by_group"]["sequential"] == _SEQUENTIAL_MW


# -- by-group parsing ---------------------------------------------------------#


def _by_group(stdout: str) -> Any:
    fields = _sta_power_report.response_fields({}, stdout, None, False)
    return fields["power_breakdown_mw"]["by_group"]


def test_by_group_from_captured_engine_output():
    by_group = _by_group(f"noise\n{_BEGIN}\n{_CAPTURED_REPORT}{_END}\nmore\n")

    assert list(by_group) == ["sequential", "combinational", "clock", "macro", "pad"]
    assert by_group["sequential"] == _SEQUENTIAL_MW
    assert by_group["clock"] == dict.fromkeys(_TERMS, 0.0)


def test_by_group_skips_warnings_ahead_of_the_object():
    block = f"[WARNING STA-0000] net {{a}} something\n{_CAPTURED_REPORT}"
    assert _by_group(f"{_BEGIN}\n{block}{_END}\n")["sequential"] == _SEQUENTIAL_MW


def test_by_group_term_missing_from_a_group_is_null():
    report = json.loads(_CAPTURED_REPORT)
    del report["Clock"]["leakage"]
    by_group = _by_group(f"{_BEGIN}\n{json.dumps(report, indent=2)}\n{_END}\n")
    assert by_group["clock"]["leakage"] is None
    assert by_group["clock"]["internal"] == 0.0


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        f"{_BEGIN}\n{_END}\n",
        f"{_BEGIN}\n{_CAPTURED_REPORT}",  # truncated: no end marker
        f'{_BEGIN}\n{{\n"Sequential": {{\n{_END}\n',  # unterminated object
        f"{_BEGIN}\nGroup  Internal  Switching\n{_END}\n",  # text table
        f"{_BEGIN}\n[ERROR STA-0562] report_power -format is unknown\n{_END}\n",
        f'{_BEGIN}\n{{\n"Sequential": {{}}\n}}\n{_END}\n',  # groups missing
    ],
)
def test_by_group_is_null_for_unusable_output(stdout):
    assert _by_group(stdout) is None


def test_unparseable_report_does_not_fail_the_run(tmp_path, monkeypatch):
    report = _run_single(tmp_path, monkeypatch, _METRICS, report="not json\n")
    assert report["status"] == "ok"
    assert report["power_breakdown_mw"] == {**_TERMS_MW, "by_group": None}


# -- emitted Tcl --------------------------------------------------------------#


@pytest.mark.parametrize(
    "build, inputs",
    [
        (post_route_sta._sta_script_lines, {"def_path": "/d/top.def"}),
        (
            post_route_sta._sta_netlist_script_lines,
            {"verilog_path": "/d/top.v", "hdl_toplevel": "top"},
        ),
    ],
)
def test_group_report_is_marked_and_catch_wrapped(build, inputs):
    lines = build(
        tech_lef="/pdk/tech.lef",
        cell_lef="/pdk/cells.lef",
        liberty_path="/pdk/lib.lib",
        clock_port="clk",
        clock_period_ns=2.5,
        power_activity={"activity": 0.1},
        **inputs,
    )
    at = lines.index("report_power_metric")
    assert lines[at + 1 : at + 4] == [
        f'puts "{_BEGIN}"',
        "catch {report_power -format json} klt_group_report_error",
        f'puts "{_END}"',
    ]
    assert lines.index("set_power_activity -global -activity 0.1") < at


# -- text output --------------------------------------------------------------#


def test_text_output_shows_breakdown_beside_estimate(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_engine(monkeypatch, {"tt_025C_1v80": _METRICS})

    assert main(["sta", request_path, "--format", "text"]) == 0

    lines = capsys.readouterr().out.splitlines()
    at = lines.index("estimated_power_mw: 0.0045")
    assert lines[at + 1] == (
        "power_breakdown_mw: internal=0.00439441 switching=7.42122e-05 "
        "leakage=1.49463e-08 total=0.00446864"
    )
    assert lines[at + 2].startswith("  sequential: internal=0.00429 ")
    assert lines[at + 6].startswith("  pad: internal=0.0 ")
    assert lines[at + 7].startswith("power_basis: ")


def test_text_output_without_a_group_split(capsys):
    _print_power_breakdown({**_NO_POWER, "by_group": None}, indent="  ")
    assert capsys.readouterr().out == (
        "  power_breakdown_mw: internal=None switching=None leakage=None total=None\n"
    )


# -- live engine --------------------------------------------------------------#

_CLOCKED_NETLIST = """\
module top (clk, a, b, y);
  input clk, a, b;
  output y;
  wire cclk, qa, qb;
  sky130_fd_sc_hd__clkbuf_4 cb (.A(clk), .X(cclk));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(cclk), .D(a), .Q(qa));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(cclk), .D(b), .Q(qb));
  sky130_fd_sc_hd__nand2_1 g (.A(qa), .B(qb), .Y(y));
endmodule
"""


@_LIVE_ONLY
def test_live_engine_breakdown_adds_up(tmp_path):
    """The real engine emits all four terms and the five groups, and both
    decompositions add up to the total behind `estimated_power_mw`."""
    _write(tmp_path / "top.v", _CLOCKED_NETLIST)
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {"clock_port": "clk", "clock_period_ns": 2.0},
    }
    request_path = _write_request(tmp_path / "request.json", request)

    report = run_sta(request_path, pdk_variant="sky130A")

    breakdown = report["power_breakdown_mw"]
    assert all(breakdown[term] > 0 for term in _TERMS), breakdown
    assert round(breakdown["total"], 4) == report["estimated_power_mw"]
    parts = sum(breakdown[term] for term in ("internal", "switching", "leakage"))
    assert parts == pytest.approx(breakdown["total"], rel=1e-4)
    by_group = breakdown["by_group"]
    for group in ("sequential", "combinational", "clock"):
        assert by_group[group]["total"] > 0, by_group
    # The group rows carry three significant digits.
    assert sum(g["total"] for g in by_group.values()) == pytest.approx(
        breakdown["total"], rel=1e-2
    )
