"""`klt sta` `path_classes` (issue #11747) on a response: the block
`report_path_classes` adds to the single-corner response and to every
`corners[]` entry, its register-net fields, and the text rendering. The
request field, the Tcl and the parser are in
`test_post_route_sta_path_classes.py`, which also holds the stubbed-engine
rows replayed here; the real-engine checks are in
`test_post_route_sta_path_classes_run.py`.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import post_route_sta, post_route_sta_path_classes
from klayout_tools._digest import canonical_json_sha256
from klayout_tools.cli import main, sta_cmd
from klayout_tools.post_route_sta import run_sta
from klayout_tools.post_route_sta_path_classes import (
    _PATH_CLASSES_BEGIN,
    _PATH_CLASSES_END,
    CLASSES,
    OUTSIDE,
)
from test_post_route_sta import (
    _boundary_constraints,
    _setup_multi_corner_env,
    _setup_verilog_success_env,
    _stub_openroad_capture,
)
from test_post_route_sta_path_classes import (
    _EXPECTED,
    _ROWS,
    _block,
    _path,
    _retotal,
    _side,
)
from test_post_route_sta_register_nets_run import _net_block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BEGIN, _END = f'puts "{_PATH_CLASSES_BEGIN}"', f'puts "{_PATH_CLASSES_END}"'


# -- session ----------------------------------------------------------------- #

_SESSION = {
    "tech_lef": "/pdk/tech.lef",
    "cell_lef": "/pdk/cells.lef",
    "liberty_path": "/pdk/lib.lib",
    "clock_port": "clk",
    "clock_period_ns": 2.5,
}


def test_path_class_query_runs_after_the_spef_and_the_exceptions():
    lines = post_route_sta._sta_script_lines(
        def_path="/design/top.def",
        spef_path="/design/top.spef",
        multicycle_lines=["set_multicycle_path -setup 2 -from a -to b"],
        false_path_from=["a_in"],
        report_path_classes=True,
        **_SESSION,
    )

    def at(needle: str) -> int:
        return next(i for i, line in enumerate(lines) if needle in line)

    assert (
        at("set_false_path -from")
        < at("set_multicycle_path")
        < at("read_spef /design/top.spef")
        < at(_PATH_CLASSES_BEGIN)
        < at(post_route_sta._COMPLETENESS_BEGIN)
    )
    # After the definition of the proc that notes the pins, before the query
    # that resolves them into register nets.
    assert (
        at("proc klt_note_path_pins")
        < at(_PATH_CLASSES_BEGIN)
        < at("proc klt_register_net")
    )
    netlist = post_route_sta._sta_netlist_script_lines(
        verilog_path="/design/top.v",
        hdl_toplevel="top",
        report_path_classes=True,
        **_SESSION,
    )
    assert _BEGIN in netlist and _END in netlist


def test_session_without_report_path_classes_has_no_path_class_tcl():
    lines = post_route_sta._sta_script_lines(def_path="/design/top.def", **_SESSION)

    assert not any("KLT_STA_PATH_CLASSES" in line or "klt_pc" in line for line in lines)


# -- response ---------------------------------------------------------------- #


def _append_stdout(monkeypatch, blocks: dict) -> None:
    """Make each stubbed engine run also print its own corner's text."""
    inner = post_route_sta.subprocess.run

    def run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if completed.stdout and post_route_sta._WORST_PATHS_BEGIN in completed.stdout:
            script = Path(cmd[5]).read_text(encoding="utf-8")
            corner = next(c for c in blocks if c is None or f"__{c}.lib" in script)
            completed.stdout += blocks[corner]
        return completed

    patch_openroad_run(monkeypatch, run)


def _setup(tmp_path, monkeypatch, stdout: str, **constraints) -> tuple[str, list]:
    """A single-corner boundary request whose engine run also prints
    ``stdout``; returns the request path and the generated scripts."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, constraints=_boundary_constraints(**constraints)
    )
    scripts = _stub_openroad_capture(monkeypatch, {None: "boundary_tt_025C_1v80"})
    _append_stdout(monkeypatch, {None: stdout})
    return request_path, scripts


def _comparable_report(request_path: str, report: dict) -> dict:
    """Check the digest of each request (#11143) before comparing the results.
    The digest includes the flag even when it is false. The engine log also
    varies by invocation."""
    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    provenance = report["provenance"].copy()
    assert provenance.pop("request_sha256") == canonical_json_sha256(request)
    comparable = {**report, "provenance": provenance}
    del comparable["engine_log"]
    return comparable


def test_run_sta_report_path_classes_adds_the_block_and_leaves_the_rest(
    tmp_path, monkeypatch
):
    request_path, scripts = _setup(
        tmp_path, monkeypatch, _block(*_ROWS), report_path_classes=True
    )

    report = run_sta(request_path)

    assert _BEGIN in scripts[0]
    assert report.pop("path_classes") == _EXPECTED
    (tmp_path / "plain").mkdir()
    plain_request = _setup_verilog_success_env(
        tmp_path / "plain", monkeypatch, constraints=_boundary_constraints()
    )
    plain = run_sta(plain_request)

    assert "path_classes" not in plain
    assert _comparable_report(request_path, report) == _comparable_report(
        plain_request, plain
    )


def test_run_sta_without_report_path_classes_emits_nothing(tmp_path, monkeypatch):
    """Omitted and `false` give the same timing results: no query, no block,
    no key, even when the engine prints one."""
    seen = {}
    for name, extra in (("omitted", {}), ("false", {"report_path_classes": False})):
        request_path, scripts = _setup(
            tmp_path / name, monkeypatch, _block(*_ROWS), **extra
        )

        report = run_sta(request_path)

        script = scripts[0].replace(str(tmp_path / name), "<dir>")
        assert "KLT_STA_PATH_CLASSES" not in script and "klt_pc" not in script
        assert "path_classes" not in report
        comparable = _comparable_report(request_path, report)
        seen[name] = (script, json.dumps(comparable, sort_keys=True))
    assert seen["omitted"] == seen["false"]


def test_run_sta_reports_path_classes_per_corner(tmp_path, monkeypatch):
    request_path = _setup_multi_corner_env(
        tmp_path,
        monkeypatch,
        constraints=_boundary_constraints(report_path_classes=True),
    )
    scripts = _stub_openroad_capture(
        monkeypatch,
        {
            "tt_025C_1v80": "boundary_tt_025C_1v80",
            "ss_100C_1v60": "boundary_ss_100C_1v60",
        },
    )
    failing = tuple(
        row.replace(
            "COUNT\tinput_to_reg\tmax\t1\t1\t0", "COUNT\tinput_to_reg\tmax\t1\t1\t1"
        ).replace(
            "PATH\tinput_to_reg\tmax\tsetup\t1.7987513700745694e-9",
            "PATH\tinput_to_reg\tmax\tsetup\t-1.25e-12",
        )
        for row in _ROWS
    )
    _append_stdout(
        monkeypatch,
        {
            "tt_025C_1v80": _block(*_ROWS),
            "ss_100C_1v60": _block(*failing),
        },
    )

    report = run_sta(request_path)

    assert "path_classes" not in report
    assert len(scripts) == 2
    for script in scripts:
        assert _BEGIN in script
    tt, ss = (entry["path_classes"] for entry in report["corners"])
    assert tt == _EXPECTED
    assert ss["input_to_reg"]["setup"] == _side(
        1, 1, _path("setup", "d_in", "ff_a/D", -0.00125), 1
    )
    assert {k: v for k, v in ss.items() if k != "input_to_reg"} == {
        k: v for k, v in _EXPECTED.items() if k != "input_to_reg"
    }


def test_run_sta_path_class_rows_name_their_register_nets(tmp_path, monkeypatch):
    request_path, _ = _setup(
        tmp_path, monkeypatch, _block(*_ROWS), report_path_classes=True
    )
    _append_stdout(
        monkeypatch,
        {
            None: _net_block(
                {
                    "ff_a/Q": "n1",
                    "ff_a/D": "n1",
                    "ff_b/Q": "q",
                    "ff_b/D": "q",
                    "ff_b/RESET_B": "q",
                }
            )
        },
    )

    report = run_sta(request_path)

    rows = [
        side["worst_path"]
        for name in (*CLASSES, OUTSIDE)
        for side in report["path_classes"][name].values()
        if side["worst_path"]
    ]
    assert Counter(
        (row["startpoint_register_net"], row["endpoint_register_net"]) for row in rows
    ) == Counter(
        {
            ("n1", "q"): 2,  # reg_to_reg: ff_a/Q -> ff_b/D
            (None, "n1"): 2,  # input_to_reg: d_in -> ff_a/D
            (None, "q"): 2,  # input_to_async: rst_n -> ff_b/RESET_B
            ("q", None): 2,  # reg_to_output: ff_b/Q -> q
        }
    )


def test_run_sta_path_classes_unavailable_when_the_engine_prints_nothing(
    tmp_path, monkeypatch
):
    request_path, _ = _setup(tmp_path, monkeypatch, "", report_path_classes=True)

    report = run_sta(request_path)

    block = report["path_classes"]
    assert block["status"] == "unavailable"
    assert block["reason"] == "path-class records absent from engine output"
    assert block["reg_to_reg"]["setup"]["timed_endpoints"] is None
    assert report["setup_violation_count"] == 0  # the corner's own count is untouched


# -- text -------------------------------------------------------------------- #


def test_text_reports_path_classes_and_ideal_clock_skew(tmp_path, monkeypatch, capsys):
    request_path, _ = _setup(
        tmp_path, monkeypatch, _block(*_ROWS), report_path_classes=True
    )

    assert main(["sta", request_path, "--format", "text"]) == 0

    out = capsys.readouterr().out
    assert "path_classes.reg_to_reg.setup: reachable=1 timed=1 violating=0" in out
    assert "clock_skew_ns: 0 (propagated through the clock network;" in out
    assert "not in the reported slacks, which use ideal clocks)" in out


def test_print_text_renders_one_line_per_class_and_side(capsys):
    sta_cmd._print_path_classes(
        post_route_sta_path_classes._path_class_block(_block(*_ROWS)), indent="  "
    )

    assert capsys.readouterr().out == (
        "  path_classes.reg_to_reg.setup: reachable=1 timed=1 violating=0 "
        "worst=setup ff_a/Q -> ff_b/D slack_ns=1.54098\n"
        "  path_classes.reg_to_reg.hold: reachable=1 timed=1 violating=0 "
        "worst=hold ff_a/Q -> ff_b/D slack_ns=0.38927\n"
        "  path_classes.input_to_reg.setup: reachable=1 timed=1 violating=0 "
        "worst=setup d_in -> ff_a/D slack_ns=1.79875\n"
        "  path_classes.input_to_reg.hold: reachable=1 timed=1 violating=0 "
        "worst=hold d_in -> ff_a/D slack_ns=0.12772\n"
        "  path_classes.input_to_async.setup: reachable=1 timed=1 violating=0 "
        "worst=recovery rst_n -> ff_b/RESET_B slack_ns=1.72827\n"
        "  path_classes.input_to_async.hold: reachable=1 timed=1 violating=0 "
        "worst=removal rst_n -> ff_b/RESET_B slack_ns=0.20441\n"
        "  path_classes.reg_to_output.setup: reachable=1 timed=1 violating=0 "
        "worst=output_setup ff_b/Q -> q slack_ns=1.58789\n"
        "  path_classes.reg_to_output.hold: reachable=1 timed=1 violating=0 "
        "worst=output_hold ff_b/Q -> q slack_ns=0.37213\n"
        "  path_classes.outside_classes.setup: timed=0 violating=0\n"
        "  path_classes.outside_classes.hold: timed=0 violating=0\n"
    )


def test_print_text_renders_the_reason_when_no_count_was_read(capsys):
    sta_cmd._print_path_classes(
        post_route_sta_path_classes._path_class_block("no markers here"), indent=""
    )

    assert capsys.readouterr().out == (
        "path_classes: unavailable (path-class records absent from engine output)\n"
    )


def test_print_text_keeps_the_counts_of_an_inconsistent_block(capsys):
    stdout = _block(*_retotal(max="TOTAL\tmax\t3\t4\t0"))
    sta_cmd._print_path_classes(
        post_route_sta_path_classes._path_class_block(stdout), indent=""
    )

    out = capsys.readouterr().out
    assert out.startswith("path_classes: inconsistent (setup: the launch queries")
    assert "path_classes.reg_to_reg.setup: reachable=1 timed=1 violating=0" in out


def test_print_text_prints_nothing_without_the_block(capsys):
    sta_cmd._print_path_classes(None, indent="")

    assert capsys.readouterr().out == ""
