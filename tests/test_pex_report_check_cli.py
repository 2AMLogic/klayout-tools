"""``klt pex --check`` at the CLI (issue #10806): exit codes, text and JSON
output, the arguments it refuses, and a round trip through a real run.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.pex_report_check import (
    EDIT,
    LAYOUT_FIELD,
    REFERENCE,
    REQUEST,
    ROLES,
    _command_envelope,
    _drifted,
    _envelope,
    _row,
    _sha,
    _tree_snapshot,
    _write,
)
from helpers.pex_report_check import tree as tree
from klayout_tools.cli import main, pex_check_cmd


def test_cli_check_needs_no_run_inputs_and_writes_nothing(tree, capsys):
    report = _write(tree, _envelope(tree))
    before = _tree_snapshot(tree.root)
    assert main(["pex", "--check", report, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "match"
    assert payload["report"] == report
    assert _tree_snapshot(tree.root) == before


def test_cli_drift_is_exit_3_and_text_names_the_field(tree, capsys):
    report = _write(tree, _envelope(tree))
    tree.request.write_bytes(tree.request.read_bytes() + EDIT)
    assert main(["pex", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "status: drifted" in out
    assert f"[DRIFTED] {REQUEST}" in out
    assert f"[OK] {LAYOUT_FIELD}" in out
    assert "not checked: nested_includes" in out
    assert "not checked: deck" in out
    assert "measure_command" not in out


def test_cli_deleted_input_text_says_where_it_was_looked_for(tree, capsys):
    report = _write(tree, _envelope(tree))
    tree.layout.unlink()
    assert main(["pex", "--check", report]) == 3
    out = capsys.readouterr().out
    assert f"[DRIFTED] {LAYOUT_FIELD}" in out
    assert f"input not found: {tree.layout}" in out


def test_cli_measure_command_text_says_the_command_is_unchecked(tree, capsys):
    report = _write(tree, _command_envelope(tree))
    assert main(["pex", "--check", report]) == 0
    out = capsys.readouterr().out
    assert "status: match" in out
    assert "not checked: measure_command" in out


def test_cli_unreadable_report_is_exit_1_with_the_error_envelope(tmp_path, capsys):
    report = tmp_path / "pex.json"
    report.write_text("{not json")
    assert main(["pex", "--check", str(report), "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "pex"
    assert "not valid JSON" in error["message"]


@pytest.mark.parametrize(
    "argv",
    [
        ["top.gds"],
        ["tb.json", "tb2.json"],
        ["-o", "out.spice"],
        ["--envelope-out", "envelope.json"],
        ["--attach", "pex-submit.json"],
        ["--submit-only"],
        ["--resume"],
        ["--dry-run"],
    ],
)
def test_cli_check_refuses_run_inputs_and_run_modes(
    tree, tmp_path, monkeypatch, capsys, argv
):
    """``--check`` takes its report as its own argument: a layout, a
    testbench, or a flag that runs, collects or writes a run is a usage
    error (exit 2) that names the flag, and nothing is written."""
    report = _write(tree, _envelope(tree))
    scratch = tmp_path / "cwd"
    scratch.mkdir()
    monkeypatch.chdir(scratch)
    before = _tree_snapshot(tree.root)
    assert main(["pex", "--check", report, "--format", "json", *argv]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "pex"
    assert "cannot be combined" in error["message"]
    assert argv[0] in error["message"]
    assert list(scratch.iterdir()) == []
    assert _tree_snapshot(tree.root) == before


def test_cli_text_misuse_is_a_plain_stderr_line(tree, capsys):
    report = _write(tree, _envelope(tree))
    assert main(["pex", "--check", report, "top.gds"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("klt pex: --check takes its report as its own")
    assert "<layout> (top.gds)" in captured.err


def test_cli_without_check_still_runs_a_pex_report(tree, monkeypatch, capsys):
    """The dispatch module defers every non-``--check`` invocation to the
    run path unchanged (a run's ``args`` carry ``check: None``)."""
    import klayout_tools.cli.pex_cmd as pex_cmd

    monkeypatch.setattr(
        pex_cmd, "run_pex", lambda *a, **k: {"schema_version": 2, "status": "submitted"}
    )
    argv = [
        "pex",
        str(tree.layout),
        str(tree.request),
        "--deck",
        "sky130",
        "--format",
        "json",
    ]
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out) == {
        "schema_version": 2,
        "status": "submitted",
    }


def test_a_real_run_pex_report_round_trips(tmp_path, monkeypatch, capsys):
    """The writer's own envelope verifies. A real ``klt pex`` run -- the
    extraction included, only the two simulator calls faked -- writes a
    report that ``--check`` reads back ``match``; an edit to the layout, or
    to a testbench request, drifts exactly that row."""
    pytest.importorskip("klayout.db")

    from test_pex import _install_two_call_fake_run_sim, _mim_pex_inputs

    (tmp_path / ".git").mkdir()
    layout, request = (str(path) for path in _mim_pex_inputs(tmp_path))
    _install_two_call_fake_run_sim(monkeypatch)
    report_path = tmp_path / "evidence" / "pex.json"
    report_path.parent.mkdir()
    main(
        [
            "pex",
            layout,
            request,
            "--deck",
            "gf180mcu",
            "-o",
            str(tmp_path / "pex.spice"),
            "--envelope-out",
            str(report_path),
            "--format",
            "json",
        ]
    )
    capsys.readouterr()
    written = json.loads(report_path.read_text())
    assert written["status"] == "pass"
    assert written["provenance"]["input"]["content_hash"] == _sha(Path(layout))

    before = _tree_snapshot(tmp_path)
    assert main(["pex", "--check", str(report_path), "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "match"
    assert [check["field"] for check in payload["checks"]] == list(ROLES)
    assert _tree_snapshot(tmp_path) == before

    Path(layout).write_bytes(Path(layout).read_bytes() + b"\x00")
    assert main(["pex", "--check", str(report_path), "--format", "json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "drifted"
    assert _drifted(payload) == [LAYOUT_FIELD]

    Path(layout).write_bytes(
        Path(layout).read_bytes()[:-1]
    )  # restored: the layout row matches again
    Path(request).write_text(Path(request).read_text() + "\n")
    assert main(["pex", "--check", str(report_path), "--format", "json"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert _drifted(payload) == [REQUEST]
    assert _row(payload, LAYOUT_FIELD)["match"] is True


def test_cli_text_prints_why_a_digest_cannot_be_confirmed(tree, capsys):
    """A row that names no file to re-hash -- redacted, or never recorded --
    says so under its ``expected``/``actual`` lines rather than reading as
    an ordinary mismatch."""
    data = _envelope(tree)
    data["reference_netlist"] = {"path": None, "scope": "external"}
    del data["testbenches"][0]["request_sha256"]
    assert main(["pex", "--check", _write(tree, data)]) == 3
    out = capsys.readouterr().out
    assert f"[DRIFTED] {REFERENCE}" in out
    assert (
        f"error: {REFERENCE}: the report records this input with scope 'external'"
        " and names no path" in out
    )
    assert f"[DRIFTED] {REQUEST}" in out
    assert f"error: {REQUEST}: the report records no {REQUEST}_sha256 digest" in out
    assert f"[OK] {LAYOUT_FIELD}" in out


def test_cli_unreadable_input_is_exit_3_with_a_json_payload(tree, capsys):
    report = _write(tree, _envelope(tree))
    tree.request.chmod(0)
    if os.access(tree.request, os.R_OK):
        pytest.skip("this user can read a mode-000 file")
    assert main(["pex", "--check", report, "--format", "json"]) == 3
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert _drifted(payload) == [REQUEST]
    assert "Permission denied" in _row(payload, REQUEST)["error"]


def test_cli_text_error_line_escapes_control_characters(capsys):
    check = {"field": "f", "expected": None, "actual": None, "match": False}
    check["error"] = "a\n  [OK] forged\x1b[0m"
    pex_check_cmd._render({"report": "r.json", "status": "drifted", "checks": [check]})
    out = capsys.readouterr().out
    assert "      error: f: a\\n  [OK] forged\\x1b[0m\n" in out


@pytest.mark.parametrize(
    "argv, code",
    [
        (["--check", "no\nsuch.json"], 1),
        (["--check", "r.json", "no\nsuch.gds"], 2),
        (["--check", "r.json", "-o", "no\nsuch.spice"], 2),
    ],
)
def test_cli_text_error_cannot_be_split_by_a_caller_string(
    tmp_path, monkeypatch, capsys, argv, code
):
    monkeypatch.chdir(tmp_path)
    assert main(["pex", *argv]) == code
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "no\\nsuch" in err
