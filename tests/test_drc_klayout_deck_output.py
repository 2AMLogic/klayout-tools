"""``deck_output`` additive-evidence tests (issue #6613; split from
test_drc_klayout_engine.py, which is size-ratcheted -- do not grow it)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import klayout_tools.drc_klayout_engine as engine_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools import drc_batch
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, run_drc_klayout_engine
from test_drc_gf180mcu_native_deck import _stub_family_install
from test_drc_klayout_engine import (
    _CLEAN_WITH_CATEGORIES_RDB,
    _EMPTY_RDB,
    _TWO_VIOLATIONS_SAME_RULE_RDB,
    _stub_klayout_drc_subprocess,
    _write_deck_file,
    _write_gds,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_MAX_LINES = engine_module._KLAYOUT_DECK_ERROR_DETAIL_MAX_LINES
_PLACEHOLDER = engine_module._DECK_OUTPUT_WORKDIR_PLACEHOLDER

_RESULT_LOG = (
    "Executing deck mslot1 from /pdk/rule_decks/mslot.rb\n"
    "DRC RESULT: SUCCESS (0 violations)\n"
)


def _setup(tmp_path):
    """gds+deck pair with a `.git` marker (repo-scoped `file` envelope, the
    position `--check`/`--rerun` tests need)."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    return (
        _write_gds(tmp_path / "test.gds"),
        _write_deck_file(tmp_path / "deck.lydrc"),
    )


def _stub_echoing_stdout(monkeypatch, stdout_factory, captured=None):
    """A `subprocess.run` stub whose stdout comes from the invocation itself
    (`stdout_factory(report_path)`), so a test can echo the per-run report
    path or a per-run token into the captured deck log. `captured`, when
    given, collects each run's real report path."""
    real_run = subprocess.run

    def fake_run(cmd, *args, **kw):
        report_args = [a for a in cmd if isinstance(a, str) and a.startswith("report=")]
        if not report_args:
            return real_run(cmd, *args, **kw)
        report_path = report_args[0].split("=", 1)[1]
        Path(report_path).write_text(_EMPTY_RDB, encoding="utf-8")
        if captured is not None:
            captured.append(report_path)
        return fake_completed(stdout=stdout_factory(report_path))

    monkeypatch.setattr(engine_module.subprocess, "run", fake_run)


def test_deck_output_present_on_success(tmp_path, monkeypatch):
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EMPTY_RDB, stdout=_RESULT_LOG)
    gds, deck = _setup(tmp_path)

    report = run_drc_klayout_engine(gds, deck)

    assert report["deck_output"] == {
        "stdout": _RESULT_LOG,
        "truncated": False,
        "line_count": 2,
    }
    # Evidence, never a verdict change: zero findings, zero categories.
    assert report["status"] == "coverage_unknown"


def test_deck_output_empty_stdout_is_present_not_omitted(tmp_path, monkeypatch):
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EMPTY_RDB)
    gds, deck = _setup(tmp_path)

    report = run_drc_klayout_engine(gds, deck)

    assert report["deck_output"] == {"stdout": "", "truncated": False, "line_count": 0}


def test_deck_output_keeps_tail_past_cap(tmp_path, monkeypatch):
    head = "".join(f"rule {i}\n" for i in range(_MAX_LINES + 120))
    log = head + "DRC RESULT: SUCCESS (0 violations)\n"
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EMPTY_RDB, stdout=log)
    gds, deck = _setup(tmp_path)

    out = run_drc_klayout_engine(gds, deck)["deck_output"]

    assert out["truncated"] is True
    # `line_count` counts the WHOLE captured stdout, not the stored tail.
    assert out["line_count"] == _MAX_LINES + 121
    expected = "\n".join(log.splitlines()[-_MAX_LINES:])
    assert out["stdout"] == expected
    assert out["stdout"].startswith("rule 121\n")
    assert out["stdout"].endswith("DRC RESULT: SUCCESS (0 violations)")


def test_deck_output_scrubs_work_dir(tmp_path, monkeypatch):
    paths: list[str] = []
    _stub_echoing_stdout(
        monkeypatch, lambda report_path: f"writing report to {report_path}\n", paths
    )
    gds, deck = _setup(tmp_path)

    report = run_drc_klayout_engine(gds, deck)

    stored = report["deck_output"]["stdout"]
    assert stored == f"writing report to {_PLACEHOLDER}/report.lyrdb\n"
    assert paths and paths[0] not in stored
    assert report["deck_output"]["line_count"] == 1


def test_deck_output_on_allow_deck_errors_run(tmp_path, monkeypatch):
    _stub_klayout_drc_subprocess(
        monkeypatch,
        rdb_xml=_EMPTY_RDB,
        returncode=1,
        stdout="partial progress\n",
        stderr="ERROR: In deck: boom\n",
    )
    gds, deck = _setup(tmp_path)

    report = run_drc_klayout_engine(gds, deck, allow_deck_errors=True)

    assert report["engine_deck_errors"]["exit_status"] == 1
    assert report["deck_output"] == {
        "stdout": "partial progress\n",
        "truncated": False,
        "line_count": 1,
    }


def test_aborted_run_without_report_is_unchanged(tmp_path, monkeypatch):
    _stub_klayout_drc_subprocess(
        monkeypatch, write_report=False, returncode=1, stderr="ERROR: boom\n"
    )
    gds, deck = _setup(tmp_path)

    with pytest.raises(DrcError):
        run_drc_klayout_engine(gds, deck)


def test_zero_category_clean_run_still_coverage_unknown_exit_4(
    tmp_path, monkeypatch, capsys
):
    _stub_klayout_drc_subprocess(
        monkeypatch, rdb_xml=_EMPTY_RDB, stdout="DRC RESULT: SUCCESS (0 violations)\n"
    )
    gds, deck = _setup(tmp_path)

    code = main(
        ["drc", gds, "--engine", "klayout", "--deck-file", deck, "--format", "json"]
    )

    assert code == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "coverage_unknown"
    assert report["deck_output"]["stdout"] == "DRC RESULT: SUCCESS (0 violations)\n"


def test_expect_rule_categories_zero_still_rejected(tmp_path, monkeypatch, capsys):
    captured: list = []
    _stub_klayout_drc_subprocess(
        monkeypatch, rdb_xml=_EMPTY_RDB, captured_cmds=captured
    )
    gds, deck = _setup(tmp_path)

    code = main(
        [
            "drc",
            gds,
            "--engine",
            "klayout",
            "--deck-file",
            deck,
            "--expect-rule-categories",
            "0",
            "--format",
            "json",
        ]
    )

    assert code == 1
    assert captured == []
    assert "positive" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_rerun_matches_when_deck_output_varies(tmp_path, monkeypatch, capsys):
    """The exclusion's whole job: committed and fresh `deck_output` differ
    (a per-run token in the deck's own log), yet the faithful rerun --
    same file, same deck, same verdict -- reports `match`."""
    calls: list[str] = []
    _stub_echoing_stdout(
        monkeypatch, lambda _: f"finished after 1.{len(calls) + 1}s\n", calls
    )
    gds, deck = _setup(tmp_path)

    assert (
        main(
            ["drc", gds, "--engine", "klayout", "--deck-file", deck, "--format", "json"]
        )
        == 4
    )
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")
    committed_log = json.loads(report_path.read_text(encoding="utf-8"))["deck_output"][
        "stdout"
    ]

    code = main(["drc", "--check", str(report_path), "--rerun", "--format", "json"])

    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"
    assert result["drift"] == []
    # The two runs really did log different text: only the exclusion kept
    # this a match.
    assert result["fresh"]["deck_output"]["stdout"] != committed_log


def test_rerun_of_pre_change_report_without_deck_output_matches(
    tmp_path, monkeypatch, capsys
):
    """Schema evolution: a committed report predating issue #6613 has no
    `deck_output`; the fresh rerun growing the key is not drift."""
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EMPTY_RDB)
    gds, deck = _setup(tmp_path)
    report = run_drc_klayout_engine(gds, deck)
    del report["deck_output"]
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")

    code = main(["drc", "--check", str(report_path), "--rerun", "--format", "json"])

    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"
    assert "deck_output" in result["fresh"]


# --------------------------------------------------------------------------- #
# `--omit-deck-output` (issue #11117)
# --------------------------------------------------------------------------- #


def _timed_logs(monkeypatch):
    """A deck whose log differs between runs only in timing and memory
    values, as KLayout's own `verbose(true)` output does."""
    runs: list[str] = []
    _stub_echoing_stdout(
        monkeypatch,
        lambda _: (
            f"Elapsed: 0.0{len(runs)}0s  Memory: {413 + len(runs)}.00M\n"
            "DRC RESULT: SUCCESS (0 violations)\n"
        ),
        runs,
    )


def _cli(capsys, *argv) -> tuple[int, dict]:
    code = main(["drc", *argv, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.err if code == 1 else captured.out)


def _native_argv(gds, deck) -> list[str]:
    return [gds, "--engine", "klayout", "--deck-file", deck]


def test_omit_deck_output_makes_runs_byte_identical(tmp_path, monkeypatch, capsys):
    _timed_logs(monkeypatch)
    gds, deck = _setup(tmp_path)

    written = {}
    for name, extra in (
        ("default-1", []),
        ("default-2", []),
        ("omitted-1", ["--omit-deck-output"]),
        ("omitted-2", ["--omit-deck-output"]),
    ):
        path = tmp_path / f"{name}.json"
        code, report = _cli(capsys, *_native_argv(gds, deck), "-o", str(path), *extra)
        assert code == 4
        assert ("deck_output" in report) is (extra == [])
        written[name] = path.read_bytes()

    # The control: without the flag the two runs really do differ.
    assert written["default-1"] != written["default-2"]
    assert written["omitted-1"] == written["omitted-2"]


@pytest.mark.parametrize(
    ("stub", "extra", "expected_code"),
    [
        ({"rdb_xml": _TWO_VIOLATIONS_SAME_RULE_RDB}, [], 3),
        ({"rdb_xml": _EMPTY_RDB}, [], 4),
        (
            {"rdb_xml": _EMPTY_RDB, "returncode": 1, "stderr": "ERROR: boom\n"},
            ["--allow-deck-errors"],
            4,
        ),
    ],
)
def test_omit_deck_output_changes_nothing_else(
    tmp_path, monkeypatch, capsys, stub, extra, expected_code
):
    _stub_klayout_drc_subprocess(monkeypatch, stdout=_RESULT_LOG, **stub)
    gds, deck = _setup(tmp_path)
    argv = [*_native_argv(gds, deck), *extra]

    code, default = _cli(capsys, *argv)
    omitted_code, omitted = _cli(capsys, *argv, "--omit-deck-output")

    assert code == omitted_code == expected_code
    assert default.pop("deck_output")["stdout"] == _RESULT_LOG
    assert omitted == default
    if "--allow-deck-errors" in extra:
        assert omitted["engine_deck_errors"]["error_lines"] == ["ERROR: boom"]


def test_omit_deck_output_keeps_a_clean_verdict(tmp_path, monkeypatch, capsys):
    _stub_klayout_drc_subprocess(
        monkeypatch, rdb_xml=_CLEAN_WITH_CATEGORIES_RDB, stdout=_RESULT_LOG
    )
    gds, deck = _setup(tmp_path)
    listed = _cli(capsys, *_native_argv(gds, deck))[1]["coverage"]["rule_categories"]
    argv = [*_native_argv(gds, deck), "--expect-rule-categories", str(len(listed))]

    code, report = _cli(capsys, *argv, "--omit-deck-output")

    assert (code, report["status"]) == (0, "clean")
    assert "deck_output" not in report


@pytest.mark.parametrize("engine", ["klayout", "both"])
def test_omit_deck_output_keeps_options_read_from_the_log(
    tmp_path, monkeypatch, capsys, engine
):
    root = _stub_family_install(tmp_path, monkeypatch, "gf180mcuD")
    _stub_klayout_drc_subprocess(
        monkeypatch, stdout="Number of parallel workers: 4\nRun mode: deep\n"
    )
    gds, _ = _setup(tmp_path)
    argv = [gds, "--engine", engine, "--deck", "gf180mcu"]
    argv += ["--pdk", "gf180mcuD", "--pdk-root", root]

    code, default = _cli(capsys, *argv)
    omitted_code, omitted = _cli(capsys, *argv, "--omit-deck-output")

    assert code == omitted_code
    native = default["reports"]["native"] if engine == "both" else default
    assert native.pop("deck_output")["line_count"] == 2
    assert native["provenance"]["deck"]["options_effective"] == {
        "workers": 4,
        "run_mode": "deep",
    }
    # Only `deck_output` went: under `both` that is `reports.native`'s.
    assert omitted == default


def test_omit_deck_output_on_crosscheck_without_a_native_report(
    tmp_path, monkeypatch, capsys
):
    _stub_klayout_drc_subprocess(monkeypatch, write_report=False, returncode=1)
    gds, deck = _setup(tmp_path)

    _, report = _cli(
        capsys,
        gds,
        "--engine",
        "both",
        "--deck",
        "sky130",
        "--deck-file",
        deck,
        "--omit-deck-output",
    )

    assert report["reports"]["native"] is None
    assert report["comparison"]["state"] == "engine_failed"


def test_omit_deck_output_from_request_document(tmp_path, monkeypatch, capsys):
    _stub_klayout_drc_subprocess(monkeypatch, rdb_xml=_EMPTY_RDB, stdout=_RESULT_LOG)
    gds, deck = _setup(tmp_path)
    request = {"file": gds, "engine": "klayout", "deck_file": deck}

    code, report = _cli(capsys, json.dumps({**request, "omit_deck_output": True}))
    assert code == 4
    assert "deck_output" not in report

    code, report = _cli(capsys, json.dumps({**request, "omit_deck_output": False}))
    assert report["deck_output"]["stdout"] == _RESULT_LOG

    code, error = _cli(capsys, json.dumps({**request, "omit_deck_output": "yes"}))
    assert code == 1
    assert "omit_deck_output" in error["error"]["message"]


@pytest.mark.parametrize("form", ["flag", "request", "batch"])
def test_omit_deck_output_refused_for_the_curated_engine(
    tmp_path, monkeypatch, capsys, form
):
    def _never(*args, **kwargs):
        raise AssertionError("refused before anything runs")

    monkeypatch.setattr(drc_batch, "run_drc_batch", _never)
    monkeypatch.setattr("klayout_tools.cli.drc_cmd.run_drc", _never)
    gds, _ = _setup(tmp_path)
    if form == "request":
        argv = [json.dumps({"file": gds, "deck": "sky130", "omit_deck_output": True})]
    else:
        argv = [gds, "--deck", "sky130", "--omit-deck-output"]
    if form == "batch":
        argv += ["--backend", "batch"]

    code, error = _cli(capsys, *argv)

    assert code == 1
    assert "--engine klayout or both" in error["error"]["message"]


def test_omit_deck_output_is_applied_on_the_batch_caller(tmp_path, monkeypatch, capsys):
    """The field is caller-side: the collected report is stripped here, and
    the runner (whose klt may predate the field) is never sent it."""
    sent: list[dict] = []

    def fake_batch(request, base_dir, **kwargs):
        sent.append(request)
        return {"status": "clean", "deck_output": {"stdout": "Memory: 1M\n"}}

    monkeypatch.setattr(drc_batch, "run_drc_batch", fake_batch)
    gds, deck = _setup(tmp_path)

    code, report = _cli(
        capsys, *_native_argv(gds, deck), "--backend", "batch", "--omit-deck-output"
    )

    assert code == 0
    assert report == {"status": "clean"}
    assert sent[0]["omit_deck_output"] is True
    assert "omit_deck_output" in drc_batch.CALLER_SIDE_FIELDS


def test_rerun_of_report_written_with_omit_deck_output_matches(
    tmp_path, monkeypatch, capsys
):
    _timed_logs(monkeypatch)
    gds, deck = _setup(tmp_path)
    report_path = tmp_path / "report.json"
    _cli(
        capsys,
        *_native_argv(gds, deck),
        "--omit-deck-output",
        "-o",
        str(report_path),
    )

    code, result = _cli(capsys, "--check", str(report_path), "--rerun")

    assert code == 0
    assert result["status"] == "match"
    assert result["drift"] == []


def test_omit_deck_output_refused_with_check(tmp_path, capsys):
    code, error = _cli(
        capsys, "--check", str(tmp_path / "report.json"), "--omit-deck-output"
    )

    assert code == 1
    assert "--check" in error["error"]["message"]
