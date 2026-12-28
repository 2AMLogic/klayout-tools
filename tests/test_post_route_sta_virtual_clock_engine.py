"""The two engine cases issue #10192 compares, for `klt sta` virtual clocks.

On an otherwise constrained design whose input ``d`` feeds only the first
synchronizer flop: an input delay against a virtual clock in its own
asynchronous group, with no port cut, times no setup or hold path from ``d``
and reports ``constraint_completeness.status: "complete"``; a delay against
the capturing clock plus ``false_path_from`` leaves that capture pin in
``unconstrained_endpoints``. Both were captured on OpenROAD
``26Q3-1510-g6cb3f2b704`` (``tests/fixtures/sta_virtual_clocks/``) and are
replayed offline here; the live test re-runs them and cross-checks the
engine's own ``check_setup -verbose``.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _make_pdk_install,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_VIRTUAL_CREATE = "create_clock -name ext -period 83.333"
_GROUPS = (
    "set_clock_groups -asynchronous -group [get_clocks {clk}] -group [get_clocks {ext}]"
)
_CAPTURE = json.loads(
    (
        Path(__file__).parent / "fixtures" / "sta_virtual_clocks" / "captures.json"
    ).read_text(encoding="utf-8")
)


def _constraint_slice(script: str) -> list[str]:
    """The generated constraint Tcl of one session: from the primary
    `create_clock` up to (not including) the first report command."""
    lines = script.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("create_clock"))
    stop = lines.index("report_worst_slack_metric -setup", start)
    return lines[start:stop]


def _stub_capture(monkeypatch, scenario: str) -> list[str]:
    """Replay one captured OpenROAD session; returns the generated scripts."""
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_CAPTURE['engine_version']} \n")
        metrics_path, script_path = cmd[4], cmd[5]
        scripts.append(Path(script_path).read_text(encoding="utf-8"))
        captured = _CAPTURE["scenarios"][scenario]
        Path(metrics_path).write_text(json.dumps(captured["metrics"]), encoding="utf-8")
        return fake_completed(returncode=0, stdout=captured["stdout"])

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


def _sync_request(scenario: str) -> dict:
    """A `verilog`-mode request carrying the captured scenario's own
    constraints; `d` feeds only the first synchronizer flop."""
    return {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": {
            **_CAPTURE["clock"],
            **_CAPTURE["scenarios"][scenario]["constraints"],
        },
    }


def _setup_sync_env(tmp_path, monkeypatch, scenario: str) -> str:
    tmp_path.mkdir(parents=True, exist_ok=True)
    _isolate_pdk(monkeypatch, tmp_path)
    _make_pdk_install(tmp_path / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    _write(tmp_path / "top.v", _CAPTURE["netlists"]["sync"])
    return _write_request(tmp_path / "request.json", _sync_request(scenario))


def _replay(tmp_path, monkeypatch, scenario: str) -> tuple[dict, str]:
    request_path = _setup_sync_env(tmp_path, monkeypatch, scenario)
    scripts = _stub_capture(monkeypatch, scenario)
    return run_sta(request_path), scripts[0]


def test_capture_used_the_shipped_tcl(tmp_path, monkeypatch):
    """Fixture drift guard: both captures must come from the constraint Tcl
    this module emits today."""
    assert _CAPTURE["engine_version"] == "26Q3-1510-g6cb3f2b704"
    for scenario in ("async_virtual_launch", "false_path_from_d"):
        _, script = _replay(tmp_path / scenario, monkeypatch, scenario)
        assert _constraint_slice(script) == _CAPTURE["constraint_tcl"][scenario]


def test_async_virtual_launch_is_complete_without_a_cut(tmp_path, monkeypatch):
    report, script = _replay(tmp_path, monkeypatch, "async_virtual_launch")

    assert _VIRTUAL_CREATE in script and _GROUPS in script
    assert "set_false_path" not in script
    # The launch clock exists, so the capture pin is a constrained endpoint ...
    completeness = report["constraint_completeness"]
    assert completeness["status"] == "complete"
    for key in ("unconstrained_endpoints", "unclocked_registers"):
        assert completeness[key]["count"] == 0
    # ... but the clocks are asynchronous, so no setup or hold path is
    # timed from `d` to that flop.
    assert report["port_paths"]["d"]["setup"]["status"] == "no_paths"
    assert report["port_paths"]["d"]["hold"]["status"] == "no_paths"
    assert report["worst_setup_path"]["endpoint"] == "ff_a/D"
    assert report["worst_hold_path"]["endpoint"] == "sync1/D"


def test_false_pathed_capture_pin_stays_unconstrained(tmp_path, monkeypatch):
    report, script = _replay(tmp_path, monkeypatch, "false_path_from_d")

    # `d` does carry an input delay against the capturing clock here ...
    assert "set_input_delay 0.5 -clock clk $klt_non_clock_inputs" in script
    # ... and the cut, applied after it, removes every path it launches.
    assert "set_false_path -from [get_ports d]" in script
    assert _VIRTUAL_CREATE not in script
    assert report["false_path_from"] == ["d"]
    assert report["constraint_completeness"]["status"] == "incomplete"
    assert report["constraint_completeness"]["unconstrained_endpoints"] == {
        "status": "ok",
        "count": 1,
        "sample": ["sync0/D"],
        "truncated": False,
        "reason": None,
    }
    assert report["constraint_completeness"]["unclocked_registers"]["count"] == 0
    assert report["port_paths"]["d"]["setup"]["status"] == "no_paths"
    assert report["port_paths"]["d"]["hold"]["status"] == "no_paths"


def test_both_cases_report_the_same_timed_paths(tmp_path, monkeypatch):
    virtual, _ = _replay(tmp_path / "a", monkeypatch, "async_virtual_launch")
    cut, _ = _replay(tmp_path / "b", monkeypatch, "false_path_from_d")

    for key in (
        "worst_slack_ns",
        "total_negative_slack_ns",
        "worst_hold_slack_ns",
        "total_negative_hold_slack_ns",
        "setup_violation_count",
        "hold_violation_count",
    ):
        assert virtual[key] == cut[key], key


@_LIVE_ONLY
def test_live_engine_virtual_clock_vs_false_path(tmp_path):
    """Engine integration (issue #10192 test plan): on an otherwise
    constrained design where `d` feeds only the first synchronizer flop, an
    input delay against a virtual clock in its own asynchronous group times
    no path from `d` and reports `complete`; a delay against the capturing
    clock plus `false_path_from` leaves the capture pin in
    `unconstrained_endpoints`. Each is cross-checked against the engine's
    own `check_setup -verbose` in a session built from the script
    `run_sta` generated."""
    expected = {"async_virtual_launch": [], "false_path_from_d": ["sync0/D"]}
    for scenario, unconstrained in expected.items():
        work = tmp_path / scenario
        work.mkdir()
        _write(work / "top.v", _CAPTURE["netlists"]["sync"])
        report = run_sta(
            _write_request(work / "request.json", _sync_request(scenario)),
            pdk_variant="sky130A",
        )

        completeness = report["constraint_completeness"]
        assert completeness["unconstrained_endpoints"]["sample"] == unconstrained
        assert completeness["unclocked_registers"]["count"] == 0
        assert completeness["status"] == ("incomplete" if unconstrained else "complete")
        assert report["port_paths"]["d"]["setup"]["status"] == "no_paths"
        assert report["port_paths"]["d"]["hold"]["status"] == "no_paths"

        listed, timed, clocks = _direct_engine_queries(work)
        assert listed == unconstrained
        assert timed == "0"
        names = ["clk"] + (["ext"] if scenario == "async_virtual_launch" else [])
        assert clocks == sorted(names)


def _direct_engine_queries(tmp_path: Path) -> tuple[list[str], str, list[str]]:
    """`(check_setup's unconstrained endpoints, timed paths from `d` to
    `sync0/D`, clock names)` straight from the engine, in a session built
    from the exact script `run_sta` generated (minus its own query)."""
    script = (tmp_path / ".klt" / "sta" / "sta_top.tcl").read_text(encoding="utf-8")
    lines = script.splitlines()[: -len(post_route_sta._constraint_completeness_lines())]
    lines += [
        'puts "===UNCONSTRAINED==="',
        "check_setup -verbose -unconstrained_endpoints",
        'puts "===TIMED_D==="',
        "puts [llength [find_timing_paths -from [get_ports d] "
        "-to [get_pins sync0/D] -path_delay min_max]]",
        'puts "===CLOCKS==="',
        "foreach klt_clock [all_clocks] { puts [get_name $klt_clock] }",
        'puts "===END==="',
    ]
    check_script = tmp_path / "direct.tcl"
    check_script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    completed = subprocess.run(
        ["openroad", "-no_init", "-exit", str(check_script)],
        capture_output=True,
        text=True,
        check=True,
    )
    tail = completed.stdout.split("===UNCONSTRAINED===", 1)[1]
    unconstrained, rest = tail.split("===TIMED_D===", 1)
    timed, clocks = rest.split("===CLOCKS===", 1)
    listed = [
        line.strip() for line in unconstrained.splitlines() if line.startswith("  ")
    ]
    names = [
        line.strip()
        for line in clocks.split("===END===")[0].splitlines()
        if line.strip()
    ]
    return listed, timed.strip(), sorted(names)
