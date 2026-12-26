"""`klt synthesize --check` on a committed report whose netlist is not on disk
(issue #10946).

The gate-level netlist is run output, so a fresh clone that holds the
committed report and its RTL has none. Cheap mode used to hand the missing
file's `actual: null` to the shared result builder like a hash that had
moved: the report read `drifted` (exit 3) with `[DRIFTED] netlist_sha256`,
although every hash that could be checked matched. It now reports
`unverifiable` (exit 4) -- the verdict `klt extract --check` and `klt lvs
--check` give a recorded digest whose file cannot be read -- while drift
elsewhere still wins and a report with no recorded digest still reads
`drifted`. Split out of `tests/test_synthesize.py` to respect the per-file
size ratchet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools._report_verify import build_check_result, hash_check
from klayout_tools.cli import main
from test_synthesize import (
    _GCD_RTL,
    _abs_path,
    _committed_netlist_report,
    _no_pdk,
    _write,
    _write_report,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NETLIST = "netlist_sha256"
_INPUT = "provenance.input.content_hash"
_DECK = "provenance.deck.content_hash"
_EXIT_UNVERIFIABLE = 4
_EXIT_DRIFTED = 3
_EXIT_MATCH = 0
_SKIPPED_DECK = {"field": _DECK, "reason": "--skip-deck: liberty not resolved"}


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    """`tests/test_synthesize.py`'s own `tmp_path` override (which seeds a
    `.git` marker, issue #1844) is module-local; this reproduces it so
    `netlist_path` reports `scope: "repo"` and `--check` can locate it."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _fresh_clone(repo_path: Path, monkeypatch):
    """Commit a stubbed run's report, then delete the netlist it names: a
    fresh clone, which holds the report and the RTL but no run output.
    Returns ``(request_path, report_path, netlist_path, netlist_bytes)``."""
    request_path, report, report_path = _committed_netlist_report(
        repo_path, monkeypatch
    )
    netlist = Path(_abs_path(report["netlist_path"], repo_path))
    data = netlist.read_bytes()
    netlist.unlink()
    return request_path, report_path, report["netlist_path"]["path"], data


def _check(argv: list[str], capsys, fmt: str = "json"):
    capsys.readouterr()
    code = main([*argv, "--format", fmt])
    out = capsys.readouterr().out
    return code, (json.loads(out) if fmt == "json" else out)


def _rows(result: dict) -> dict:
    return {check["field"]: check for check in result["checks"]}


@pytest.mark.parametrize("skip_deck", [False, True], ids=["deck", "skip-deck"])
def test_absent_netlist_is_unverifiable_not_drifted(
    repo_path, monkeypatch, capsys, skip_deck
):
    """The issue's case: every hash that can be checked matches, and the one
    file that cannot be read is named as such -- never read as drift."""
    request_path, report_path, netlist, _ = _fresh_clone(repo_path, monkeypatch)
    if skip_deck:
        _no_pdk(monkeypatch)
    argv = ["synthesize", request_path, "--check", report_path]
    if skip_deck:
        argv.append("--skip-deck")

    code, result = _check(argv, capsys)

    assert (code, result["status"]) == (_EXIT_UNVERIFIABLE, "unverifiable")
    rows = _rows(result)
    assert [_NETLIST] == [field for field, row in rows.items() if not row["match"]]
    assert rows[_NETLIST]["actual"] is None
    assert rows[_NETLIST]["expected"]
    assert rows[_NETLIST]["status"] == "unverifiable"
    assert netlist in rows[_NETLIST]["reason"]
    assert "--netlist FILE" in rows[_NETLIST]["reason"]
    assert "--rerun" not in rows[_NETLIST]["reason"]
    if skip_deck:
        assert _DECK not in rows
        assert result["skipped"] == [_SKIPPED_DECK]
    else:
        assert "skipped" not in result

    code, text = _check(argv, capsys, "text")

    assert code == _EXIT_UNVERIFIABLE
    assert "status: unverifiable" in text
    assert "  [UNVERIFIABLE] netlist_sha256\n" in text
    assert f"      reason:   {rows[_NETLIST]['reason']}\n" in text
    assert "[DRIFTED]" not in text
    assert ("[SKIPPED] provenance.deck.content_hash" in text) is skip_deck


@pytest.mark.parametrize(
    ("netlist_path", "recorded"),
    [
        ({"path": None, "scope": "external"}, "scope: external"),
        ({"path": None, "scope": "absent"}, "scope: absent"),
        (None, "no path recorded"),
    ],
)
def test_unresolvable_netlist_path_is_unverifiable(
    repo_path, monkeypatch, capsys, netlist_path, recorded
):
    """A report whose `netlist_path` names no file leaves nothing to look
    for; the reason says what was recorded instead of inventing a path."""
    request_path, report, _ = _committed_netlist_report(repo_path, monkeypatch)
    report["netlist_path"] = netlist_path
    report_path = _write_report(repo_path / "redacted.synth.json", report)

    code, result = _check(["synthesize", request_path, "--check", report_path], capsys)

    assert (code, result["status"]) == (_EXIT_UNVERIFIABLE, "unverifiable")
    row = _rows(result)[_NETLIST]
    assert row["status"] == "unverifiable"
    assert recorded in row["reason"]
    assert "--netlist FILE" in row["reason"]


def test_missing_netlist_override_is_unverifiable(repo_path, monkeypatch, capsys):
    """`--netlist` always wins over the report's own path, so a `--netlist`
    that names no file is unverifiable even while the recorded netlist sits
    on disk untouched."""
    request_path, _, report_path = _committed_netlist_report(repo_path, monkeypatch)

    code, result = _check(
        [
            "synthesize",
            request_path,
            "--check",
            report_path,
            "--netlist",
            str(repo_path / "nope.v"),
        ],
        capsys,
    )

    assert (code, result["status"]) == (_EXIT_UNVERIFIABLE, "unverifiable")
    row = _rows(result)[_NETLIST]
    assert row["status"] == "unverifiable"
    assert str(repo_path / "nope.v") in row["reason"]


@pytest.mark.parametrize("skip_deck", [False, True], ids=["deck", "skip-deck"])
def test_drift_elsewhere_outranks_an_absent_netlist(
    repo_path, monkeypatch, capsys, skip_deck
):
    """An edited source is known drift: the report is `drifted` (exit 3), not
    softened to `unverifiable`, and both rows stay visible."""
    request_path, report_path, _, _ = _fresh_clone(repo_path, monkeypatch)
    _write(repo_path / "gcd.v", _GCD_RTL + "\n// an edit after the fact\n")

    argv = ["synthesize", request_path, "--check", report_path]
    if skip_deck:
        argv.append("--skip-deck")
    code, result = _check(argv, capsys)

    assert (code, result["status"]) == (_EXIT_DRIFTED, "drifted")
    rows = _rows(result)
    assert [_INPUT, _NETLIST] == [f for f, row in rows.items() if not row["match"]]
    assert rows[_INPUT]["actual"] != rows[_INPUT]["expected"]
    assert rows[_NETLIST]["status"] == "unverifiable"
    if skip_deck:
        assert result["skipped"] == [_SKIPPED_DECK]


def test_present_but_different_netlist_stays_drifted(repo_path, monkeypatch, capsys):
    request_path, _, report_path = _committed_netlist_report(repo_path, monkeypatch)
    bad = repo_path / "bad.v"
    _write(bad, "module gcd(); endmodule\n")

    code, result = _check(
        ["synthesize", request_path, "--check", report_path, "--netlist", str(bad)],
        capsys,
    )

    assert (code, result["status"]) == (_EXIT_DRIFTED, "drifted")
    row = _rows(result)[_NETLIST]
    assert row["actual"] and row["actual"] != row["expected"]
    assert "status" not in row
    assert "reason" not in row


def test_report_without_a_recorded_netlist_hash_stays_drifted(
    repo_path, monkeypatch, capsys
):
    """A legacy report, or an `abc_timeout` partial, records no
    `netlist_sha256` (nor, for the partial, a top-level `netlist_path`):
    nothing to verify against is never a pass, and stays `drifted` as
    before -- a missing baseline, unlike a baseline whose file is missing."""
    request_path, report, _ = _committed_netlist_report(repo_path, monkeypatch)
    del report["netlist_sha256"], report["netlist_path"]
    report_path = _write_report(repo_path / "old.synth.json", report)

    code, result = _check(["synthesize", request_path, "--check", report_path], capsys)

    assert (code, result["status"]) == (_EXIT_DRIFTED, "drifted")
    row = _rows(result)[_NETLIST]
    assert row["expected"] is None
    assert row["actual"] is None
    assert "status" not in row
    assert "reason" not in row


def test_repo_relative_path_outside_any_checkout_is_unverifiable(
    tmp_path_factory, monkeypatch, capsys
):
    """A `scope: "repo"` path is joined to the checkout holding the report.
    Copied out of every checkout, the report names a relative path that
    resolves to nothing, and the reason says which -- it names the recorded
    path rather than a location that was never looked at."""
    repo = tmp_path_factory.mktemp("repo")
    (repo / ".git").mkdir()
    request_path, report, _ = _committed_netlist_report(repo, monkeypatch)
    report_path = _write_report(tmp_path_factory.mktemp("elsewhere") / "r.json", report)

    code, result = _check(["synthesize", request_path, "--check", report_path], capsys)

    assert (code, result["status"]) == (_EXIT_UNVERIFIABLE, "unverifiable")
    row = _rows(result)[_NETLIST]
    assert row["status"] == "unverifiable"
    assert report["netlist_path"]["path"] in row["reason"]
    assert "outside any checkout" in row["reason"]
    assert "--netlist FILE" in row["reason"]


def test_plain_check_result_still_reads_an_unreadable_hash_as_drift():
    """Other verbs' `--check` results are unchanged: `klt drc`/`klt erc`/`klt
    equiv`/`klt place-and-route` build theirs with `build_check_result`, which
    keeps reading a `null` actual as drift and decorates no row."""
    result = build_check_result(
        report_path="r.json",
        checks=[hash_check("provenance.input.content_hash", "sha256:x", None)],
    )

    assert result["status"] == "drifted"
    assert result["checks"] == [
        {
            "field": "provenance.input.content_hash",
            "expected": "sha256:x",
            "actual": None,
            "match": False,
        }
    ]


def test_restored_netlist_is_match_again(repo_path, monkeypatch, capsys):
    """A plain run or a restored file supplies the netlist: the same report
    then verifies, with the row carrying no verdict of its own."""
    request_path, report_path, netlist, data = _fresh_clone(repo_path, monkeypatch)
    argv = ["synthesize", request_path, "--check", report_path]
    assert _check(argv, capsys)[0] == _EXIT_UNVERIFIABLE

    Path(repo_path / netlist).write_bytes(data)

    code, result = _check(argv, capsys)
    assert (code, result["status"]) == (_EXIT_MATCH, "match")
    assert "status" not in _rows(result)[_NETLIST]

    code, text = _check(argv, capsys, "text")
    assert code == _EXIT_MATCH
    assert "  [OK] netlist_sha256\n" in text


def test_rerun_does_not_need_the_committed_netlist(repo_path, monkeypatch, capsys):
    """`--rerun` output and exit codes are unchanged: it re-synthesizes and
    strips run-scoped paths from the diff, so an absent netlist is not a
    verdict of its own there."""
    request_path, report_path, _, _ = _fresh_clone(repo_path, monkeypatch)

    code, result = _check(
        ["synthesize", request_path, "--check", report_path, "--rerun"], capsys
    )

    assert (code, result["mode"], result["status"]) == (_EXIT_MATCH, "rerun", "match")
    assert result["drift"] == []
