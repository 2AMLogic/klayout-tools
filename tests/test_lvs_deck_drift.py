"""``klt lvs --check`` of a report whose curated deck hash alone differs
(issue #11456).

A deck revision used to render exactly like a changed layout: ``status:
"drifted"``, exit ``3``, and nothing but the field names in ``checks[]`` to
tell them apart. The result now carries ``deck_only_drift: true`` when every
other check matched and the deck rows are hashes that moved -- and nothing
else changes: the deck row keeps ``match: false`` with both hashes, the
status stays ``drifted`` and the exit code stays ``3``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import lvs_tmp_repo
import test_lvs as base
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_fixtures import request as _runset_request
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.lvs import check_lvs_report, rerun_lvs_report, run_lvs
from klayout_tools.lvs_deck_drift import mark_deck_only_drift
from test_lvs_extraction_deck import (
    CHECK_FIELD,
    OTHER,
    RUNNING,
    _flow,
    _request,
    _rows,
)

tmp_path = lvs_tmp_repo.tmp_path  # a repo root, so every input resolves

DECK_FIELD = "provenance.deck.content_hash"
RUNSET_FIELD = "provenance.runset.content_hash"
LAYOUT_FIELD = "environment.layout_sha256"
KEY = "deck_only_drift"
NOTE = "note: only the curated deck differs among the checks that ran"
_STATUSES = {0: "match", 3: "drifted", 4: "unverifiable"}


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _commit(tmp_path, report: dict) -> str:
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))
    return str(path)


def _inline_report(tmp_path) -> str:
    """An inline-extraction report (``layout.file`` + ``layout.deck``) over
    the corpus inverter, with both inputs inside the checkout."""
    gds = tmp_path / "inv.gds"
    shutil.copyfile(base.SKY130_INV, gds)
    reference = str(tmp_path / "ref.spice")
    extracted = run_extract(str(gds), "sky130", output=reference)
    request = {
        "layout": {"file": str(gds), "deck": "sky130"},
        "reference": {"netlist": reference, "top": extracted["top"]},
    }
    return _commit(tmp_path, run_lvs(json.dumps(request)))


def _rewrite(path: str, edit) -> None:
    data = json.loads(Path(path).read_text())
    edit(data)
    Path(path).write_text(json.dumps(data))


def _stale_deck(data: dict) -> None:
    data["provenance"]["deck"]["content_hash"] = OTHER


def _check(capsys, path: str, *flags: str) -> dict:
    code = main(["lvs", "--check", path, *flags, "--format", "json"])
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == _STATUSES[code]
    return result


def _check_text(capsys, path: str) -> tuple[int, str]:
    code = main(["lvs", "--check", path])
    return code, capsys.readouterr().out


def _failing(result: dict) -> list[str]:
    return [check["field"] for check in result["checks"] if not check["match"]]


def test_a_matching_report_carries_no_deck_only_drift_key(tmp_path, capsys):
    report = _inline_report(tmp_path)
    result = _check(capsys, report)

    assert result["status"] == "match" and _failing(result) == []
    assert list(result) == [
        "schema_version",
        "mode",
        "report",
        "status",
        "report_status",
        "report_error_count",
        "checks",
        "advisories",
    ]
    code, out = _check_text(capsys, report)
    assert code == 0 and "status: match" in out
    assert "note:" not in out


def test_deck_only_drift_is_flagged_and_stays_drifted(tmp_path, capsys):
    report = _inline_report(tmp_path)
    _rewrite(report, _stale_deck)

    result = _check(capsys, report)

    assert result["status"] == "drifted" and result[KEY] is True
    assert result["report_status"] == "match" and result["report_error_count"] == 0
    assert _failing(result) == [DECK_FIELD]
    deck = _rows(result)[DECK_FIELD]
    assert (deck["expected"], deck["actual"], deck["match"]) == (OTHER, RUNNING, False)


def test_deck_only_drift_text_names_it(tmp_path, capsys):
    report = _inline_report(tmp_path)
    _rewrite(report, _stale_deck)

    code, out = _check_text(capsys, report)

    assert code == 3
    assert out.startswith(
        f"report: {report}\nstatus: drifted\n"
        "report_status: match\nreport_error_count: 0\n"
    )
    assert f"  [DRIFTED] {DECK_FIELD}\n" in out
    assert NOTE in out
    assert "does not show the verdict holds under the new deck" in out


@pytest.mark.parametrize(
    ("edited", "field"),
    [("inv.gds", LAYOUT_FIELD), ("ref.spice", "environment.reference_sha256")],
)
def test_deck_and_input_drift_is_not_deck_only(tmp_path, capsys, edited, field):
    report = _inline_report(tmp_path)
    _rewrite(report, _stale_deck)
    path = tmp_path / edited
    path.write_bytes(path.read_bytes() + b"\n* edited\n")

    result = _check(capsys, report)

    assert result["status"] == "drifted"
    assert _failing(result) == [field, DECK_FIELD]
    assert KEY not in result


def test_deck_drift_with_an_unavailable_input_is_not_deck_only(tmp_path, capsys):
    report = _inline_report(tmp_path)
    _rewrite(report, _stale_deck)
    (tmp_path / "ref.spice").unlink()

    result = _check(capsys, report)

    assert result["status"] == "drifted"
    assert _rows(result)["environment.reference_sha256"]["status"] == "unverifiable"
    assert KEY not in result


def test_extraction_deck_drift_alone_is_flagged(tmp_path, capsys):
    request, _ = _flow(tmp_path, OTHER)

    result = _check(capsys, _commit(tmp_path, run_lvs(request)))

    assert result["status"] == "drifted" and result[KEY] is True
    assert _failing(result) == [CHECK_FIELD]
    assert _rows(result)[CHECK_FIELD]["expected"] == OTHER


def test_both_deck_rows_drifted_is_flagged(tmp_path, capsys):
    _flow(tmp_path, OTHER)
    request = _request(tmp_path, layout_extra={"deck": "sky130"})
    report = _commit(tmp_path, run_lvs(request))
    _rewrite(report, _stale_deck)

    result = _check(capsys, report)

    assert result[KEY] is True
    assert _failing(result) == [DECK_FIELD, CHECK_FIELD]


def test_inherited_deck_drift_with_a_user_deck_file(tmp_path, capsys):
    request, _ = _flow(tmp_path, OTHER)
    deck_file = tmp_path / "local_deck.py"
    deck_file.write_text("from klayout_tools.decks.sky130 import EXTRACTION_DECK\n")
    report = _commit(tmp_path, run_lvs(request, deck_file=str(deck_file)))

    result = _check(capsys, report)
    assert _failing(result) == [CHECK_FIELD]
    assert result[KEY] is True

    deck_file.write_text(deck_file.read_text() + "# locally edited\n")
    result = _check(capsys, report)
    assert result["status"] == "drifted"
    assert _failing(result) == [DECK_FIELD, CHECK_FIELD]
    assert KEY not in result


@pytest.mark.parametrize("baseline", [None, "", {}, False, "sha256:abc"])
def test_deck_row_without_a_valid_baseline_hash_is_not_deck_only(
    tmp_path, capsys, baseline
):
    report = _inline_report(tmp_path)

    def unbased(data):
        data["provenance"]["deck"]["content_hash"] = baseline

    _rewrite(report, unbased)

    result = _check(capsys, report)

    assert result["status"] == "drifted" and _failing(result) == [DECK_FIELD]
    assert _rows(result)[DECK_FIELD]["expected"] == baseline
    assert KEY not in result


def test_a_deck_this_install_does_not_ship_is_not_deck_only(tmp_path, capsys):
    report = _inline_report(tmp_path)

    def unknown(data):
        _stale_deck(data)
        data["provenance"]["deck"]["name"] = "no_such_deck"

    _rewrite(report, unknown)

    result = _check(capsys, report)

    assert result["status"] == "unverifiable"
    assert _rows(result)[DECK_FIELD]["actual"] is None
    assert KEY not in result


@pytest.mark.parametrize(
    ("deck_override", "expected", "actual"),
    [
        pytest.param({"content_hash": None}, None, RUNNING, id="no-baseline"),
        pytest.param({"name": "no_such_deck"}, RUNNING, None, id="uninstalled-deck"),
    ],
)
def test_known_deck_drift_with_an_uncheckable_deck_is_not_deck_only(
    tmp_path, capsys, deck_override, expected, actual
):
    _flow(tmp_path, OTHER)
    request = _request(tmp_path, layout_extra={"deck": "sky130"})
    report = run_lvs(request)
    report["provenance"]["deck"].update(deck_override)

    result = _check(capsys, _commit(tmp_path, report))

    assert result["status"] == "drifted"
    assert _failing(result) == [DECK_FIELD, CHECK_FIELD]
    rows = _rows(result)
    assert (rows[DECK_FIELD]["expected"], rows[DECK_FIELD]["actual"]) == (
        expected,
        actual,
    )
    assert (rows[CHECK_FIELD]["expected"], rows[CHECK_FIELD]["actual"]) == (
        OTHER,
        RUNNING,
    )
    assert KEY not in result


def test_runset_drift_is_input_drift(tmp_path, fake_klayout):
    report = _commit(tmp_path, run_lvs(_runset_request(tmp_path, 1)))
    assert KEY not in check_lvs_report(report)
    (tmp_path / "pdk.lvs").write_text("# changed\n")

    result = check_lvs_report(report)

    assert result["status"] == "drifted" and KEY not in result
    assert [check["field"] for check in result["checks"] if not check["match"]] == [
        RUNSET_FIELD
    ]


def test_runset_report_with_an_inherited_deck_is_not_deck_only(tmp_path, fake_klayout):
    report = run_lvs(_runset_request(tmp_path, 1))
    report["provenance"]["extraction_deck"] = {"name": "sky130", "content_hash": OTHER}

    result = check_lvs_report(_commit(tmp_path, report))

    assert result["status"] == "drifted"
    assert _failing(result) == [CHECK_FIELD]
    assert _rows(result)[RUNSET_FIELD]["match"] is True
    assert KEY not in result


def test_rerun_replays_the_pre_extracted_netlist_and_its_deck(tmp_path):
    request, _ = _flow(tmp_path, OTHER)
    result = rerun_lvs_report(_commit(tmp_path, run_lvs(request)))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["provenance"]["extraction_deck"]["content_hash"] == OTHER
    assert KEY not in result


# --- mark_deck_only_drift, on synthetic checks ------------------------------


def _result(*checks: dict) -> dict:
    return {"status": "drifted", "checks": list(checks)}


def _row(field: str, match: bool, expected=OTHER, actual=RUNNING) -> dict:
    return {"field": field, "expected": expected, "actual": actual, "match": match}


def test_mark_adds_the_key_to_the_same_object():
    result = _result(_row(LAYOUT_FIELD, True), _row(DECK_FIELD, False))

    assert mark_deck_only_drift(result, {}) is result
    assert result[KEY] is True


@pytest.mark.parametrize(
    "check",
    [
        _row(LAYOUT_FIELD, False),
        _row(LAYOUT_FIELD, False, actual=None),
        {**_row(LAYOUT_FIELD, False), "status": "not_checked"},
    ],
)
def test_any_other_check_that_did_not_match_leaves_the_result_alone(check):
    result = _result(check, _row(DECK_FIELD, False))

    assert mark_deck_only_drift(result, {}) is result and KEY not in result


@pytest.mark.parametrize(
    "deck",
    [
        _row(DECK_FIELD, False, expected=None),
        _row(DECK_FIELD, False, actual=None),
        _row(DECK_FIELD, True),
        _row(RUNSET_FIELD, False),
    ],
)
def test_only_a_known_deck_hash_that_moved_counts(deck):
    result = _result(_row(LAYOUT_FIELD, True), deck)

    assert KEY not in mark_deck_only_drift(result, {})
