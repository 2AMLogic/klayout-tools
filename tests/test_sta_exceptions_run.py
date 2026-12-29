"""``run_sta`` end-to-end for the endpoint-selected ``klt sta`` timing
exceptions (issue #11551): the stubbed-engine integration (where the two
blocks sit in the generated session, the response on both response shapes
and in both input modes, request-error surfacing, legacy byte-identity) and
request-error surfacing and legacy byte-identity. The pinned-engine
regressions the issue asked for live in ``test_sta_exceptions_live.py``; the
offline validator/emitter/parse tests in ``test_sta_exceptions.py`` and
``test_sta_exceptions_tcl.py``."""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools._sta_exceptions import PD_BEGIN, PD_END
from klayout_tools._sta_multicycle import MCP_BEGIN
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _write,
)
from test_sta_exceptions import _CUT, _DELAY
from test_sta_multicycle import _ENTRY
from test_sta_multicycle_run import _stub_openroad_multicycle

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CUT_LINES = ["set_false_path -from $klt_fp_from(0) -to $klt_fp_to(0)"]
_DELAY_LINES = [
    "set_max_delay 3.0 -from $klt_pd_from(0) -to $klt_pd_to(0)",
    "set_min_delay 0.2 -from $klt_pd_from(0) -to $klt_pd_to(0)",
]
_BOTH = {"path_delays": [{**_DELAY, "min": 0.2}], "false_paths": [_CUT]}
_WORST_SLACK = "report_worst_slack_metric -setup"


def _constraints(**overrides) -> dict:
    constraints = {"clock_port": "clk", "clock_period_ns": 2.0}
    constraints.update(overrides)
    return constraints


def _pd_stdout(setup: float = 2.6, hold: float = 0.1) -> str:
    return (
        f"{PD_BEGIN}\nPD\t0\tmax\t{setup}\tff_b/D\n"
        f"PD\t0\tmin\t{hold}\tff_b/D\n{PD_END}\n"
    )


def _stub(monkeypatch, stdout: str | None = None) -> list[str]:
    return _stub_openroad_multicycle(
        monkeypatch, {"with": _pd_stdout() if stdout is None else stdout, "without": {}}
    )


# -- run_sta integration (stubbed engine, no engine needed) ----------------- #


def test_run_sta_applies_both_exceptions_after_the_delays(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_constraints(**_BOTH)
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    (script,) = scripts
    # the false-path block, then the path-delay block, in that order
    assert script.index("set klt_fp_errors {}") < script.index(_CUT_LINES[0])
    assert script.index(_CUT_LINES[0]) < script.index("set klt_pd_errors {}")
    assert (
        script.index("set klt_pd_errors {}")
        < script.index(_DELAY_LINES[0])
        < script.index(_DELAY_LINES[1])
    )
    # after the I/O delay seam and the design, before every report command
    assert script.index("create_clock") < script.index("proc klt_fp_end_objs")
    assert script.index("link_design") < script.index("proc klt_fp_end_objs")
    assert (
        script.index(_DELAY_LINES[1])
        < script.index(PD_BEGIN)
        < script.index(_WORST_SLACK)
    )
    assert (
        "set_false_path -from [get_ports" not in script
    )  # the legacy cut is not this one
    assert report["path_delays"] == [
        {
            "index": 0,
            "from": "p*",
            "through": None,
            "to": "p_s*",
            "max": 3.0,
            "min": 0.2,
            "ignore_clock_latency": False,
            "matched_endpoints": 1,
            "setup_slack_ns": 2.6,
            "hold_slack_ns": 0.1,
        }
    ]
    assert report["false_paths"] == [
        {"index": 0, "from_port": "rst_n", "through": None, "to": "ff_b*"}
    ]
    for legacy in ("false_path_from", "false_path_edges", "multicycle_paths"):
        assert legacy not in report
    # the normal timing and completeness results are retained
    assert report["worst_slack_ns"] is not None and report["timing_status"]
    assert "constraint_completeness" in report


def test_run_sta_without_the_fields_is_byte_identical(tmp_path, monkeypatch):
    for extra in ({}, {"path_delays": [], "false_paths": []}):
        request_path = _setup_verilog_success_env(
            tmp_path, monkeypatch, constraints=_constraints(**extra)
        )
        scripts = _stub(monkeypatch)
        report = run_sta(request_path)
        assert "path_delays" not in report and "false_paths" not in report
        assert "klt_pd_" not in scripts[0] and "klt_fp_" not in scripts[0]
        assert "set_max_delay" not in scripts[0] and "set_false_path" not in scripts[0]


def test_run_sta_def_mode_places_the_blocks_after_the_design(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_constraints(**_BOTH)
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    (script,) = scripts
    assert (
        script.index("read_def")
        < script.index("proc klt_fp_end_objs")
        < script.index(_WORST_SLACK)
    )
    assert report["path_delays"][0]["setup_slack_ns"] == 2.6
    assert report["false_paths"][0]["to"] == "ff_b*"


def test_run_sta_spef_session_reads_the_spef_before_the_blocks(tmp_path, monkeypatch):
    _write(tmp_path / "top.spef", "*D_NET clk 0.01\n*END\n")
    request_path = _setup_success_env(
        tmp_path, monkeypatch, spef="top.spef", constraints=_constraints(**_BOTH)
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    # after read_spef and its annotation evidence, ahead of every report
    lines = scripts[0].splitlines()
    read_spef = next(i for i, line in enumerate(lines) if line.startswith("read_spef "))
    assert lines[read_spef + 1] == 'puts "===KLT_STA_SPEF_READ_END==="'
    assert (
        read_spef
        < lines.index('puts "===KLT_STA_DRIVER_NETS_BEGIN==="')
        < lines.index('puts "===KLT_STA_DRIVER_NETS_END==="')
        < lines.index('puts "===KLT_STA_LOADLESS_INPUTS_BEGIN==="')
        < lines.index('puts "===KLT_STA_LOADLESS_INPUTS_END==="')
        < lines.index("set klt_fp_errors {}")
        < lines.index(_DELAY_LINES[1])
        < lines.index(_WORST_SLACK)
    )
    assert report["path_delays"][0]["matched_endpoints"] == 1


def test_run_sta_multicycle_measurement_sees_the_exceptions(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(multicycle_paths=[_ENTRY], **_BOTH),
    )
    scripts = _stub_openroad_multicycle(
        monkeypatch, {"with": _pd_stdout(), "without": {}}
    )
    run_sta(request_path)
    lines = scripts[0].splitlines()
    at = lines.index(f'puts "{MCP_BEGIN}"')
    assert lines[at - 1] == f'puts "{PD_END}"'
    order = [
        lines.index(line) for line in (*_CUT_LINES, *_DELAY_LINES, f'puts "{PD_BEGIN}"')
    ]
    assert order == sorted(order) and order[-1] < at
    # the multicycle resolution and pairs keep their place ahead of the parasitics
    assert lines.index(
        "set_multicycle_path 4 -setup -from $klt_mcp_from(0) -to $klt_mcp_to(0) "
        ";# klt mcp 0"
    ) < lines.index(_CUT_LINES[0])
    # the per-entry "without" session keeps the exceptions (only the pair goes)
    without = scripts[1]
    assert _DELAY_LINES[0] in without and _CUT_LINES[0] in without
    assert "set_multicycle_path" not in without


def test_run_sta_multi_corner_applies_every_session_and_hoists_the_cuts(
    tmp_path, monkeypatch
):
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=_constraints(**_BOTH)
    )
    scripts = _stub(monkeypatch)

    report = run_sta(request_path)

    assert len(scripts) == 2
    for script in scripts:
        assert _CUT_LINES[0] in script and _DELAY_LINES[1] in script
    assert "path_delays" not in report  # measured per corner, never hoisted
    assert [
        entry["path_delays"][0]["setup_slack_ns"] for entry in report["corners"]
    ] == [2.6, 2.6]
    assert report["false_paths"] == [
        {"index": 0, "from_port": "rst_n", "through": None, "to": "ff_b*"}
    ]
    assert all("false_paths" not in entry for entry in report["corners"])


def test_run_sta_false_path_selector_error_names_the_field(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        constraints=_constraints(false_paths=[{**_CUT, "from_port": "nope"}]),
    )
    block = (
        "===KLT_STA_FPERR_BEGIN===\nFPERR\t0\tfrom_port matched_nothing\n"
        "===KLT_STA_FPERR_END===\n"
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="unknown \n")
        return fake_completed(returncode=3, stdout=block)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request_path)
    assert str(excinfo.value).startswith("constraints.false_paths rejected: ")
    assert (
        "constraints.false_paths[0].from_port matches no port in the linked design"
        in str(excinfo.value)
    )


def test_run_sta_false_path_unconnected_selection_is_a_request_error(
    tmp_path, monkeypatch
):
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_constraints(false_paths=[_CUT])
    )
    block = (
        "===KLT_STA_FPERR_BEGIN===\nFPERR\t0\tno timed path connects the selection\n"
        "===KLT_STA_FPERR_END===\n"
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="unknown \n")
        return fake_completed(returncode=3, stdout=block)

    patch_openroad_run(monkeypatch, fake_run)
    with pytest.raises(
        PostRouteStaError, match="no timed path runs through it"
    ) as excinfo:
        run_sta(request_path)
    assert "constraints.false_paths[1]" not in str(excinfo.value)
    assert "constraints.false_paths[0]" in str(excinfo.value)


def test_run_sta_path_delay_without_a_timed_path_is_a_request_error(
    tmp_path, monkeypatch
):
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_constraints(path_delays=[_DELAY])
    )
    _stub(monkeypatch, f"{PD_BEGIN}\n{PD_END}\n")
    with pytest.raises(PostRouteStaError) as excinfo:
        run_sta(request_path)
    assert str(excinfo.value) == (
        "constraints.path_delays[0] rejected: the selection (from 'p*' to 'p_s*') "
        "matches existing objects but no timed path runs through it -- an "
        "exception must select at least one timed path"
    )


def test_run_sta_rejects_malformed_entries_before_the_engine(tmp_path, monkeypatch):
    for field, entry, message in (
        (
            "path_delays",
            {**_DELAY, "max": float("nan")},
            "must be a finite non-negative",
        ),
        ("path_delays", {"from": "p*", "max": 1}, "\\[0\\]\\.to must be a non-empty"),
        ("path_delays", {**_DELAY, "setup": 2}, "unknown key\\(s\\): setup"),
        ("false_paths", {"from_port": "rst_n"}, "\\[0\\]\\.to must be a non-empty"),
    ):
        request_path = _setup_verilog_success_env(
            tmp_path, monkeypatch, constraints=_constraints(**{field: [entry]})
        )

        def fail_run(*args, **kwargs):
            raise AssertionError("engine must not run for an invalid request")

        patch_openroad_run(monkeypatch, fail_run)
        with pytest.raises(PostRouteStaError, match=message) as excinfo:
            run_sta(request_path)
        assert f"constraints.{field}[0]" in str(excinfo.value)
