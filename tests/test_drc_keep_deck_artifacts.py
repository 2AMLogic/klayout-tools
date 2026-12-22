"""Retained native DRC evidence through the command, request and rerun paths."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

import pytest

from klayout_tools.cli import drc_cmd, main
from klayout_tools.output_lock import hold_output_dir
from test_drc import _drc_response_validator
from test_drc_klayout_engine import _EMPTY_RDB, _write_deck_file, _write_gds

RAW_LINE = b"rule completed\r\n"
RAW_STDOUT = RAW_LINE * 501
RAW_STDERR = b"diagnostic\r\n"


@pytest.fixture
def run_deck(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    _write_gds(tmp_path / "test.gds")
    _write_deck_file(tmp_path / "deck.lydrc")
    binary = tmp_path / "test-klayout"
    binary.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\nfrom pathlib import Path\n"
        "if sys.argv[1:] == ['-v']:\n    print('KLayout 0.30.12'); sys.exit(0)\n"
        "mode = os.environ.get('TEST_DECK_MODE', '')\n"
        "tag = os.environ.get('TEST_DECK_TAG', '').encode()\n"
        "path = Path(next(arg[7:] for arg in sys.argv if arg.startswith('report=')))\n"
        "if mode != 'missing':\n"
        f"    rdb = {_EMPTY_RDB.encode()!r}\n"
        "    path.write_bytes(rdb + (b'<!--' + tag + b'-->' if tag else b''))\n"
        "if mode == 'timeout':\n"
        "    sys.stdout.buffer.write(bytes([255, 13, 10])); sys.stdout.flush()\n"
        "    import time; time.sleep(30)\n"
        f"sys.stdout.buffer.write(tag + {RAW_LINE!r} * 501)\n"
        f"sys.stderr.buffer.write(tag + {RAW_STDERR!r})\n"
        "sys.exit(5 if mode else 0)\n"
    )
    binary.chmod(0o755)
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", str(binary))

    def invoke(*extra):
        return main(
            [
                "drc",
                "test.gds",
                "--engine",
                "klayout",
                "--deck-file",
                "deck.lydrc",
                "--format",
                "json",
                *extra,
            ]
        )

    return invoke


def test_retains_raw_bytes_and_matches_default_verdict(run_deck, capsys):
    assert run_deck() == 4
    default = json.loads(capsys.readouterr().out)
    assert "deck_artifacts" not in default and not Path("kept").exists()
    assert run_deck("--keep-deck-artifacts", "kept") == 4
    report = json.loads(capsys.readouterr().out)
    _drc_response_validator().validate(report)
    artifacts = report.pop("deck_artifacts")
    assert report == default and report["deck_output"]["truncated"]
    expected = {
        "deck-stdout.log": RAW_STDOUT,
        "deck-stderr.log": RAW_STDERR,
        "report.lyrdb": _EMPTY_RDB.encode(),
    }
    assert artifacts["dir"] == "kept"
    assert set(artifacts["files"]) == set(expected)
    for name, raw in expected.items():
        assert (Path("kept") / name).read_bytes() == raw
        assert artifacts["files"][name] == {
            "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        }


def test_failed_rerun_replaces_prior_artifacts(run_deck, monkeypatch, capsys):
    args = ("--keep-deck-artifacts", "kept")
    assert run_deck(*args) == 4
    capsys.readouterr()
    monkeypatch.setenv("TEST_DECK_MODE", "missing")
    assert run_deck(*args) == 1
    assert (
        "did not produce a report"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert not Path("kept/report.lyrdb").exists()
    assert Path("kept/deck-stderr.log").read_bytes() == RAW_STDERR
    monkeypatch.setenv("TEST_DECK_MODE", "partial")
    assert run_deck(*args) == 1
    capsys.readouterr()
    assert Path("kept/report.lyrdb").read_bytes() == _EMPTY_RDB.encode()
    assert run_deck(*args, "--allow-deck-errors") != 1
    partial = json.loads(capsys.readouterr().out)
    assert partial["engine_deck_errors"]["exit_status"] == 5
    assert "report.lyrdb" in partial["deck_artifacts"]["files"]


def test_request_relative_path_and_rerun_exclusion(run_deck, capsys):
    directory = Path("request")
    directory.mkdir()
    request = {
        "schema": "klt.drc.request/1",
        "file": "../test.gds",
        "engine": "klayout",
        "deck_file": "../deck.lydrc",
        "keep_deck_artifacts": "outputs",
        "output": "committed.json",
    }
    path = directory / "run.json"
    path.write_text(json.dumps(request))
    assert main(["drc", str(path), "--format", "json"]) == 4
    capsys.readouterr()
    saved = directory / "committed.json"
    report = json.loads(saved.read_text())
    assert (
        Path(report["deck_artifacts"]["dir"]).resolve()
        == (directory / "outputs").resolve()
    )
    assert (directory / "outputs/report.lyrdb").is_file()
    report["deck_artifacts"]["dir"] = "another-host"
    saved.write_text(json.dumps(report))
    assert (
        main(["drc", "--check", str(saved), "--rerun", "test.gds", "--format", "json"])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"
    assert not Path("another-host").exists()


def test_rejects_curated_engine(tmp_path, capsys):
    dest = tmp_path / "artifacts"
    assert (
        main(
            [
                "drc",
                "unused.gds",
                "--engine",
                "curated",
                "--keep-deck-artifacts",
                str(dest),
                "--format",
                "json",
            ]
        )
        == 1
    )
    assert (
        "--keep-deck-artifacts requires --engine klayout or both"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert not dest.exists()


def test_check_rejects_artifact_retention(tmp_path, capsys):
    dest = tmp_path / "evidence"
    argv = ["drc", "--check", "saved.json", "--keep-deck-artifacts", str(dest)]
    assert main([*argv, "--format", "json"]) == 1
    assert (
        "--keep-deck-artifacts cannot be combined with --check"
        in capsys.readouterr().err
    )
    assert not dest.exists()


def test_unwritable_destination_reports_drc_error(run_deck, capsys):
    Path("file").touch()
    assert run_deck("--keep-deck-artifacts", "file/child") == 1
    assert (
        "could not retain deck artifacts"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )


def test_json_output_cannot_overwrite_raw_report(run_deck, capsys):
    assert run_deck("--keep-deck-artifacts", "kept", "-o", "kept/report.lyrdb") == 1
    assert (
        "conflicts with a retained deck artifact"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert not Path("kept").exists()


def test_timeout_keeps_partial_report_and_undecodable_bytes(
    run_deck, monkeypatch, capsys
):
    monkeypatch.setenv("TEST_DECK_MODE", "timeout")
    assert run_deck("--timeout-s", "2", "--keep-deck-artifacts", "kept") == 1
    assert (
        "did not complete within"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert Path("kept/deck-stdout.log").read_bytes() == bytes([255, 13, 10])
    assert Path("kept/report.lyrdb").read_bytes() == _EMPTY_RDB.encode()


def test_busy_artifact_directory_preserves_existing_evidence(run_deck, capsys):
    target = Path("kept")
    target.mkdir()
    existing = target / "report.lyrdb"
    existing.write_bytes(b"earlier report")
    with hold_output_dir(target), ThreadPoolExecutor(max_workers=1) as pool:
        assert pool.submit(run_deck, "--keep-deck-artifacts", "kept").result() == 1
    assert json.loads(capsys.readouterr().err)["error"]["code"] == "outdir_locked"
    assert existing.read_bytes() == b"earlier report"


def test_lock_covers_saved_verdict(run_deck, monkeypatch, capsys):
    args = ("--keep-deck-artifacts", "kept", "-o", "kept/verdict.json")
    writing, resume = Event(), Event()
    write = drc_cmd.write_json_file

    def pause_first_write(report, path):
        if not writing.is_set():
            writing.set()
            assert resume.wait(timeout=15)
        write(report, path)

    monkeypatch.setattr(drc_cmd, "write_json_file", pause_first_write)
    monkeypatch.setenv("TEST_DECK_TAG", "first run")
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(run_deck, *args)
        try:
            assert writing.wait(timeout=15)
            monkeypatch.setenv("TEST_DECK_TAG", "competing run")
            assert run_deck(*args) == 1
            assert (
                json.loads(capsys.readouterr().err)["error"]["code"] == "outdir_locked"
            )
        finally:
            resume.set()
        assert first.result(timeout=15) == 4
    report = json.loads(Path("kept/verdict.json").read_bytes())
    assert Path("kept/deck-stdout.log").read_bytes().startswith(b"first run")
    for name, meta in report["deck_artifacts"]["files"].items():
        raw = (Path("kept") / name).read_bytes()
        assert meta == {
            "bytes": len(raw),
            "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        }


def test_rejected_deck_hash_preserves_accepted_bundle(run_deck, monkeypatch, capsys):
    dest = Path("kept")
    args = ("--keep-deck-artifacts", str(dest), "-o", str(dest / "verdict.json"))
    correct = "sha256:" + hashlib.sha256(Path("deck.lydrc").read_bytes()).hexdigest()
    assert run_deck(*args, "--expect-deck-hash", correct) == 4
    capsys.readouterr()
    accepted = {path.name: path.read_bytes() for path in dest.iterdir()}
    assert set(accepted) == {
        "verdict.json",
        "report.lyrdb",
        "deck-stderr.log",
        "deck-stdout.log",
    }

    wrong = ("--expect-deck-hash", "sha256:" + "0" * 64)
    monkeypatch.setenv("TEST_DECK_TAG", "rejected run")
    assert run_deck(*args, *wrong) == 1
    assert (
        "deck-hash assertion failed"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert {path.name: path.read_bytes() for path in dest.iterdir()} == accepted

    monkeypatch.setenv("TEST_DECK_MODE", "missing")
    assert run_deck(*args, *wrong) == 1
    assert (
        "did not produce a report"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert (dest / "deck-stdout.log").read_bytes().startswith(b"rejected run")
    assert not (dest / "report.lyrdb").exists()
