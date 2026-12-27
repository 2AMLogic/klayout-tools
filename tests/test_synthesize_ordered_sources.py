"""The order-sensitive source pin of a multi-source `klt synthesize` report
(issue #10945).

A request's `provenance.input.content_hash` is the shared source-role digest
`klt functional-verification`/`klt formal`/`klt equiv` record too, so it
stays order-independent (the rescope recorded on the issue: `klt signoff`
compares that one field across verbs). A multi-source report additionally
records `provenance.input.ordered_content_hash`, and this module covers that
pin: what the run records, what cheap `--check` does with it, and what
`--rerun` compares.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import synthesize
from klayout_tools._digest import legacy_combined_content_hash, ordered_content_hash
from klayout_tools._provenance import combined_content_hash
from klayout_tools.cli import main
from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _base_request,
    _no_pdk,
    _setup_success_env,
    _stub_yosys_success,
)
from test_synthesize import _write_request as _rewrite_request
from test_synthesize_check_legacy_digest import (
    _DOCTORED,
    _SOURCES,
    _by_field,
    _two_source_env,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def repo_path(tmp_path: Path) -> Path:
    """`tests/test_synthesize.py`'s own `tmp_path` override (which seeds a
    `.git` marker, issue #1844) is module-local; this reproduces it, so path
    fields report `scope: "repo"` and the script carries relative paths."""
    (tmp_path / ".git").mkdir()
    return tmp_path


ORDER_FIELD = "provenance.input.ordered_content_hash"
UNRECORDED_REASON = (
    "report records no provenance.input.ordered_content_hash: source bytes "
    "were verified, their order was not (predates issue #10945); rerun klt "
    "synthesize and commit the new report to pin the order"
)
_AS_WRITTEN = (_SOURCES[1], _SOURCES[0])
_REORDERED = (_SOURCES[0], _SOURCES[1])


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ordered(root: Path, order=_AS_WRITTEN) -> str:
    """The pin spelled out independently of the code under test: a label,
    then each file's SHA-256 hex digest, concatenated in list order."""
    per_file = [_sha((root / name).read_bytes()) for name in order]
    return "sha256:" + _sha(("klt-ordered-sources-v1:" + "".join(per_file)).encode())


def _paths(root: Path, order=_AS_WRITTEN) -> list[str]:
    return [str(root / name) for name in order]


def _no_yosys(monkeypatch) -> None:
    monkeypatch.setattr(
        synthesize,
        "run_in_group",
        lambda *a, **k: pytest.fail("--check must not invoke Yosys"),
    )


def _committed(root: Path, monkeypatch, *, sources=None):
    """Synthesize `_two_source_env`'s request (`zzz_pad.v` first) against the
    stubbed Yosys and commit the report. ``sources`` rewrites the request
    afterwards, as a reordered request would be edited on disk. Returns
    ``(request_path, report, report_path)``."""
    request_path = _two_source_env(root, monkeypatch)
    _stub_yosys_success(monkeypatch)
    report = run_synthesize(request_path)
    report_path = str(_save(root, report))
    if sources is not None:
        _rewrite_request(Path(request_path), _base_request(sources=list(sources)))
    return request_path, report, report_path


def _save(root: Path, report: dict) -> Path:
    path = root / "gcd.synth.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def _predates_the_pin(root: Path, report: dict, *, digest_sorted: bool) -> Path:
    """Make the fresh report one an earlier release recorded: no ordered pin,
    and `content_hash` in the format that release wrote."""
    del report["provenance"]["input"]["ordered_content_hash"]
    if not digest_sorted:
        report["provenance"]["input"]["content_hash"] = legacy_combined_content_hash(
            _paths(root)
        )
    return _save(root, report)


def test_multi_source_report_records_the_ordered_pin_beside_the_shared_hash(
    repo_path, monkeypatch
):
    request_path = _two_source_env(repo_path, monkeypatch)
    _stub_yosys_success(monkeypatch)

    report = run_synthesize(request_path)

    block = report["provenance"]["input"]
    assert block["role"] == "source"
    assert block["content_hash"] == combined_content_hash(_paths(repo_path))
    assert block["ordered_content_hash"] == ordered_content_hash(_paths(repo_path))
    assert block["ordered_content_hash"] == _ordered(repo_path)
    assert block["ordered_content_hash"] != block["content_hash"]


def test_single_source_report_records_no_ordered_pin(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch)

    report = run_synthesize(request_path)

    assert "ordered_content_hash" not in report["provenance"]["input"]


def test_ordered_pin_follows_request_order_and_not_checkout_layout(tmp_path):
    first = tmp_path / "a"
    second = tmp_path / "deeper" / "b"
    for root in (first, second):
        root.mkdir(parents=True)
        (root / "x.v").write_text("module x; endmodule\n", encoding="utf-8")
        (root / "y.v").write_text("module y; endmodule\n", encoding="utf-8")

    forward = ordered_content_hash([str(first / "x.v"), str(first / "y.v")])
    backward = ordered_content_hash([str(first / "y.v"), str(first / "x.v")])
    elsewhere = ordered_content_hash([str(second / "x.v"), str(second / "y.v")])
    repeated = ordered_content_hash([str(first / "y.v"), str(first / "y.v")])

    assert forward != backward
    assert forward == elsewhere
    assert repeated not in (forward, backward)
    assert ordered_content_hash([str(first / "missing.v")]) is None


def test_check_matches_the_same_request_order(repo_path, monkeypatch):
    request_path, _report, report_path = _committed(repo_path, monkeypatch)
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert (result["status"], result.get("skipped")) == ("match", None)
    entry = _by_field(result)[ORDER_FIELD]
    assert (entry["expected"], entry["match"]) == (_ordered(repo_path), True)
    assert len(result["checks"]) == 7


def test_check_drifts_on_a_reordered_request_with_the_netlist_still_on_disk(
    repo_path, monkeypatch
):
    """The issue's case: the same files in the other order, the committed
    netlist untouched. The shared digest still matches, so only the ordered
    pin can report it."""
    request_path, _report, report_path = _committed(
        repo_path, monkeypatch, sources=_REORDERED
    )
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "drifted"
    failed = [check for check in result["checks"] if not check["match"]]
    assert [check["field"] for check in failed] == [ORDER_FIELD]
    assert failed[0]["actual"] == _ordered(repo_path, _REORDERED)
    assert "skipped" not in result


@pytest.mark.parametrize(
    "digest_sorted", [True, False], ids=["since-9036", "through-0.10.0"]
)
def test_check_verifies_bytes_but_discloses_the_unverified_order_of_an_older_report(
    repo_path, monkeypatch, digest_sorted
):
    """Both order-independent formats releases have recorded. The bytes are
    still verified, the order cannot be, and the payload says so."""
    request_path, report, _path = _committed(repo_path, monkeypatch)
    report_path = str(_predates_the_pin(repo_path, report, digest_sorted=digest_sorted))
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "match"
    assert all(check["match"] for check in result["checks"])
    assert ORDER_FIELD not in _by_field(result)
    assert result["skipped"] == [{"field": ORDER_FIELD, "reason": UNRECORDED_REASON}]


def test_check_cannot_see_a_reordered_request_through_an_older_report(
    repo_path, monkeypatch
):
    """The disclosed limit: an older report has no order to compare, so the
    reordered request still reads `match`, with the skipped row saying why."""
    request_path, report, _path = _committed(repo_path, monkeypatch, sources=_REORDERED)
    report_path = str(_predates_the_pin(repo_path, report, digest_sorted=True))
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "match"
    assert result["skipped"] == [{"field": ORDER_FIELD, "reason": UNRECORDED_REASON}]


def test_an_older_report_still_drifts_on_an_edited_source(repo_path, monkeypatch):
    request_path, report, _path = _committed(repo_path, monkeypatch)
    report_path = str(_predates_the_pin(repo_path, report, digest_sorted=False))
    (repo_path / "gcd.v").write_text("module edited; endmodule\n", encoding="utf-8")
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "drifted"
    assert _by_field(result)["provenance.input.content_hash"]["match"] is False


def test_tolerance_for_older_digests_never_covers_the_ordered_pin(
    repo_path, monkeypatch
):
    """A report carrying the pre-#9036 digest *and* an ordered pin: the
    legacy tolerance applies to the byte digest only, so a reordered request
    is still `drifted` on the pin."""
    request_path, report, _path = _committed(repo_path, monkeypatch, sources=_REORDERED)
    report["provenance"]["input"]["content_hash"] = legacy_combined_content_hash(
        _paths(repo_path)
    )
    report_path = str(_save(repo_path, report))
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "drifted"
    assert _by_field(result)["provenance.input.content_hash"]["match"] is True
    assert _by_field(result)[ORDER_FIELD]["match"] is False


def test_a_doctored_ordered_pin_is_drifted(repo_path, monkeypatch):
    request_path, report, _path = _committed(repo_path, monkeypatch)
    report["provenance"]["input"]["ordered_content_hash"] = _DOCTORED
    report_path = str(_save(repo_path, report))
    _no_yosys(monkeypatch)

    result = synthesize.check_synthesize_report(report_path, request_path)

    assert result["status"] == "drifted"
    assert [c["field"] for c in result["checks"] if not c["match"]] == [ORDER_FIELD]


def test_skip_deck_lists_both_skipped_rows_for_an_older_report(repo_path, monkeypatch):
    request_path, report, _path = _committed(repo_path, monkeypatch)
    report_path = str(_predates_the_pin(repo_path, report, digest_sorted=True))
    _no_pdk(monkeypatch)

    result = synthesize.check_synthesize_report(
        report_path, request_path, skip_deck=True
    )

    assert result["status"] == "match"
    assert result["skipped"] == [
        {"field": ORDER_FIELD, "reason": UNRECORDED_REASON},
        {
            "field": "provenance.deck.content_hash",
            "reason": "--skip-deck: liberty not resolved",
        },
    ]


def test_cli_check_exit_codes_and_text_for_the_ordered_pin(
    repo_path, monkeypatch, capsys
):
    request_path, report, report_path = _committed(
        repo_path, monkeypatch, sources=_REORDERED
    )
    argv = ["synthesize", request_path, "--check", report_path]

    assert main([*argv, "--format", "json"]) == 3
    drifted = json.loads(capsys.readouterr().out)
    assert [c["field"] for c in drifted["checks"] if not c["match"]] == [ORDER_FIELD]

    report_path = str(_predates_the_pin(repo_path, report, digest_sorted=True))
    assert main([*argv, "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert f"[SKIPPED] {ORDER_FIELD}: {UNRECORDED_REASON}" in out


def test_rerun_reports_an_order_change_however_the_mapped_output_lands(
    repo_path, monkeypatch
):
    """The stub returns the same netlist for any request, so nothing in the
    synthesis result moved: the order change is still a drift, on the pin."""
    request_path, _report, report_path = _committed(repo_path, monkeypatch)

    same = synthesize.rerun_synthesize_report(report_path, request_path)
    assert (same["status"], same["drift"]) == ("match", [])
    assert same["fresh"]["provenance"]["input"]["ordered_content_hash"] == _ordered(
        repo_path
    )

    _rewrite_request(Path(request_path), _base_request(sources=list(_REORDERED)))
    reordered = synthesize.rerun_synthesize_report(report_path, request_path)
    assert reordered["status"] == "drifted"
    assert [entry["field"] for entry in reordered["drift"]] == [ORDER_FIELD]
    assert reordered["fresh"]["provenance"]["input"][
        "ordered_content_hash"
    ] == _ordered(repo_path, _REORDERED)


def test_rerun_of_a_report_without_the_pin_compares_the_synthesis_result(
    repo_path, monkeypatch
):
    request_path, report, report_path = _committed(repo_path, monkeypatch)
    del report["provenance"]["input"]["ordered_content_hash"]
    report.pop("sources_unused", None)
    report_path = str(_save(repo_path, report))

    same = synthesize.rerun_synthesize_report(report_path, request_path)
    assert (same["status"], same["drift"]) == ("match", [])
    assert same.get("not_compared", []) == []

    (repo_path / "zzz_pad.v").write_text("module edited; endmodule\n", encoding="utf-8")
    edited = synthesize.rerun_synthesize_report(report_path, request_path)
    assert edited["status"] == "drifted"
    assert "provenance.input.content_hash" in {
        entry["field"] for entry in edited["drift"]
    }
