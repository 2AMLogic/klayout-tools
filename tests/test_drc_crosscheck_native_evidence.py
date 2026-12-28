"""Cross-check stability and retained files belong to the same native run."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

import klayout_tools.drc_crosscheck as cc
from klayout_tools.drc_klayout_repeat import marker_set_digest
from test_drc import _drc_response_validator
from test_drc_klayout_engine import _EDGE_PAIR_RDB, _EMPTY_RDB
from test_drc_klayout_repeat import _drc, _fake_klayout, _inputs, _launches


def _argv(tmp_path, exe, *extra):
    gds, deck = _inputs(tmp_path)
    return [
        "drc",
        gds,
        "--engine",
        "both",
        "--deck",
        "sky130",
        "--deck-file",
        deck,
        "--klayout-binary",
        exe,
        *extra,
    ]


@pytest.mark.parametrize("request_document", [False, True], ids=["flags", "request"])
def test_crosscheck_keeps_run_one_and_reports_instability(
    tmp_path, capsys, monkeypatch, request_document
):
    exe = _fake_klayout(tmp_path, odd=_EMPTY_RDB, even=_EDGE_PAIR_RDB)
    dest = tmp_path / "evidence"
    argv = _argv(tmp_path, exe, "--repeat", "2", "--keep-deck-artifacts", str(dest))
    if request_document:
        request = tmp_path / "run.json"
        request.write_text(
            json.dumps(
                {
                    "schema": "klt.drc.request/1",
                    "engine": "both",
                    "deck": "sky130",
                    "file": "test.gds",
                    "deck_file": "deck.lydrc",
                    "klayout_binary": Path(exe).name,
                    "repeat": 2,
                    "keep_deck_artifacts": dest.name,
                    "portable_paths": True,
                }
            )
        )
        argv = ["drc", str(request)]

    curated = Mock(wraps=cc.run_drc)
    monkeypatch.setattr(cc, "run_drc", curated)
    code, report, stderr = _drc(capsys, argv)

    assert code == 4, stderr
    curated.assert_called_once()
    assert _launches(tmp_path) == 2
    _drc_response_validator().validate(report)
    assert "repeat" not in report and "deck_artifacts" not in report
    assert "repeat" not in report["reports"]["curated"]
    assert report["comparison"]["state"] == "not_comparable"
    assert report["comparison"]["unmapped"]["native"] == []  # Run 2 declared W.1.
    native = report["reports"]["native"]
    assert report["status"] != "violations"
    assert native["status"] == "coverage_unknown"
    assert native["violations"] == [] and native["violation_count"] == 0
    repeat = native["repeat"]
    assert repeat["requested"] == repeat["distinct_marker_sets"] == 2
    assert repeat["stable"] is False
    first, second = repeat["runs"]
    assert first == {
        "violation_count": 0,
        "marker_set_sha256": marker_set_digest(native),
    }
    assert second["violation_count"] == 1
    assert second["marker_set_sha256"] != first["marker_set_sha256"]
    assert stderr.count("klt: warning: --repeat") == 1
    assert "reports.native.repeat.runs" in stderr

    artifacts = native["deck_artifacts"]
    assert artifacts["dir"] == (dest.name if request_document else str(dest))
    expected = {
        "report.lyrdb": _EMPTY_RDB.encode(),
        "deck-stdout.log": b"stdout from run 1\n",
        "deck-stderr.log": b"stderr from run 1\n",
    }
    assert set(artifacts["files"]) == set(expected)
    for name, raw in expected.items():
        assert (dest / name).read_bytes() == raw
        assert artifacts["files"][name] == {
            "bytes": len(raw),
            "sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        }


def test_crosscheck_retains_artifacts_without_repeat(tmp_path, capsys):
    exe = _fake_klayout(tmp_path, odd=_EDGE_PAIR_RDB, even=_EMPTY_RDB)
    argv = _argv(tmp_path, exe, "--keep-deck-artifacts", str(tmp_path / "out"))
    code, report, stderr = _drc(capsys, argv)
    assert code == 3, stderr
    native = report["reports"]["native"]
    assert "repeat" not in native
    assert (
        Path(native["deck_artifacts"]["dir"]) / "report.lyrdb"
    ).read_text() == _EDGE_PAIR_RDB
    assert _launches(tmp_path) == 1


def test_later_native_failure_preserves_the_curated_report(tmp_path, capsys):
    exe = _fake_klayout(tmp_path, odd=_EDGE_PAIR_RDB, even=_EMPTY_RDB, fail_on=2)
    code, report, stderr = _drc(capsys, _argv(tmp_path, exe, "--repeat", "3"))
    assert code == 4, stderr
    assert report["reports"]["curated"]["violation_count"] == 0
    assert report["reports"]["native"] is None
    assert report["comparison"]["state"] == "engine_failed"
    assert "simulated deck abort" in report["comparison"]["error"]["message"]
    assert _launches(tmp_path) == 2


@pytest.mark.parametrize("count", ["0", "-1", "51", "abc"])
def test_invalid_repeat_fails_before_either_engine(
    tmp_path, capsys, monkeypatch, count
):
    exe = _fake_klayout(tmp_path, odd=_EMPTY_RDB, even=_EMPTY_RDB)
    monkeypatch.setattr(cc, "run_drc", Mock(side_effect=AssertionError("curated ran")))
    code, report, stderr = _drc(capsys, _argv(tmp_path, exe, "--repeat", count))
    assert code == 1 and report is None
    assert (
        "--repeat must be an integer from 1 to 50"
        in json.loads(stderr)["error"]["message"]
    )
    assert _launches(tmp_path) == 0


def test_output_cannot_overwrite_crosscheck_artifacts(tmp_path, capsys):
    exe = _fake_klayout(tmp_path, odd=_EMPTY_RDB, even=_EMPTY_RDB)
    dest = tmp_path / "evidence"
    argv = _argv(
        tmp_path,
        exe,
        "--keep-deck-artifacts",
        str(dest),
        "-o",
        str(dest / "report.lyrdb"),
    )
    code, report, stderr = _drc(capsys, argv)
    assert code == 1 and report is None
    assert (
        "conflicts with a retained deck artifact"
        in json.loads(stderr)["error"]["message"]
    )
    assert _launches(tmp_path) == 0 and not dest.exists()
