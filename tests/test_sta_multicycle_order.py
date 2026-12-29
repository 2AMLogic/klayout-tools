"""Where the ``constraints.multicycle_paths`` measurement lands in the
generated ``klt sta`` session (issue #10097): in a SPEF-backed session the
``MCP_BEGIN`` block follows ``read_spef``, so the per-entry slack describes
the annotated design every other report in the session does -- in the
with-run and in each per-entry "without" run -- while the selector
resolution and the tagged pairs stay ahead of ``read_spef`` for the
pre/post-SPEF delay fingerprints. A session that reads no SPEF keeps the
#6921 order in both input modes, and a request without entries emits no
multicycle Tcl at all.

Split from ``test_sta_multicycle_run.py`` for the per-file size ratchet,
reusing its stubbed-engine harness; the emitter's own tests live in
``test_sta_multicycle.py``."""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools._sta_multicycle import (
    MCP_BEGIN,
    MCP_END,
    multicycle_lines,
    validate_multicycle_paths,
    without_script_lines,
)
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _setup_success_env,
    _setup_verilog_success_env,
    _write,
    _write_request,
)
from test_sta_multicycle import _ENTRY
from test_sta_multicycle_run import (
    _mcp_block,
    _mcp_stdout,
    _multicycle_constraints,
    _stub_openroad_multicycle,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_TWO_ENTRIES = [_ENTRY, {**_ENTRY, "from": "ff_b", "to": "ff_c"}]
_MCP_BEGIN_LINE = f'puts "{MCP_BEGIN}"'
_MCP_END_LINE = f'puts "{MCP_END}"'
_WORST_SLACK = "report_worst_slack_metric -setup"


def _only_line(lines: list[str], prefix: str) -> int:
    (index,) = [i for i, line in enumerate(lines) if line.startswith(prefix)]
    return index


def _two_entry_stdout() -> dict:
    return {
        "with": _mcp_block(
            "MCP\t0\tmax\t5.4\tff_fb/D",
            "MCP\t0\tmin\t2.2\tff_fb/D",
            "MCP\t1\tmax\t3.3\tff_c/D",
            "MCP\t1\tmin\t1.1\tff_c/D",
        ),
        "without": _mcp_block(
            "MCP\t0\tmax\t-0.5\tff_fb/D",
            "MCP\t0\tmin\t2.2\tff_fb/D",
            "MCP\t1\tmax\t-0.6\tff_c/D",
            "MCP\t1\tmin\t1.1\tff_c/D",
        ),
    }


def _applied(lines: list[str]) -> list[int]:
    return [i for i, line in enumerate(lines) if line.startswith("set_multicycle_path")]


def test_spef_session_measures_each_entry_after_read_spef(tmp_path, monkeypatch):
    """Issue #10097, DEF mode with a SPEF: every session of the corner -- the
    with-run and each per-entry "without" run -- resolves and applies the
    entries ahead of ``read_spef`` and measures them right after it, before
    ``report_worst_slack_metric``; the without-runs keep the other entries
    and the same SPEF."""
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        spef="top.spef",
        constraints=_multicycle_constraints(multicycle_paths=_TWO_ENTRIES),
    )
    scripts = _stub_openroad_multicycle(monkeypatch, _two_entry_stdout())
    report = run_sta(request_path)
    assert [entry["index"] for entry in report["multicycle_paths"]] == [0, 1]
    assert len(scripts) == 3  # with-run + one without-run per entry
    (read_spef_line,) = {
        line for line in scripts[0].splitlines() if line.startswith("read_spef ")
    }
    for script in scripts:
        lines = script.splitlines()
        read_spef = _only_line(lines, "read_spef ")
        begin = lines.index(_MCP_BEGIN_LINE)
        end = lines.index(_MCP_END_LINE)
        # measured on the annotated design, before the main timing metrics
        assert read_spef < begin < end < lines.index(_WORST_SLACK)
        assert lines[read_spef] == read_spef_line  # the same SPEF
        # the resolution block and every remaining tagged pair: pre-SPEF
        assert lines.index("proc klt_mcp_end_objs {klt_sel} {") < read_spef
        assert _applied(lines) and max(_applied(lines)) < read_spef
    # each without-run drops exactly its own entry's pair
    assert [len(_applied(script.splitlines())) for script in scripts] == [4, 2, 2]
    assert not any(line.endswith(";# klt mcp 0") for line in scripts[1].splitlines())
    assert not any(line.endswith(";# klt mcp 1") for line in scripts[2].splitlines())


def test_spef_measurement_follows_the_delay_fingerprints(tmp_path, monkeypatch):
    """The measurement sits after the whole parasitic block, so the
    pre/post-SPEF delay fingerprints keep bracketing ``read_spef`` with the
    tagged pairs applied."""
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        spef="top.spef",
        constraints=_multicycle_constraints(),
    )
    scripts = _stub_openroad_multicycle(monkeypatch, _mcp_stdout(1.0, -1.0, 0.5))
    run_sta(request_path)
    lines = scripts[0].splitlines()
    fingerprint = "report_checks -path_delay min_max -digits 6 -unconstrained"
    pre = lines.index(fingerprint)
    read_spef = _only_line(lines, "read_spef ")
    post = lines.index(fingerprint, pre + 1)
    assert max(_applied(lines)) < pre < read_spef < post < lines.index(_MCP_BEGIN_LINE)


_QUERY = (
    "catch {find_timing_paths -path_delay max -group_path_count 1 "
    "-endpoint_path_count 1}"
)


@pytest.mark.parametrize(
    ("setup", "spef"),
    [(_setup_verilog_success_env, None), (_setup_success_env, "top.spef")],
    ids=["verilog", "def+spef"],
)
def test_the_timing_query_sits_with_the_resolution(tmp_path, monkeypatch, setup, spef):
    """Issue #11865: the block's one bounded timing query -- the engine's
    ``clocks`` lookup is a clock-network search until some timing has run
    -- sits with the resolution in both input modes: after the I/O
    constraints, immediately ahead of the loop, and so ahead of the SPEF
    and its delay fingerprints, the applied pairs and every report. Nothing
    else moved."""
    if spef:
        _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    scripts = _stub_openroad_multicycle(
        monkeypatch, _mcp_stdout(5.46515, -0.53485, 2.29215)
    )
    overrides = {"spef": spef} if spef else {}
    run_sta(
        setup(tmp_path, monkeypatch, constraints=_multicycle_constraints(), **overrides)
    )
    for script in scripts:
        lines = script.splitlines()
        assert lines.count(_QUERY) == 1
        query = lines.index(_QUERY)
        create_clock = next(
            i for i, line in enumerate(lines) if line.startswith("create_clock")
        )
        assert create_clock < query and all(query < i for i in _applied(lines))
        assert lines[query + 1].startswith("foreach {klt_i ")
        if spef:
            fingerprint = "report_checks -path_delay min_max -digits 6 -unconstrained"
            assert query < lines.index(fingerprint) < _only_line(lines, "read_spef ")
        assert query < lines.index(_WORST_SLACK)


@pytest.mark.parametrize(
    "setup", [_setup_verilog_success_env, _setup_success_env], ids=["verilog", "def"]
)
def test_without_spef_the_whole_block_keeps_its_place(tmp_path, monkeypatch, setup):
    """A session that reads no SPEF keeps the #6921 order in both input
    modes: the whole block, measurement included, stays contiguous after the
    constraints and before the wire-load / clock lines and every report."""
    request_path = setup(tmp_path, monkeypatch, constraints=_multicycle_constraints())
    scripts = _stub_openroad_multicycle(
        monkeypatch, _mcp_stdout(5.46515, -0.53485, 2.29215)
    )
    run_sta(request_path)
    block = multicycle_lines(validate_multicycle_paths({"multicycle_paths": [_ENTRY]}))
    # the with-run carries the whole block; the without-run, the block minus
    # entry 0's tagged pair -- both contiguous, i.e. in the #6921 order
    expected = (block, without_script_lines(block, 0))
    for script, piece in zip(scripts, expected, strict=True):
        assert "read_spef" not in script
        assert "\n".join(piece) + "\n" in script
        begin = script.index(_MCP_BEGIN_LINE)
        assert begin < script.index(_WORST_SLACK) < script.index("report_power_metric")


def test_spef_without_entries_leaves_read_spef_bracketed(tmp_path, monkeypatch):
    """The reorder moves only the measurement: a SPEF-backed request with no
    entries emits no multicycle Tcl and keeps ``read_spef`` bracketed by its
    own markers, byte-identical for an omitted and an empty list."""
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    scripts = {}
    for value in (None, []):
        request_path = _setup_success_env(
            tmp_path,
            monkeypatch,
            spef="top.spef",
            constraints=_multicycle_constraints(multicycle_paths=value),
        )
        generated = _stub_openroad_multicycle(monkeypatch, {"with": "", "without": {}})
        report = run_sta(request_path)
        (script,) = generated
        scripts[str(value)] = script
        assert "multicycle_paths" not in report
        lines = script.splitlines()
        read_spef = _only_line(lines, "read_spef ")
        assert lines[read_spef - 1] == 'puts "===KLT_STA_SPEF_READ_BEGIN==="'
        assert lines[read_spef + 1] == 'puts "===KLT_STA_SPEF_READ_END==="'
        assert _MCP_BEGIN_LINE not in lines
        assert not _applied(lines)
    assert scripts["None"] == scripts["[]"]


@_LIVE_ONLY
def test_live_engine_multicycle_slack_is_the_annotated_number(tmp_path):
    """Issue #10097 on the pinned engine, DEF + SPEF: the entry's slack is
    the post-``read_spef`` number. The fixture's ``q1`` net carries 6 pF on
    ``ff1/Q``, so the same DEF times differently with and without its SPEF;
    the entry's "without" baseline (a single-cycle check, as with no entry)
    must equal the annotated one. Measured before ``read_spef`` -- the bug
    -- it equalled the unannotated one."""
    fixture = Path(__file__).parent / "fixtures" / "sta_electrical_checks"

    def request(folder: str, *, spef: bool, multicycle: bool) -> str:
        constraints = {
            "clock_port": "clk",
            "clock_period_ns": 2.0,
            "input_delay_ns": 0.0,
            "output_delay_ns": 0.0,
            "report_ports": ["q1"],
        }
        if multicycle:
            constraints["multicycle_paths"] = [
                {"from": "ff1", "to_port": "q1", "setup": 2, "hold": 1}
            ]
        req = {
            "def": str(fixture / "top.def"),
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "ff_n40C_1v95"},
            "constraints": constraints,
        }
        if spef:
            req["spef"] = str(fixture / "top.spef")
        (tmp_path / folder).mkdir()
        return _write_request(tmp_path / folder / "request.json", req)

    def q1_slack(folder: str, *, spef: bool) -> float:
        report = run_sta(
            request(folder, spef=spef, multicycle=False), pdk_variant="sky130A"
        )
        return report["port_paths"]["q1"]["setup"]["slack_ns"]

    annotated = q1_slack(spef=True, folder="annotated")
    unannotated = q1_slack(spef=False, folder="unannotated")
    (record,) = run_sta(
        request("entries", spef=True, multicycle=True), pdk_variant="sky130A"
    )["multicycle_paths"]

    # The SPEF moved the path: the two plain numbers are not one number.
    assert abs(annotated - unannotated) > 0.1
    assert record["matched_endpoints"] == 1
    assert record["setup_slack_ns"]["without"] == pytest.approx(annotated, abs=1e-5)
