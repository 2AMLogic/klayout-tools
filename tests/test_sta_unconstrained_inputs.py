"""The ``unconstrained_inputs`` record of `klt sta`'s constraint completeness
(issue #11277).

An input port with no input delay is never a timing startpoint, so its paths
are untimed while the engine's own two checks -- unconstrained endpoints and
unclocked registers -- can stay at zero. The third record counts the inputs
that lack an arrival, per bound: the session inventories ``[all_inputs]`` and
Python, which emitted every ``set_input_delay`` line, judges each port
against the request. These tests cover the policy, the inventory's Tcl and
its record parser (through ``tclsh``, as the clock-port exclusion is), the
``run_sta`` plumbing and text output, and a live reproduction of the issue's
table on the pinned engine.
"""

from __future__ import annotations

import inspect
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools.cli import main
from klayout_tools.cli.sta_cmd import _print_constraint_completeness
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_completeness import _parse_constraint_completeness
from klayout_tools.post_route_sta_input_arrivals import (
    INVENTORY_CHECK,
    input_arrivals,
    inventory_lines,
)
from test_post_route_sta import (
    _LIVE_ONLY,
    _make_pdk_install,
    _setup_completeness_env,
    _stub_openroad_completeness_capture,
    _verilog_base_request,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CAPTURE = json.loads(
    (
        Path(__file__).parent
        / "fixtures"
        / "sta_constraint_completeness"
        / "openroad_26Q3-1510_captures.json"
    ).read_text(encoding="utf-8")
)
_LIMIT = sta._COMPLETENESS_SAMPLE_LIMIT


# -- the policy: which inventoried ports lack an arrival --------------------- #


def _constraints(**fields) -> SimpleNamespace:
    """The four constraint values :func:`input_arrivals` reads, as given."""
    return SimpleNamespace(
        **{
            "input_delay_ns": None,
            "input_delays": None,
            "false_path_from": None,
            "false_path_edges": None,
            **fields,
        }
    )


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        pytest.param(None, ("min", "max"), id="no_delay"),
        pytest.param({"min_ns": 0.1}, ("max",), id="min_only"),
        pytest.param({"max_ns": 0.2}, ("min",), id="max_only"),
        pytest.param({"min_ns": 0.1, "max_ns": 0.2}, (), id="both"),
    ],
)
def test_the_issue_table_per_bound(entry, expected):
    """No entry reports both bounds; a one-bound entry only the other one."""
    inputs = input_arrivals(
        "clk", None, _constraints(input_delays={"d_in": entry} if entry else None)
    )
    assert inputs.missing("d_in") == expected


def test_the_scalar_default_reaches_every_unmapped_port_and_no_mapped_one():
    inputs = input_arrivals(
        "clk",
        None,
        _constraints(
            input_delay_ns=0.1,
            input_delays={"b[0]": {"min_ns": 0.2}, "io": {"max_ns": 0}},
        ),
    )
    assert inputs.missing("b[0]") == ("max",)
    assert inputs.missing("b[1]") == ()
    assert inputs.missing("io") == ("min",)
    assert inputs.missing("never_mentioned") == ()
    without_default = input_arrivals(
        "clk", None, _constraints(input_delays={"b[0]": {"min_ns": 0.2}})
    )
    assert without_default.missing("b[0]") == ("max",)
    assert without_default.missing("b[1]") == ("min", "max")


@pytest.mark.parametrize("clock", ["clk2", "ext", "klt_gen_clk_0"])
def test_an_entry_on_any_declared_clock_counts_as_an_arrival(clock):
    inputs = input_arrivals(
        "clk",
        None,
        _constraints(
            input_delays={"d": {"min_ns": 0.1, "max_ns": 0.2, "clock": clock}}
        ),
    )
    assert inputs.missing("d") == ()


def test_a_derived_entry_counts_for_both_bounds():
    inputs = input_arrivals(
        "clk",
        None,
        _constraints(input_delays={"d": {"after_port": "q", "delay_ns": 0.3}}),
    )
    assert inputs.missing("d") == ()


def test_every_port_a_clock_is_defined_on_is_excluded():
    extras = {
        "clocks": [{"port": "clk2", "period_ns": 20.0}],
        "generated_clocks": [{"source": "clk", "port": "clk_fwd"}],
    }
    inputs = input_arrivals(
        "clk", extras, _constraints(input_delays={"clk2": {"min_ns": 0}})
    )
    for port in ("clk", "clk2", "clk_fwd"):
        assert inputs.missing(port) == ()
    assert inputs.missing("d") == ("min", "max")
    plain = input_arrivals("clk", None, _constraints())
    assert plain.missing("clk2") == ("min", "max")
    assert plain.missing("clk_fwd") == ("min", "max")


def test_fully_cut_ports_are_excluded_and_a_one_edge_cut_is_not():
    edges = [
        {"port": "rst_n", "edge": "rise"},
        {"port": "d_in", "edge": "fall"},
        {"port": "d_in", "edge": "rise"},
    ]
    inputs = input_arrivals(
        "clk", None, _constraints(false_path_from=["cfg"], false_path_edges=edges)
    )
    assert inputs.missing("cfg") == ()
    assert inputs.missing("d_in") == ()
    assert inputs.missing("rst_n") == ("min", "max")


# -- the inventory's Tcl and its record -------------------------------------- #


def _session(ports: list[str] | None, *, check_pins: list[str] | None = None) -> str:
    """The shipped completeness Tcl run in ``tclsh`` against a fake engine
    whose ``all_inputs`` is ``ports`` (``None``: the command is missing) and
    whose ``check_timing_cmd`` is clean unless ``check_pins`` is given, which
    it lists under the endpoints check."""
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("tclsh unavailable")
    literal = " ".join(f"{{{pin}}}" for pin in check_pins or [])
    prelude = [
        "namespace eval sta {}",
        "proc sta::check_timing_cmd {args} {",
        "    if {[lindex $args 3]} { return {} }",
        "    return [list [list {Warning: unconstrained endpoints.} " + literal + "]]",
        "}",
    ]
    if ports is not None:
        prelude += [
            "proc all_inputs {} { return [list "
            + " ".join(f"{{{p}}}" for p in ports)
            + "] }",
            "proc get_full_name {port} { return $port }",
        ]
    result = subprocess.run(
        [tcl],
        input="\n".join(prelude + sta._constraint_completeness_lines()),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _rows(*rows: str) -> str:
    return "\n".join([sta._COMPLETENESS_BEGIN, *rows, sta._COMPLETENESS_END])


_ENGINE_ZERO = "CHECK\tunconstrained_endpoints\t0\nCHECK\tunclocked_registers\t0"
_UNDELAYED = input_arrivals("clk", None, _constraints())
_DEFAULT = input_arrivals("clk", None, _constraints(input_delay_ns=0.1))
_OK = {"status": "ok", "truncated": False, "reason": None}


def _both(*ports: str) -> list[dict]:
    return [{"port": port, "bounds": ["min", "max"]} for port in ports]


def test_the_inventory_precedes_the_engine_checks_and_names_every_input():
    lines = sta._constraint_completeness_lines()
    inventory = inventory_lines()
    assert lines[1 : 1 + len(inventory)] == inventory
    assert lines.index("    foreach klt_cc_port [all_inputs] {") < lines.index(
        "        foreach klt_cc_record [sta::check_timing_cmd {*}$klt_cc_flags] {"
    )
    out = _session(["clk", "d_in", "b[1]", "b[0]"])
    assert [line for line in out.splitlines() if f"\t{INVENTORY_CHECK}\t" in line] == [
        f"CHECK\t{INVENTORY_CHECK}\t4",
        f"ITEM\t{INVENTORY_CHECK}\tclk",
        f"ITEM\t{INVENTORY_CHECK}\td_in",
        f"ITEM\t{INVENTORY_CHECK}\tb[1]",
        f"ITEM\t{INVENTORY_CHECK}\tb[0]",
    ]
    parsed = _parse_constraint_completeness(out, _UNDELAYED)
    assert parsed["unconstrained_inputs"] == {
        **_OK,
        "count": 3,
        "sample": _both("d_in", "b[1]", "b[0]"),
    }
    assert parsed["status"] == "incomplete"


def test_the_inventory_is_not_capped_and_the_sample_is():
    ports = ["clk"] + [f"in{i:02d}" for i in range(25)]
    out = _session(ports)
    assert out.count(f"ITEM\t{INVENTORY_CHECK}\t") == 26
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check["count"] == 25
    assert check["truncated"] is True
    assert check["sample"] == _both(*ports[1 : 1 + _LIMIT])


def test_the_roll_up_is_complete_only_when_the_inputs_are_constrained():
    out = _session(["clk", "d"])
    assert _parse_constraint_completeness(out, _UNDELAYED)["status"] == "incomplete"
    assert _parse_constraint_completeness(out, _DEFAULT)["status"] == "complete"


@pytest.mark.parametrize(
    ("ports", "rows", "reason"),
    [
        pytest.param(None, None, "engine input_ports query failed", id="no_all_inputs"),
        pytest.param(["clk"], [], "no input_ports total", id="no_total"),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\t2"],
            "inventory has 0 port(s) for a total of 2",
            id="total_without_ports",
        ),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\t0", f"CHECK\t{INVENTORY_CHECK}\t1"],
            "duplicate input_ports totals",
            id="duplicate",
        ),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\tn"],
            "malformed input_ports total",
            id="non_integer",
        ),
        pytest.param(
            ["clk"],
            [f"CHECK\t{INVENTORY_CHECK}\t2", f"ITEM\t{INVENTORY_CHECK}\tclk"],
            "inventory has 1 port(s) for a total of 2",
            id="short",
        ),
    ],
)
def test_an_unusable_inventory_is_unavailable_never_zero(ports, rows, reason):
    """The fake engine's own inventory rows are replaced by ``rows`` -- each
    a check that did not run, so ``count`` is null and the roll-up reads
    unknown rather than a clean zero."""
    out = _session(ports)
    if rows is not None:
        kept = [
            line
            for line in out.splitlines()
            if f"\t{INVENTORY_CHECK}\t" not in line and line != sta._COMPLETENESS_BEGIN
        ]
        out = "\n".join([sta._COMPLETENESS_BEGIN, *rows, *kept]) + "\n"
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check == {
        "status": "unavailable",
        "count": None,
        "sample": [],
        "truncated": None,
        "reason": check["reason"],
    }
    assert reason in check["reason"]
    assert _parse_constraint_completeness(out, _UNDELAYED)["status"] == "unknown"


def test_a_failed_inventory_does_not_hide_a_gap_the_engine_found():
    parsed = _parse_constraint_completeness(
        _session(None, check_pins=["ff/D"]), _UNDELAYED
    )
    assert parsed["unconstrained_inputs"]["status"] == "unavailable"
    assert parsed["status"] == "incomplete"


def test_without_the_request_policy_the_record_is_unavailable():
    out = _session(["clk", "d"])
    parsed = _parse_constraint_completeness(out)
    check = parsed["unconstrained_inputs"]
    assert check["status"] == "unavailable" and check["count"] is None
    assert "supplied" in check["reason"]
    assert parsed["status"] == "unknown"


def test_an_absent_block_leaves_the_record_unavailable_like_the_others():
    parsed = _parse_constraint_completeness("no markers here", _DEFAULT)
    check = parsed["unconstrained_inputs"]
    assert check["status"] == "unavailable" and check["count"] is None
    assert "absent" in check["reason"]
    assert parsed["status"] == "unknown"


def test_a_tab_or_newline_in_a_port_name_is_flattened():
    out = _session(["a\tb\nc"])
    assert f"ITEM\t{INVENTORY_CHECK}\ta b c" in out
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check["sample"] == [{"port": "a b c", "bounds": ["min", "max"]}]


def test_stray_engine_lines_never_become_a_port():
    out = _session(["clk", "d"]).replace(
        f"CHECK\t{INVENTORY_CHECK}\t2",
        f"[WARNING STA-0441] something\nCHECK\t{INVENTORY_CHECK}\t2\n"
        "ITEM\tunconstrained_endpoints\td",
    )
    check = _parse_constraint_completeness(out, _UNDELAYED)["unconstrained_inputs"]
    assert check["sample"] == _both("d")


def test_the_inventory_tcl_takes_nothing_from_the_request():
    """The session script stays a function of the clock ports alone: the
    request's delays never reach the Tcl, so no replay depends on them."""
    assert list(inspect.signature(sta._constraint_completeness_lines).parameters) == [
        "clock_ports"
    ]
    assert "delay" not in "\n".join(inventory_lines())
    assert "klt_ports_by_name" not in "\n".join(inventory_lines())


# -- run_sta: the request's delays reach the parser -------------------------- #


def _inventory_stdout(ports: list[str]) -> str:
    return _rows(
        f"CHECK\t{INVENTORY_CHECK}\t{len(ports)}",
        *(f"ITEM\t{INVENTORY_CHECK}\t{port}" for port in ports),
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
        "sample_limit": _LIMIT,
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
    report = _run(tmp_path, monkeypatch, _rows(_ENGINE_ZERO), "fully_constrained")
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
    stdout = _rows(
        f"CHECK\t{INVENTORY_CHECK}\t3",
        f"ITEM\t{INVENTORY_CHECK}\tclk",
        f"ITEM\t{INVENTORY_CHECK}\td",
        f"ITEM\t{INVENTORY_CHECK}\trst_n",
        _ENGINE_ZERO,
    )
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
    assert "unconstrained_inputs (sample): d (max), rst_n (min,max)" in out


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
  sky130_fd_sc_hd__dfxtp_1 f1 (.CLK(clk), .D(w2), .RESET_B(rst_n), .Q(q));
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
