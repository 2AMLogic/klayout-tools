"""A file-backed citation's ``exit_status`` quotes the verb's own code
(issue #11672).

``klt erc`` writes a success envelope and exits ``3`` on ``violations`` and
``4`` on ``not_checked``; so do ``klt drc`` and ``klt lvs`` on their own
non-passing verdicts. ``klt signoff`` never observes the exit code of a run
whose report it reads off disk, and until #11672 it inferred ``0`` for every
readable envelope -- so T1 item 11, which grades its ``erc`` part on the
supply rules it names rather than on that verdict, carried ``exit_status: 0``
in its record of record beside the run's own ``check_status:
"not_checked"``.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import signoff as signoff_module
from klayout_tools.cli import erc_cmd, lvs_cmd, main
from klayout_tools.coverage import ROLLUP_TABLE, rollup_status
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_exit_status import (
    EXIT_CODE_BY_KIND,
    cited_exit_status,
    without_file_backed_exit_status,
)
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    DRC_CLEAN_NOTHING_CHECKED_ENVELOPE,
    DRC_VIOLATIONS_ENVELOPE,
    ERC_ANTENNA_VIOLATION_ENVELOPE,
    ERC_CLEAN_ENVELOPE,
    ERC_TABLELESS_PDK_ENVELOPE,
    LVS_MATCH_ENVELOPE,
    LVS_MISMATCH_ENVELOPE,
    _item_11,
    _manifest,
    _power_delivery_evidence,
    _write,
)
from test_signoff_foundry_cell_exception import _item3 as _foundry_item3
from test_signoff_foundry_cell_exception import _setup as _foundry_setup

#: The exit-4 run: every `--pdk`-less and every `--findings-only` `klt erc`.
NOT_CHECKED_ERC = ERC_TABLELESS_PDK_ENVELOPE


def _item(result: dict, item_id: int) -> dict:
    return next(item for item in result["items"] if item["id"] == item_id)


def _grade(tmp_path, evidence: dict):
    return build_tier_report(_manifest(kind="digital", evidence=evidence))


def _grade_item_11(tmp_path, erc_envelope: dict) -> dict:
    """Item 11 graded on a compound citation whose ``erc`` part is
    ``erc_envelope`` -- met on every envelope used here, since the item reads
    the supply rules rather than the envelope's own ``status``."""
    evidence = _power_delivery_evidence(
        tmp_path, kind="digital", erc_envelope=erc_envelope
    )
    return _item_11(_grade(tmp_path, {"11": evidence}))


def test_item_11_met_on_an_exit_4_erc_report_quotes_4_on_every_surface(tmp_path):
    """The record of record (issue #11672): item 11 is ``met`` on an ERC
    report whose antenna scope graded nothing and whose connectivity scope
    was clean -- a run ``klt erc`` exits ``4`` on. Before #11672 this
    citation read ``exit_status: 0`` beside its own ``check_status:
    "not_checked"``."""
    item = _grade_item_11(tmp_path, NOT_CHECKED_ERC)

    assert (item["status"], item["reason"]) == ("met", None)
    citation = item["citation"]
    assert citation["check_status"] == "not_checked"
    assert citation["exit_status"] == 4
    erc_part, lvs_part, _ = citation["parts"]
    assert erc_part["exit_status"] == 4
    assert lvs_part["check_status"] == "match"
    assert lvs_part["exit_status"] == 0


def test_item_11_met_on_a_violations_erc_report_quotes_3(tmp_path):
    """An antenna violation on a signal net does not block item 11, so a
    ``violations`` report -- exit ``3`` -- is a routine met citation too."""
    citation = _grade_item_11(tmp_path, ERC_ANTENNA_VIOLATION_ENVELOPE)["citation"]

    assert citation["check_status"] == "violations"
    assert citation["exit_status"] == 3
    assert citation["parts"][0]["exit_status"] == 3


@pytest.mark.parametrize("status", ["clean", "clean_partial"])
def test_item_11_met_on_an_exit_0_erc_report_still_quotes_0(tmp_path, status):
    citation = _grade_item_11(tmp_path, {**ERC_CLEAN_ENVELOPE, "status": status})[
        "citation"
    ]

    assert citation["check_status"] == status
    assert citation["exit_status"] == 0
    assert [part["exit_status"] for part in citation["parts"]] == [0, 0, 0]


def test_text_cite_line_prints_the_verbs_code(tmp_path, capsys):
    """The ``cite:`` line a reviewer reads renders the citation dict, so it
    says ``4`` for the exit-4 run."""
    evidence = _power_delivery_evidence(
        tmp_path, kind="digital", erc_envelope=NOT_CHECKED_ERC
    )
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(kind="digital", evidence={"11": evidence})
    )

    main(["signoff", "--manifest", manifest_path, "--format", "text"])

    cite = next(
        line for line in capsys.readouterr().out.splitlines() if "cite:" in line
    )
    assert "status=not_checked, content_hash=sha256:layoutA, exit_status=4)" in cite


@pytest.mark.parametrize(
    ("envelope", "item_id", "reason", "exit_status"),
    [
        (DRC_VIOLATIONS_ENVELOPE, 3, "check_failed", 3),
        (
            {**DRC_CLEAN_NOTHING_CHECKED_ENVELOPE, "status": "not_checked"},
            3,
            "nothing_checked",
            4,
        ),
        (LVS_MISMATCH_ENVELOPE, 4, "check_failed", 3),
        ({**LVS_MATCH_ENVELOPE, "status": "inconclusive"}, 4, "check_failed", 4),
        ({**DRC_CLEAN_ENVELOPE, "status": "clean_partial"}, 3, "partial_coverage", 0),
    ],
    ids=[
        "drc-violations",
        "drc-not-checked",
        "lvs-mismatch",
        "lvs-inconclusive",
        "drc-clean-partial",
    ],
)
def test_an_unmet_items_cited_evidence_echo_quotes_the_verbs_code(
    tmp_path, envelope, item_id, reason, exit_status
):
    """A refused item echoes the citation it read as ``detail.cited_evidence``
    -- the same surface, the same derivation."""
    path = _write(tmp_path, f"{item_id}.json", envelope)

    item = _item(_grade(tmp_path, {str(item_id): path}), item_id)

    assert (item["status"], item["reason"]) == ("unmet", reason)
    assert item["citation"] is None
    cited = item["detail"]["cited_evidence"]
    assert cited["check_status"] == envelope["status"]
    assert cited["exit_status"] == exit_status


def test_drc_violations_under_a_foundry_cell_exception_quote_3_on_a_met_item(
    tmp_path,
):
    """A ``violations`` report whose every blocker is a disclosed foundry-cell
    exception still renders a ``met`` citation (issue #4530) -- one whose
    run exited ``3``."""
    report, exception = _foundry_setup(tmp_path)

    item = _foundry_item3(report, [exception])

    assert item["status"] == "met", item
    assert item["citation"]["check_status"] == "violations"
    assert item["citation"]["exit_status"] == 3


@pytest.mark.parametrize("returncode", [0, 3])
def test_a_command_backed_citation_quotes_the_observed_code(
    tmp_path, monkeypatch, returncode
):
    """Observed beats derived: the same ``violations`` envelope, printed by a
    command, carries whatever that command returned -- ``0`` included."""
    monkeypatch.setattr(
        signoff_module.subprocess,
        "run",
        lambda command, **kwargs: fake_completed(
            returncode=returncode, stdout=json.dumps(DRC_VIOLATIONS_ENVELOPE)
        ),
    )

    item = _item(_grade(tmp_path, {"3": {"command": ["klt", "drc"]}}), 3)

    assert item["reason"] == "check_failed"
    assert item["detail"]["cited_evidence"]["exit_status"] == returncode


@pytest.mark.parametrize(
    ("kind", "status"),
    [
        ("sim", "pass"),
        ("sim", "not_a_status"),
        ("erc", "not_a_status"),
        ("erc", ["not", "a", "status"]),
    ],
)
def test_outside_the_table_keeps_the_long_standing_zero(kind, status):
    """Issue #11672 is scoped to the kinds whose non-passing verdicts ride a
    success envelope *and* reach a met citation; a passing status of any
    other kind exits ``0``, and a status no verb emits -- a malformed one
    included, quoted verbatim as ``check_status`` -- claims nothing."""
    resolution = {"exit_status": None, "kind": kind, "envelope": {"status": status}}

    assert cited_exit_status(resolution) == 0


def test_the_tables_are_the_verbs_own_tables():
    """One derivation, held to its producers so the two cannot drift."""
    assert EXIT_CODE_BY_KIND["erc"] == erc_cmd._EXIT_CODE_BY_STATUS
    assert EXIT_CODE_BY_KIND["lvs"] == lvs_cmd._EXIT_BY_STATUS
    assert EXIT_CODE_BY_KIND["drc"] == {
        rollup_status(row, success="clean", failure="violations"): row.exit_code
        for row in ROLLUP_TABLE.values()
    }


def test_without_file_backed_exit_status_leaves_the_report_and_commands_alone():
    report = {
        "items": [
            {
                "citation": {
                    "command": None,
                    "exit_status": 0,
                    "parts": [{"command": None, "exit_status": 4}],
                },
                "detail": {"cited_evidence": {"command": None, "exit_status": 3}},
            },
            {"citation": {"command": "klt drc", "exit_status": 0}},
        ]
    }

    view = without_file_backed_exit_status(report)

    first, second = view["items"]
    assert "exit_status" not in first["citation"]
    assert "exit_status" not in first["citation"]["parts"][0]
    assert "exit_status" not in first["detail"]["cited_evidence"]
    assert second["citation"]["exit_status"] == 0
    assert report["items"][0]["citation"]["exit_status"] == 0


def test_check_matches_a_record_committed_with_the_old_inferred_zero(tmp_path):
    """A tier report committed before #11672 reads ``match`` on unchanged
    evidence; the current value is read off the embedded ``fresh`` report."""
    evidence = _power_delivery_evidence(
        tmp_path, kind="digital", erc_envelope=NOT_CHECKED_ERC
    )
    manifest = _manifest(kind="digital", evidence={"11": evidence})
    report = json.loads(json.dumps(build_tier_report(manifest)))
    citation = _item_11(report)["citation"]
    citation["exit_status"] = 0
    citation["parts"][0]["exit_status"] = 0
    committed = _write(tmp_path, "committed.json", report)

    result = check_tier_report(committed, manifest)

    assert (result["status"], result["drift"]) == ("match", [])
    assert result["doc_drift"] is False
    fresh = _item_11(result["fresh"])["citation"]
    assert fresh["exit_status"] == 4
    assert fresh["parts"][0]["exit_status"] == 4


def test_check_still_reports_a_changed_observed_code_as_drift(tmp_path, monkeypatch):
    """An observed code is evidence; only the derived one is left out."""

    def fake_run(returncode):
        return lambda command, **kwargs: fake_completed(
            returncode=returncode, stdout=json.dumps(DRC_CLEAN_ENVELOPE)
        )

    monkeypatch.setattr(signoff_module.subprocess, "run", fake_run(0))
    manifest = _manifest(evidence={"3": {"command": ["klt", "drc"]}})
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))

    monkeypatch.setattr(signoff_module.subprocess, "run", fake_run(3))
    result = check_tier_report(committed, manifest)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        "items.2.citation.exit_status"
    ]
