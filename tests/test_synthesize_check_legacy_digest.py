"""`klt synthesize --check` accepting the pre-#9036 multi-source
`provenance.input.content_hash` (issue #9738).

Releases through 0.10.0 recorded the digest of a request with several sources
by sorting the *paths*; #9036 changed that to sorting the per-file digests, so
an unchanged committed report read `drifted` under a development build. Cheap
mode now also accepts the older digest. Split out of `tests/test_synthesize.py`
to respect the per-file size ratchet.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools._provenance import combined_content_hash
from klayout_tools.cli import main
from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _GCD_RTL,
    _base_request,
    _setup_success_env,
    _stub_yosys_success,
    _write,
    _write_report,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The two sources of the request every test here checks, in path order.
_SOURCES = ("gcd.v", "zzz_pad.v")
_DOCTORED = "sha256:" + "0" * 64


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    """`tests/test_synthesize.py`'s own `tmp_path` override (which seeds a
    `.git` marker, issue #1844) is module-local; this reproduces it so
    `netlist_path` reports `scope: "repo"` and `--check` can re-hash it."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _legacy_input_digest(root: Path) -> str:
    """The digest a release through 0.10.0 recorded for this request's
    sources: per-file digests concatenated in sorted-*path* order (the
    algorithm #9036 replaced), spelled out independently of the code under
    test."""
    per_file = [_sha256((root / name).read_bytes()) for name in sorted(_SOURCES)]
    return "sha256:" + _sha256("".join(per_file).encode("utf-8"))


def _two_source_env(tmp_path, monkeypatch) -> str:
    """`_setup_success_env` plus a second RTL file that hashes *below*
    `gcd.v` although its path sorts after it -- the half of two-file sets
    whose digest #9036 changed. The request lists it first, so nothing can
    pass by hashing the list in request order."""
    _setup_success_env(tmp_path, monkeypatch)
    for salt in range(10_000):
        text = f"module pad_{salt}; endmodule\n"
        if _sha256(text.encode()) < _sha256(_GCD_RTL.encode()):
            break
    else:
        pytest.fail("no salt put zzz_pad.v's digest below gcd.v's")
    _write(tmp_path / "zzz_pad.v", text)
    return _write_request(
        tmp_path / "request.json", _base_request(sources=[_SOURCES[1], _SOURCES[0]])
    )


def _two_source_report(tmp_path, monkeypatch):
    """Synthesize that request against the stubbed Yosys and commit its
    report. Returns ``(request_path, report, report_path, legacy, current)``
    where ``legacy`` is what 0.10.0 would have recorded and ``current`` is
    what the report does record."""
    request_path = _two_source_env(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch)
    report = run_synthesize(request_path)
    report_path = _write_report(tmp_path / "gcd.synth.json", report)
    legacy = _legacy_input_digest(tmp_path)
    current = report["provenance"]["input"]["content_hash"]
    assert current == combined_content_hash([str(tmp_path / s) for s in _SOURCES])
    assert legacy != current
    return request_path, report, report_path, legacy, current


def _legacy_committed(tmp_path, monkeypatch):
    """… with the report's input digest replaced by the legacy one, as a
    report recorded by a release through 0.10.0 carries it -- and so without
    the request-order pin, which no release before issue #10945 recorded."""
    request_path, report, _path, legacy, current = _two_source_report(
        tmp_path, monkeypatch
    )
    report["provenance"]["input"]["content_hash"] = legacy
    del report["provenance"]["input"]["ordered_content_hash"]
    report_path = _write_report(tmp_path / "legacy.synth.json", report)
    return request_path, report_path, legacy, current


def _by_field(result: dict) -> dict:
    return {check["field"]: check for check in result["checks"]}


@pytest.mark.parametrize("use_legacy", [False, True], ids=["current", "legacy"])
def test_rerun_two_source_digest_and_verdict_drift(repo_path, monkeypatch, use_legacy):
    request, report, path, legacy, current = _two_source_report(repo_path, monkeypatch)
    if use_legacy:
        report["provenance"]["input"]["content_hash"] = legacy
        _write_report(Path(path), report)
    result = synthesize.rerun_synthesize_report(path, request)
    assert (result["status"], result["drift"]) == ("match", [])
    assert result["fresh"]["provenance"]["input"]["content_hash"] == current

    report["area_um2"] += 1
    _write_report(Path(path), report)
    result = synthesize.rerun_synthesize_report(path, request)
    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["area_um2"]


def test_rerun_legacy_digest_detects_edited_source(repo_path, monkeypatch):
    request, path, legacy, _ = _legacy_committed(repo_path, monkeypatch)
    (repo_path / "zzz_pad.v").write_text("module edited; endmodule\n")
    result = synthesize.rerun_synthesize_report(path, request)
    assert result["status"] == "drifted"
    assert any(
        entry["field"] == "provenance.input.content_hash"
        and entry["committed"] == legacy
        for entry in result["drift"]
    )


def test_check_accepts_the_digest_a_pre_9036_release_recorded(repo_path, monkeypatch):
    """The issue's case: request, report, sources and netlist all unchanged,
    the report carrying the digest 0.10.0 recorded. Cheap mode says `match`
    without invoking Yosys, and reports today's digest as `actual`."""
    request_path, report_path, legacy, current = _legacy_committed(
        repo_path, monkeypatch
    )
    monkeypatch.setattr(
        synthesize,
        "run_in_group",
        lambda *a, **k: pytest.fail("--check must not invoke Yosys"),
    )

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "match"
    assert all(check["match"] for check in result["checks"])
    assert _by_field(result)["provenance.input.content_hash"] == {
        "field": "provenance.input.content_hash",
        "expected": legacy,
        "actual": current,
        "match": True,
    }


def test_check_still_accepts_the_digest_recorded_today(repo_path, monkeypatch):
    """A multi-source report recorded under the current algorithm is
    unchanged by the tolerance."""
    request_path, _report, report_path, _legacy, current = _two_source_report(
        repo_path, monkeypatch
    )

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "match"
    entry = _by_field(result)["provenance.input.content_hash"]
    assert (entry["expected"], entry["actual"], entry["match"]) == (
        current,
        current,
        True,
    )


def test_legacy_record_drifts_when_a_source_really_changed(repo_path, monkeypatch):
    """The tolerance is for the algorithm change, not for drift: one edited
    source under a legacy-recorded report is `drifted` on
    `provenance.input.content_hash`, and on nothing else."""
    request_path, report_path, legacy, _current = _legacy_committed(
        repo_path, monkeypatch
    )
    _write(repo_path / "gcd.v", _GCD_RTL + "\n// an edit after the fact\n")

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "drifted"
    assert {c["field"] for c in result["checks"] if not c["match"]} == {
        "provenance.input.content_hash"
    }
    assert _by_field(result)["provenance.input.content_hash"]["expected"] == legacy


def test_legacy_record_drifts_when_the_source_set_grew(repo_path, monkeypatch):
    """A request that gained a source is drift too, though every file the
    legacy digest covered is untouched."""
    request_path, report_path, _legacy, _current = _legacy_committed(
        repo_path, monkeypatch
    )
    _write(repo_path / "extra.v", "module extra; endmodule\n")
    request_path = _write_request(
        repo_path / "request.json",
        _base_request(sources=[*_SOURCES[1:], *_SOURCES[:1], "extra.v"]),
    )

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "drifted"
    assert {c["field"] for c in result["checks"] if not c["match"]} == {
        "provenance.input.content_hash"
    }


def test_doctored_multi_source_record_still_drifts(repo_path, monkeypatch):
    """Only the two digests of these very bytes are accepted: a hand-edited
    value matching neither is a failure to verify, never a false pass."""
    request_path, report, _path, _legacy, current = _two_source_report(
        repo_path, monkeypatch
    )
    report["provenance"]["input"]["content_hash"] = _DOCTORED
    report_path = _write_report(repo_path / "doctored.synth.json", report)

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "drifted"
    entry = _by_field(result)["provenance.input.content_hash"]
    assert (entry["expected"], entry["actual"], entry["match"]) == (
        _DOCTORED,
        current,
        False,
    )


def test_missing_recorded_input_hash_is_never_a_match_for_several_sources(
    repo_path, monkeypatch
):
    """The legacy candidate never rescues a report that recorded no hash."""
    request_path, report, _path, _legacy, current = _two_source_report(
        repo_path, monkeypatch
    )
    report["provenance"]["input"] = None
    report_path = _write_report(repo_path / "old.synth.json", report)

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "drifted"
    entry = _by_field(result)["provenance.input.content_hash"]
    assert (entry["expected"], entry["actual"], entry["match"]) == (
        None,
        current,
        False,
    )


def test_legacy_digest_is_accepted_by_the_full_cheap_check_too(repo_path, monkeypatch):
    """Not a `--skip-deck` special case: with the liberty resolved the
    legacy-recorded report is `match`, the deck is compared, and the only
    row not compared is the order pin a report that old never recorded."""
    request_path, report_path, _legacy, _current = _legacy_committed(
        repo_path, monkeypatch
    )

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "match"
    assert all(check["match"] for check in result["checks"])
    assert [row["field"] for row in result["skipped"]] == [
        "provenance.input.ordered_content_hash"
    ]


def test_check_payload_shape_is_unchanged_by_a_legacy_match(repo_path, monkeypatch):
    """No new field announces the tolerance: same envelope plus the additive
    `skipped` list, same `{field, expected, actual, match}` entries."""
    request_path, report_path, _legacy, _current = _legacy_committed(
        repo_path, monkeypatch
    )

    full = synthesize.check_synthesize_report(report_path, request_path)
    cheap = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert set(full) == {
        "schema_version",
        "mode",
        "report",
        "status",
        "checks",
        "skipped",
    }
    assert set(cheap) == set(full)
    assert (full["schema_version"], full["mode"]) == (1, "check")
    assert [check["field"] for check in full["checks"]] == [
        "provenance.input.content_hash",
        "provenance.deck.content_hash",
        "parameters",
        "defines",
        "synthesis",
        "netlist_sha256",
    ]
    assert cheap["checks"] == full["checks"][0:1] + full["checks"][2:]
    assert cheap["skipped"] == [
        *full["skipped"],
        {
            "field": "provenance.deck.content_hash",
            "reason": "--skip-deck: liberty not resolved",
        },
    ]
    for check in full["checks"]:
        assert set(check) == {"field", "expected", "actual", "match"}
    for row in full["skipped"]:
        assert set(row) == {"field", "reason"}


def test_single_source_request_checks_exactly_as_before(repo_path, monkeypatch):
    """One source has no legacy digest: the recorded hash is compared with
    today's alone, and a doctored record still drifts."""
    request_path = _setup_success_env(repo_path, monkeypatch)
    _stub_yosys_success(monkeypatch)
    report = run_synthesize(request_path)
    report_path = _write_report(repo_path / "gcd.synth.json", report)
    recorded = report["provenance"]["input"]["content_hash"]

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "match"
    assert _by_field(result)["provenance.input.content_hash"] == {
        "field": "provenance.input.content_hash",
        "expected": recorded,
        "actual": recorded,
        "match": True,
    }

    report["provenance"]["input"]["content_hash"] = _DOCTORED
    doctored = _write_report(repo_path / "doctored.synth.json", report)
    drifted = synthesize.check_synthesize_report(doctored, request_path, skip_deck=True)
    assert drifted["status"] == "drifted"
    assert {c["field"] for c in drifted["checks"] if not c["match"]} == {
        "provenance.input.content_hash"
    }


def test_cli_legacy_record_exits_zero_and_a_real_edit_exits_three(
    repo_path, monkeypatch, capsys
):
    request_path, report_path, _legacy, _current = _legacy_committed(
        repo_path, monkeypatch
    )
    argv = ["synthesize", request_path, "--check", report_path, "--skip-deck"]

    assert main([*argv, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    assert main([*argv, "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "status: match" in out
    assert "[OK] provenance.input.content_hash" in out

    _write(repo_path / "gcd.v", _GCD_RTL + "\n// an edit after the fact\n")
    assert main([*argv, "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "drifted"
