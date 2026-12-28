"""Issue #9617: an ``evidence`` key no graded row reads is reported as an
``unmatched_evidence_key`` finding instead of being dropped without a trace.

The finding is report-only: it never moves a row, ``tier``, the counts or the
exit code. Lives beside ``tests/test_signoff.py`` (that file sits at its
size-ratchet ceiling), reusing its fixtures, exactly like
``test_signoff_disclosed_evidence``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_fleet_report, build_tier_report
from klayout_tools.signoff_unmatched_evidence import (
    FINDING_UNMATCHED_EVIDENCE_KEY,
    unmatched_evidence_findings,
)
from test_signoff import DRC_CLEAN_ENVELOPE, _manifest, _write


def _finding(key: str) -> dict:
    return {"finding": FINDING_UNMATCHED_EVIDENCE_KEY, "key": key}


def _without_findings(report: dict) -> dict:
    return {name: value for name, value in report.items() if name != "findings"}


def _item_3_status(report: dict, partition: str | None = None) -> str:
    return next(
        row["status"]
        for row in report["items"]
        if row["tier"] == "T1" and row["id"] == 3 and row["partition"] == partition
    )


def test_unknown_key_on_a_mixed_signal_block_is_reported_not_graded(tmp_path):
    """The issue's reproduction: ``3.top`` for a mixed-signal block's
    assembled top stream. One finding names it; nothing else in the report
    differs from the same manifest without the key."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    report = build_tier_report(_manifest(kind="mixed-signal", evidence={"3.top": drc}))

    assert report["findings"] == [_finding("3.top")]
    assert _without_findings(report) == build_tier_report(
        _manifest(kind="mixed-signal")
    )
    assert _item_3_status(report, "analog") == "unmet"
    assert _item_3_status(report, "digital") == "unmet"


def test_other_kinds_partition_key_on_a_single_kind_block_is_reported(tmp_path):
    """``docs/cli/signoff.md``: the qualifier for the *other* partition
    matches nothing (``7.analog`` on a ``digital`` manifest), so it is
    reported rather than silently falling through."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    on_analog = build_tier_report(_manifest(kind="analog", evidence={"3.digital": drc}))
    on_digital = build_tier_report(
        _manifest(kind="digital", evidence={"7.analog": drc})
    )

    assert on_analog["findings"] == [_finding("3.digital")]
    assert on_digital["findings"] == [_finding("7.analog")]
    assert _item_3_status(on_analog) == "unmet"


def test_own_kind_qualifier_on_a_single_kind_block_is_graded_not_reported(tmp_path):
    """Issue #2362 / ``docs/cli/signoff.md``: the qualified form is not
    mixed-signal-only. ``3.analog`` on a ``kind: analog`` manifest is read
    (it grades item 3 ``met``), so it must not be flagged -- the curated
    issue text listed this spelling as unmatched, which the grader and its
    documentation contradict."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    report = build_tier_report(_manifest(kind="analog", evidence={"3.analog": drc}))

    assert _item_3_status(report) == "met"
    assert "findings" not in report


@pytest.mark.parametrize("kind", ["analog", "digital", "mixed-signal"])
@pytest.mark.parametrize(
    "key",
    ["3", "3.analog", "3.digital", "3.top", "03", " 3", "3.analog.x", "abc", "99", ""],
)
def test_a_key_is_reported_exactly_when_grading_never_reads_it(tmp_path, kind, key):
    """The oracle is the grader itself: citing passing DRC evidence under
    ``key`` moves item 3's verdict if and only if the key is read, and the
    finding appears if and only if it did not."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    partitions = ("analog", "digital") if kind == "mixed-signal" else (kind,)

    report = build_tier_report(_manifest(kind=kind, evidence={key: drc}))

    graded = any(
        _item_3_status(report, partition if kind == "mixed-signal" else None) == "met"
        for partition in partitions
    )
    assert ("findings" not in report) == graded
    if not graded:
        assert report["findings"] == [_finding(key)]


def test_matched_keys_leave_the_report_without_a_findings_key(tmp_path):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    report = build_tier_report(
        _manifest(
            kind="mixed-signal",
            evidence={"3": drc, "7.analog": drc, "7.digital": drc, "11": []},
        )
    )

    assert "findings" not in report
    assert json.dumps(report) == json.dumps(_without_findings(report))


def test_item_11_keys_are_matched_and_its_set_is_not_split_into_keys(tmp_path):
    """Item 11 grades the *set* of entries under one key (a list, or a list
    of groups); those entries are not keys, and the bare and qualified item
    keys are read like every other item's."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    ok = build_tier_report(
        _manifest(
            kind="mixed-signal",
            evidence={"11": [drc, drc], "11.analog": [[drc], [drc]]},
        )
    )
    typo = build_tier_report(
        _manifest(kind="mixed-signal", evidence={"11.supply": [drc]})
    )

    assert "findings" not in ok
    assert typo["findings"] == [_finding("11.supply")]


def test_disclosed_evidence_keys_are_not_evidence_keys(tmp_path, monkeypatch):
    """``disclosed_evidence`` is a separate map with its own validation; its
    keys are never mistaken for unmatched ``evidence`` keys, and a matching
    ``evidence`` key beside it stays unflagged."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sta.json").write_text("{}")
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    report = build_tier_report(
        {
            "block": "demo",
            "kind": "digital",
            "evidence": {"3": drc},
            "disclosed_evidence": {"5.digital": "sta.json"},
        }
    )

    assert "findings" not in report


def test_each_unmatched_key_is_one_finding_in_manifest_order(tmp_path):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)

    report = build_tier_report(
        _manifest(
            kind="analog",
            evidence={"4.top": drc, "3": drc, "1.digital": drc, "12": drc},
        )
    )

    assert report["findings"] == [
        _finding("4.top"),
        _finding("1.digital"),
        _finding("12"),
    ]


def test_a_tiers_doc_row_makes_its_key_matched_and_a_missing_row_does_not():
    """Matching follows the rows the report actually grades, not a fixed
    1-11: with only items 3 and 4 graded, a citation for item 5 has no row."""
    findings = unmatched_evidence_findings(
        {"3": "x", "4.analog": "x", "5": "x"}, [3, 4], ("analog",)
    )

    assert findings == [_finding("5")]


def test_a_non_string_key_is_reported_not_crashed_on():
    """The CLI's strict JSON reader cannot produce one; a library caller's
    dict can. It can never equal a string key the grader builds."""
    assert unmatched_evidence_findings({3: "x"}, [3], ("analog",)) == [_finding("3")]


def test_the_exit_code_and_verdict_are_unchanged_by_an_unmatched_key(tmp_path):
    plain = _write(tmp_path, "plain.json", _manifest(kind="mixed-signal"))
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    typo = _write(
        tmp_path, "typo.json", _manifest(kind="mixed-signal", evidence={"3.top": drc})
    )

    assert (
        main(["signoff", "--manifest", typo, "--format", "json"])
        == main(["signoff", "--manifest", plain, "--format", "json"])
        == 3
    )


def test_json_output_carries_the_finding(tmp_path, capsys):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    manifest = _write(
        tmp_path, "m.json", _manifest(kind="mixed-signal", evidence={"3.top": drc})
    )

    main(["signoff", "--manifest", manifest, "--format", "json"])

    assert json.loads(capsys.readouterr().out)["findings"] == [_finding("3.top")]


def test_text_output_surfaces_the_finding_and_only_when_present(tmp_path, capsys):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    typo = _write(
        tmp_path, "typo.json", _manifest(kind="mixed-signal", evidence={"3.top": drc})
    )
    clean = _write(tmp_path, "clean.json", _manifest(kind="mixed-signal"))

    main(["signoff", "--manifest", typo, "--format", "text"])
    flagged = capsys.readouterr().out
    main(["signoff", "--manifest", clean, "--format", "text"])
    unflagged = capsys.readouterr().out

    assert "finding: unmatched_evidence_key" in flagged
    assert "'3.top'" in flagged
    assert "cannot change the verdict" in flagged
    assert "finding:" not in unflagged


def test_fleet_rollup_carries_the_finding_verbatim(tmp_path):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    block = _manifest(kind="mixed-signal", evidence={"3.top": drc})

    fleet = build_fleet_report({"blocks": [block]})

    assert fleet["blocks"][0]["findings"] == [_finding("3.top")]
