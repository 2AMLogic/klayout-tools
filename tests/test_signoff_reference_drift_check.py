"""``reference_drift`` under ``klt signoff --check`` (issue #9684).

``--check`` re-grades a manifest and diffs the result against a committed tier
report. The new ``reference_drift`` key must not read ``drifted`` on its own
-- a report committed before the field existed still reproduces on its graded
content -- while a reference that moved after the record was committed still
does, through the item's own ``status``/``reason``: the exclusion drops the
disclosure, never the verdict.

Fixtures come from ``test_signoff_reference_drift`` (the cross-module pattern
``test_signoff_deck_drift_check`` uses).
"""

from __future__ import annotations

import json

from klayout_tools._report_verify import LIST_ITEM
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_reference_drift import REFERENCE_DRIFT_REPORT_PATHS
from test_signoff_reference_drift import (
    _INVERTER,
    _REGENERATED,
    _committed_lvs,
    _lvs_envelope,
    _report_11,
    _write,
)


def _manifest(*report_paths) -> dict:
    evidence = [str(path) for path in report_paths]
    return {
        "block": "demo",
        "kind": "analog",
        "evidence": {"4": evidence[0] if len(evidence) == 1 else evidence},
    }


def _reference_drift_paths(value, path=()) -> set[tuple[str, ...]]:
    """Every path a ``reference_drift`` key sits at in ``value``, in the
    ``LIST_ITEM`` spelling the exclusion constant uses."""
    found = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "reference_drift":
                found.add((*path, key))
            found |= _reference_drift_paths(item, (*path, key))
    elif isinstance(value, list):
        for item in value:
            found |= _reference_drift_paths(item, (*path, LIST_ITEM))
    return found


def _without_reference_drift(report) -> dict:
    """``report`` as a build before issue #9684 would have committed it."""
    committed = json.loads(json.dumps(report))
    for item in committed["items"]:
        citation = item.get("citation") or {}
        for cited in (
            citation,
            (item.get("detail") or {}).get("cited_evidence"),
            *(item.get("citations") or []),
            *(citation.get("parts") or []),
        ):
            if cited:
                cited.pop("reference_drift", None)
    return committed


def test_check_exclusion_covers_every_reference_drift_in_a_built_report(tmp_path):
    """The sites are read off reports the grader actually builds, one per
    shape an ``lvs`` citation is embedded in -- not restated from the
    constant, so a missed site cannot hide behind a test of the constant."""
    one, _ = _committed_lvs(tmp_path / "one")
    first, _ = _committed_lvs(tmp_path / "first")
    second, _ = _committed_lvs(tmp_path / "second")
    failing = _lvs_envelope(reference="golden.spice", reference_sha256="ab" * 32)
    failing.update(status="mismatch", mismatch_count=1)
    failing_path = _write(tmp_path / "failing" / "lvs.json", json.dumps(failing))
    reports = {
        "met, one report": build_tier_report(_manifest(one)),
        "met, a list": build_tier_report(_manifest(first, second)),
        "unmet, a failing report": build_tier_report(_manifest(failing_path)),
        "met, item 11's lvs part": _report_11(tmp_path / "pd", _INVERTER),
    }
    sites = set()
    for report in reports.values():
        sites |= _reference_drift_paths(report)

    # The shapes reach every site, or this test would pass vacuously -- and
    # none is missing from what `--check` drops.
    assert sites == REFERENCE_DRIFT_REPORT_PATHS


def test_the_stale_refusals_own_explanation_stays_compared(tmp_path):
    """``detail.reference_drift`` explains a verdict; it is not a
    disclosure, so ``--check`` keeps comparing it."""
    report_path, reference = _committed_lvs(tmp_path)
    reference.write_text(_REGENERATED)
    report = build_tier_report(_manifest(report_path))

    assert _reference_drift_paths(report) == {
        ("items", LIST_ITEM, "detail", "reference_drift")
    }
    assert not _reference_drift_paths(report) & REFERENCE_DRIFT_REPORT_PATHS


def test_check_matches_a_record_committed_before_the_field_existed(tmp_path):
    """The hard requirement: the added key alone never reads ``drifted``."""
    report_path, _ = _committed_lvs(tmp_path)
    manifest = _manifest(report_path)
    fresh = build_tier_report(manifest)
    assert _reference_drift_paths(fresh)

    result = check_tier_report(
        _write(
            tmp_path / "out" / "committed.json",
            json.dumps(_without_reference_drift(fresh)),
        ),
        manifest,
    )

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["doc_drift"] is False
    # Excluded from the comparison, never from the response.
    item_4 = next(item for item in result["fresh"]["items"] if item["id"] == 4)
    assert item_4["citation"]["reference_drift"]["state"] == "current"


def test_check_flags_a_reference_regenerated_after_the_record(tmp_path):
    """Dropping the disclosure must not hide the verdict: the record said
    ``met``, the reference moved, and the item's own ``status``/``reason``
    carry the drift."""
    report_path, reference = _committed_lvs(tmp_path)
    manifest = _manifest(report_path)
    committed = _write(
        tmp_path / "out" / "committed.json", json.dumps(build_tier_report(manifest))
    )
    reference.write_text(_REGENERATED)

    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    fields = {entry["field"] for entry in result["drift"]}
    assert any(field.endswith(".status") for field in fields)
    assert any(field.endswith(".reason") for field in fields)


def test_check_exclusion_is_path_keyed_not_name_keyed(tmp_path):
    """A ``reference_drift`` key anywhere else in the report is still
    compared: the exclusion names the places a citation lives, not a key."""
    report_path, _ = _committed_lvs(tmp_path)
    manifest = _manifest(report_path)
    tampered = {**build_tier_report(manifest), "reference_drift": "tampered"}

    result = check_tier_report(
        _write(tmp_path / "out" / "committed.json", json.dumps(tampered)), manifest
    )

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["reference_drift"]
