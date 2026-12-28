"""Exercise input-arrival reports through the STA CLI and the live engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools.cli import main
from klayout_tools.cli.sta_cmd import _print_constraint_completeness
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_input_arrivals import INVENTORY_CHECK, inventory_lines
from test_post_route_sta import (
    _COMPLETENESS_CAPTURES as _CAPTURE,
)
from test_post_route_sta import (
    _LIVE_ONLY,
    _completeness_block,
    _make_pdk_install,
    _setup_completeness_env,
    _stub_openroad_completeness_capture,
    _verilog_base_request,
    _write,
    _write_request,
)
from test_sta_unconstrained_inputs import _OK, _both

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ENGINE_ZERO = "CHECK\tunconstrained_endpoints\t0\nCHECK\tunclocked_registers\t0"


# -- run_sta: the request's delays reach the parser -------------------------- #


def _inventory_stdout(ports: list[str]) -> str:
    return _completeness_block(
        f"CHECK\t{INVENTORY_CHECK}\t{len(ports)}",
        *(f"ITEM\t{INVENTORY_CHECK}\t{port.encode('utf-8').hex()}" for port in ports),
        _ENGINE_ZERO,
    )


def _setup(tmp_path, monkeypatch, scenario: str, **constraints) -> str:
    """A verilog-mode request for the ``scenario`` capture's netlist with the
    captured clock and the ``constraints`` given in place of its I/O delays."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    captured = _CAPTURE["scenarios"][scenario]
    _write(tmp_path / "top.v", _CAPTURE["netlists"][captured["netlist"]])
    return _write_request(
        tmp_path / "request.json",
        _verilog_base_request(constraints={**_CAPTURE["clock"], **constraints}),
    )


def _run(tmp_path, monkeypatch, stdout: str, scenario: str, **constraints) -> dict:
    """A verilog-mode `run_sta` on the ``scenario`` capture's netlist, with a
    fake engine that answers ``stdout`` and the capture's metrics."""
    request_path = _setup(tmp_path, monkeypatch, scenario, **constraints)
    captured = _CAPTURE["scenarios"][scenario]
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_CAPTURE['engine_version']} \n")
        metrics_path, script_path = cmd[4], cmd[5]
        scripts.append(Path(script_path).read_text(encoding="utf-8"))
        Path(metrics_path).write_text(json.dumps(captured["metrics"]), encoding="utf-8")
        return fake_completed(returncode=0, stdout=stdout)

    patch_openroad_run(monkeypatch, fake_run)
    report = run_sta(request_path)
    lines = scripts[0].splitlines()
    tail = sta._constraint_completeness_lines()
    assert lines[-len(tail) :] == tail
    assert lines[-len(tail) + 1 : -len(tail) + 1 + len(inventory_lines())] == (
        inventory_lines()
    )
    return report


def test_run_sta_names_the_input_left_without_a_max_arrival(tmp_path, monkeypatch):
    report = _run(
        tmp_path,
        monkeypatch,
        _inventory_stdout(["clk", "d"]),
        "fully_constrained",
        input_delays={"d": {"min_ns": 0.1}},
    )
    assert report["constraint_completeness"] == {
        "status": "incomplete",
        "unconstrained_endpoints": {**_OK, "count": 0, "sample": []},
        "unclocked_registers": {**_OK, "count": 0, "sample": []},
        "unconstrained_inputs": {
            **_OK,
            "count": 1,
            "sample": [{"port": "d", "bounds": ["max"]}],
        },
        "sample_limit": sta._COMPLETENESS_SAMPLE_LIMIT,
    }


def test_run_sta_needs_no_arrival_on_a_cut_port(tmp_path, monkeypatch):
    stdout = _inventory_stdout(["clk", "d"])
    cut = _run(
        tmp_path / "cut",
        monkeypatch,
        stdout,
        "fully_constrained",
        false_path_from=["d"],
    )
    assert cut["constraint_completeness"]["unconstrained_inputs"]["count"] == 0
    assert cut["constraint_completeness"]["status"] == "complete"
    delayed = _run(
        tmp_path / "delayed",
        monkeypatch,
        stdout,
        "fully_constrained",
        input_delay_ns=0.1,
    )
    assert delayed["constraint_completeness"]["status"] == "complete"


def test_run_sta_without_an_inventory_leaves_the_record_unavailable(
    tmp_path, monkeypatch
):
    """An engine that printed no inventory -- a session stopped short of it,
    or a capture from before #11277 -- never reads as a clean zero."""
    report = _run(
        tmp_path, monkeypatch, _completeness_block(_ENGINE_ZERO), "fully_constrained"
    )
    completeness = report["constraint_completeness"]
    assert completeness["unconstrained_inputs"]["status"] == "unavailable"
    assert completeness["unconstrained_inputs"]["count"] is None
    assert completeness["status"] == "unknown"


def test_run_sta_replays_the_refreshed_captures(tmp_path, monkeypatch):
    """The captured sessions carry the inventory: the scalar-delay designs
    report no unconstrained input, the no-delay one every non-clock input."""
    samples = {
        "fully_constrained": [],
        "mixed_no_io_delays": _both("a", "b", "d", "other_clk"),
    }
    for scenario, sample in samples.items():
        request_path = _setup_completeness_env(
            tmp_path / scenario, monkeypatch, scenario
        )
        _stub_openroad_completeness_capture(monkeypatch, {None: scenario})
        report = run_sta(request_path)
        check = report["constraint_completeness"]["unconstrained_inputs"]
        assert check == {**_OK, "count": len(sample), "sample": sample}


def test_run_sta_multi_corner_carries_the_record_per_corner(tmp_path, monkeypatch):
    request_path = _setup_completeness_env(
        tmp_path,
        monkeypatch,
        "mixed_no_io_delays",
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corners": ["tt_025C_1v80", "ss_100C_1v60"],
        },
    )
    _stub_openroad_completeness_capture(
        monkeypatch,
        {"tt_025C_1v80": "mixed_no_io_delays", "ss_100C_1v60": "mixed"},
    )
    report = run_sta(request_path)
    assert "constraint_completeness" not in report
    for corner in report["corners"]:
        check = corner["constraint_completeness"]["unconstrained_inputs"]
        assert check["status"] == "ok" and check["count"] == 4
        assert check["sample"] == _both("a", "b", "d", "other_clk")


# -- text output -------------------------------------------------------------- #


def test_cli_text_names_each_port_with_its_missing_bounds(
    tmp_path, monkeypatch, capsys
):
    stdout = _inventory_stdout(["clk", "d", "rst_n"])
    request_path = _setup(
        tmp_path,
        monkeypatch,
        "fully_constrained",
        input_delays={"d": {"min_ns": 0.1}},
    )
    captured = _CAPTURE["scenarios"]["fully_constrained"]

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_CAPTURE['engine_version']} \n")
        Path(cmd[4]).write_text(json.dumps(captured["metrics"]), encoding="utf-8")
        return fake_completed(returncode=0, stdout=stdout)

    patch_openroad_run(monkeypatch, fake_run)
    assert main(["sta", request_path]) == 0
    out = capsys.readouterr().out
    assert (
        "constraint_completeness: incomplete "
        "(unconstrained_endpoints=0, unclocked_registers=0, unconstrained_inputs=2)"
    ) in out
    assert "unconstrained_inputs (sample): d (max), rst_n (min,max)" in out
    _print_constraint_completeness(
        {
            "status": "complete",
            "unconstrained_endpoints": {**_OK, "count": 0, "sample": []},
            "unclocked_registers": {**_OK, "count": 0, "sample": []},
            "unconstrained_inputs": {**_OK, "count": 0, "sample": []},
        },
        indent="",
    )
    printed = capsys.readouterr().out
    assert "unconstrained_inputs=0)" in printed
    assert "unconstrained_inputs (sample)" not in printed


def test_text_output_of_a_report_written_before_the_record(capsys):
    block = {
        "status": "complete",
        "unconstrained_endpoints": {**_OK, "count": 0, "sample": []},
        "unclocked_registers": {**_OK, "count": 0, "sample": []},
    }
    _print_constraint_completeness(block, indent="")
    assert capsys.readouterr().out == (
        "constraint_completeness: complete "
        "(unconstrained_endpoints=0, unclocked_registers=0)\n"
    )


# -- live engine: the issue's table on the pinned build ---------------------- #


def _netlist(*, secondary_clock: bool = False) -> str:
    ports = "clk, clk2, a, d_in" if secondary_clock else "clk, a, d_in"
    return f"""module top ({ports}, rst_n, cfg, io, q);
  input {ports}, rst_n;
  input [1:0] cfg;
  inout io;
  output q;
  sky130_fd_sc_hd__dfxtp_1 f0 (.CLK(clk), .D(a), .Q(w0));
  sky130_fd_sc_hd__and2_1 g (.A(w0), .B(d_in), .X(w1));
  sky130_fd_sc_hd__and2_1 g2 (.A(w1), .B(cfg[0]), .X(w2));
  sky130_fd_sc_hd__dfrtp_1 f1 (.CLK(clk), .D(w2), .RESET_B(rst_n), .Q(q));
  assign io = w0;
endmodule
"""


def _live(tmp_path: Path, name: str, *, secondary_clock: bool = False, **extra) -> dict:
    """One real session: `a` bounded on both sides, `q` and the inout `io`
    bounded as outputs, and every other constraint in ``extra`` -- ``clocks``
    replacing the single-clock shorthand, as the request requires."""
    work = tmp_path / name
    work.mkdir(parents=True, exist_ok=True)
    _write(work / "top.v", _netlist(secondary_clock=secondary_clock))
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 10.0,
        "output_delay_ns": 0.5,
        "output_delays": {"io": {"min_ns": 0.1, "max_ns": 0.1}},
        "input_delays": {"a": {"min_ns": 0.1, "max_ns": 0.2}},
        **extra,
    }
    if "clocks" in extra:
        del constraints["clock_port"], constraints["clock_period_ns"]
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": constraints,
    }
    return run_sta(
        _write_request(work / "request.json", request), pdk_variant="sky130A"
    )


def _inputs(report: dict) -> dict:
    return report["constraint_completeness"]["unconstrained_inputs"]


def _missing(report: dict) -> dict[str, list[str]]:
    """``{port: missing bounds}`` of the report's sample: the engine lists
    ports in its own order, which the response keeps but no test depends on."""
    return {row["port"]: row["bounds"] for row in _inputs(report)["sample"]}


_UNDELAYED_INPUTS = ["cfg[0]", "cfg[1]", "d_in", "io", "rst_n"]


@_LIVE_ONLY
def test_live_engine_names_the_undelayed_inputs_per_bound(tmp_path):
    """The issue's table: finite slack and both engine checks clean, yet each
    input without an arrival is named -- bus bits and the inout port among
    them -- and the roll-up reads incomplete."""
    undelayed = _live(tmp_path, "no_delay")
    completeness = undelayed["constraint_completeness"]
    assert completeness["unconstrained_endpoints"]["count"] == 0
    assert completeness["unclocked_registers"]["count"] == 0
    check = _inputs(undelayed)
    assert {key: value for key, value in check.items() if key != "sample"} == {
        **_OK,
        "count": 5,
    }
    assert _missing(undelayed) == dict.fromkeys(_UNDELAYED_INPUTS, ["min", "max"])
    assert completeness["status"] == "incomplete"
    assert undelayed["timing_status"] == "constrained"

    bounded = {"a": {"min_ns": 0.1, "max_ns": 0.2}}
    min_only = _live(
        tmp_path, "min_only", input_delays={**bounded, "d_in": {"min_ns": 0.1}}
    )
    assert _inputs(min_only)["count"] == 5
    assert _missing(min_only)["d_in"] == ["max"]
    max_only = _live(
        tmp_path, "max_only", input_delays={**bounded, "d_in": {"max_ns": 0.2}}
    )
    assert _missing(max_only)["d_in"] == ["min"]


@_LIVE_ONLY
def test_live_bounded_reset_has_recovery_and_removal_paths(tmp_path):
    report = _live(
        tmp_path, "bounded_reset", input_delay_ns=0.1, report_ports=["rst_n"]
    )
    assert report["constraint_completeness"]["status"] == "complete"
    paths = report["port_paths"]["rst_n"]
    for bound, check_type in (("setup", "recovery"), ("hold", "removal")):
        path = paths[bound]
        assert path["status"] == "ok"
        assert path["check_type"] == check_type
        assert (path["startpoint"], path["endpoint"]) == ("rst_n", "f1/RESET_B")


@_LIVE_ONLY
def test_live_engine_excludes_clock_and_cut_ports(tmp_path):
    """A declared secondary clock port needs no arrival, the same port
    undeclared is an ordinary input, and a cut port is left out while a
    one-edge cut is still checked."""
    declared = _live(
        tmp_path,
        "declared",
        secondary_clock=True,
        clocks=[
            {"port": "clk", "period_ns": 10.0},
            {"port": "clk2", "period_ns": 20.0},
        ],
        clock_groups=[["clk"], ["clk2"]],
    )
    assert sorted(_missing(declared)) == _UNDELAYED_INPUTS

    undeclared = _live(tmp_path, "undeclared", secondary_clock=True)
    assert sorted(_missing(undeclared)) == [
        *_UNDELAYED_INPUTS[:2],
        "clk2",
        *_UNDELAYED_INPUTS[2:],
    ]

    one_edge = _live(
        tmp_path,
        "one_edge",
        false_path_from=["rst_n"],
        false_path_edges=[{"port": "d_in", "edge": "rise"}],
    )
    assert sorted(_missing(one_edge)) == ["cfg[0]", "cfg[1]", "d_in", "io"]
    assert _missing(one_edge)["d_in"] == ["min", "max"]
    both_edges = _live(
        tmp_path,
        "both_edges",
        false_path_from=["rst_n", "cfg[0]", "cfg[1]", "io"],
        false_path_edges=[
            {"port": "d_in", "edge": "rise"},
            {"port": "d_in", "edge": "fall"},
        ],
    )
    assert _inputs(both_edges)["count"] == 0
    assert _inputs(both_edges)["sample"] == []
