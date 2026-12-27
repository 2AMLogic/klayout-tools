"""Item 7 refuses a cited ``klt pex`` report that says ``pass`` beside a
``model_set`` ``model_mismatch`` (issue #10462): the two legs instantiated
different device models, so every ``delta[]`` row compared two circuits, not
a parasitic effect. ``klt pex`` grades such a run ``not_checked`` since
#9443, but a report written before that grading says ``pass`` beside the
same finding, and ``klt signoff`` used to take that ``pass`` at face value.
A ``count_only`` finding and a ``null`` or absent ``model_mismatch`` grade
exactly as before. Mirrors ``test_signoff_digital_in_place.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_signoff, build_tier_report
from klayout_tools.signoff_pex_disclosure import (
    DIGITAL_IN_PLACE_OPTION,
    HINT_DIGITAL_IN_PLACE,
    HINT_MODEL_SET_MISMATCH,
    REASON_DIGITAL_NOT_IN_PLACE,
    REASON_MODEL_SET_MISMATCH,
    model_set_refusal,
    pex_leg_refusal,
)
from test_pex_runset_signoff import PEX_RUNSET_PASS_ENVELOPE
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    PEX_PASS_ENVELOPE,
    _manifest,
    _mixed_signal_manifest,
    _write,
)

SIGNOFF_DOC = Path(__file__).parent.parent / "docs" / "cli" / "signoff.md"


def _model_mismatch(kind: str = "model_set") -> dict:
    """The block ``klt pex`` writes, in the shape ``docs/cli/pex.md`` shows."""
    return {
        "kind": kind,
        "reference_only": ["sky130_fd_pr__nfet_g5v0"],
        "extracted_only": ["sky130_fd_pr__nfet_01v8"],
        "counts": {
            "reference": {"sky130_fd_pr__nfet_g5v0": 2},
            "extracted": {"sky130_fd_pr__nfet_01v8": 2},
        },
        "detail": "the reference (schematic) and extracted netlists instantiate "
        "different device models/`.subckt`s ...",
    }


#: A pre-#9443 report: every row met its tolerance and the producer said
#: ``pass`` regardless of the finding, with no ``warnings[]`` entry.
PEX_PASS_MODEL_SET_ENVELOPE = {
    **PEX_PASS_ENVELOPE,
    "model_mismatch": _model_mismatch("model_set"),
}

#: The same run at the #9443 head: the producer grades it ``not_checked``.
PEX_NOT_CHECKED_MODEL_SET_ENVELOPE = {
    **PEX_PASS_MODEL_SET_ENVELOPE,
    "status": "not_checked",
    "warnings": ["model sets differ"],
}


def _item7(tmp_path, envelope, entry=None, **manifest):
    pex = _write(tmp_path, "pex.json", envelope)
    spec = {"file": pex, **(entry or {})}
    report = build_tier_report(_manifest(evidence={"7": spec}, **manifest))
    return next(i for i in report["items"] if i["id"] == 7)


# --- The refusal ------------------------------------------------------------ #


def test_item_7_refuses_a_passing_report_with_a_model_set_finding(tmp_path):
    item = _item7(tmp_path, PEX_PASS_MODEL_SET_ENVELOPE)

    assert (item["status"], item["reason"]) == ("unmet", REASON_MODEL_SET_MISMATCH)
    # A refused item carries no citation, as for every other item-7 refusal.
    assert item["citation"] is None
    assert item["detail"] == {"hint": HINT_MODEL_SET_MISMATCH}


def test_the_hint_names_the_finding_the_re_run_and_the_grading():
    hint = HINT_MODEL_SET_MISMATCH

    assert "different device models" in hint
    assert "`model_set`" in hint
    assert "re-run `klt pex`" in hint
    assert "#9443" in hint
    assert "--flatten-schematic" in hint
    assert "`model_mismatch`" in hint


@pytest.mark.parametrize(
    "mismatch",
    [
        None,
        {"kind": "count_only", "reference_only": [], "extracted_only": []},
        "model_set",
        ["model_set"],
        {"kind": "MODEL_SET"},
        {},
        {"reference_only": ["sky130_fd_pr__nfet_g5v0"]},
    ],
    ids=[
        "null",
        "count_only",
        "string",
        "list",
        "upper_case_kind",
        "empty_object",
        "kindless_lists",
    ],
)
def test_anything_but_a_model_set_block_grades_exactly_as_before(tmp_path, mismatch):
    plain = _item7(tmp_path, PEX_PASS_ENVELOPE)
    cited = _item7(tmp_path, {**PEX_PASS_ENVELOPE, "model_mismatch": mismatch})

    assert (cited["status"], cited["reason"]) == ("met", None)
    assert json.dumps(cited, sort_keys=True) == json.dumps(plain, sort_keys=True)


def test_an_absent_key_is_no_statement_either(tmp_path):
    assert model_set_refusal(PEX_PASS_ENVELOPE) is None
    assert model_set_refusal({"model_mismatch": None}) is None
    assert model_set_refusal({"model_mismatch": _model_mismatch()}) == (
        REASON_MODEL_SET_MISMATCH
    )
    assert REASON_MODEL_SET_MISMATCH == "model_set_mismatch"


def test_the_report_the_producer_grades_not_checked_keeps_check_failed(tmp_path):
    """The #9443 shape is refused one gate earlier, by the envelope's own
    status; the refusal here exists for the report that predates it."""
    item = _item7(tmp_path, PEX_NOT_CHECKED_MODEL_SET_ENVELOPE)

    assert item["reason"] == "check_failed"
    assert item["citation"] is None
    assert "hint" not in item["detail"]


def test_a_failing_report_keeps_check_failed(tmp_path):
    failing = {
        **PEX_PASS_MODEL_SET_ENVELOPE,
        "status": "fail",
        "passed": 2,
        "failed": 1,
    }

    assert _item7(tmp_path, failing)["reason"] == "check_failed"


# --- The gate is item 7's, and it reaches both partitions ------------------- #


def test_the_gate_is_item_7_only(tmp_path):
    path = _write(tmp_path, "pex.json", PEX_PASS_MODEL_SET_ENVELOPE)

    report = build_tier_report(_manifest(evidence={"2": path, "7": path}))

    assert next(i for i in report["items"] if i["id"] == 2)["status"] == "met"
    item_7 = next(i for i in report["items"] if i["id"] == 7)
    assert (item_7["status"], item_7["reason"]) == ("unmet", REASON_MODEL_SET_MISMATCH)


def test_aggregation_mode_does_not_grade_on_the_finding(tmp_path):
    """The *check* keeps its own ``passed``: the gate is item 7's, not the
    check's, exactly as for ``no_parasitics``."""
    path = _write(tmp_path, "pex.json", PEX_PASS_MODEL_SET_ENVELOPE)

    result = build_signoff([path])

    assert result["status"] == "pass"
    assert result["checks"][0]["passed"] is True


def test_a_digital_partitions_item_7_is_refused_too(tmp_path):
    """``pex`` is the full-custom digital sub-case's item-7 artifact, and a
    delta over two different circuits proves nothing there either."""
    item = _item7(tmp_path, PEX_PASS_MODEL_SET_ENVELOPE, kind="digital")

    assert item["reason"] == REASON_MODEL_SET_MISMATCH


def test_a_mixed_signal_manifest_refuses_each_cited_partition(tmp_path):
    bad = _write(tmp_path, "bad.json", PEX_PASS_MODEL_SET_ENVELOPE)
    good = _write(tmp_path, "good.json", PEX_PASS_ENVELOPE)
    report = build_tier_report(
        _mixed_signal_manifest(evidence={"7.analog": bad, "7.digital": good})
    )
    by_partition = {i["partition"]: i for i in report["items"] if i["id"] == 7}

    assert (by_partition["analog"]["status"], by_partition["analog"]["reason"]) == (
        "unmet",
        REASON_MODEL_SET_MISMATCH,
    )
    assert (by_partition["digital"]["status"], by_partition["digital"]["reason"]) == (
        "met",
        None,
    )


def test_a_per_cell_list_names_the_refused_member(tmp_path):
    bad = _write(tmp_path, "bad.json", PEX_PASS_MODEL_SET_ENVELOPE)
    good = _write(tmp_path, "good.json", PEX_PASS_ENVELOPE)
    report = build_tier_report(_manifest(evidence={"7": [good, bad]}))
    item = next(i for i in report["items"] if i["id"] == 7)

    assert (item["status"], item["reason"]) == ("unmet", REASON_MODEL_SET_MISMATCH)
    assert item["detail"]["failed_citations"] == [bad]
    assert item["detail"]["hint"] == HINT_MODEL_SET_MISMATCH
    assert item["citation"] is None


# --- Ordering against the other item-7 refusals ---------------------------- #


def test_no_parasitics_outranks_the_model_set_refusal(tmp_path):
    legless = {**PEX_RUNSET_PASS_ENVELOPE, "model_mismatch": _model_mismatch()}

    assert _item7(tmp_path, legless)["reason"] == "no_parasitics"
    assert pex_leg_refusal(legless) == "no_parasitics"
    assert pex_leg_refusal(PEX_PASS_MODEL_SET_ENVELOPE) == REASON_MODEL_SET_MISMATCH
    assert pex_leg_refusal(PEX_PASS_ENVELOPE) is None


@pytest.mark.parametrize(
    ("envelope", "reason", "hint"),
    [
        (
            PEX_PASS_MODEL_SET_ENVELOPE,
            REASON_MODEL_SET_MISMATCH,
            HINT_MODEL_SET_MISMATCH,
        ),
        (PEX_PASS_ENVELOPE, REASON_DIGITAL_NOT_IN_PLACE, HINT_DIGITAL_IN_PLACE),
    ],
)
def test_model_set_outranks_the_digital_in_place_opt_in(
    tmp_path, envelope, reason, hint
):
    entry = {
        "file": _write(tmp_path, "pex.json", envelope),
        DIGITAL_IN_PLACE_OPTION: True,
    }
    report = build_tier_report(_mixed_signal_manifest(evidence={"7.analog": entry}))
    item = next(
        i for i in report["items"] if i["id"] == 7 and i["partition"] == "analog"
    )

    assert item["reason"] == reason
    assert item["detail"] == {"hint": hint}


def test_wrong_kind_outranks_the_model_set_refusal(tmp_path):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    report = build_tier_report(_manifest(evidence={"7": drc}))

    assert next(i for i in report["items"] if i["id"] == 7)["reason"] == "wrong_kind"


def test_nothing_checked_outranks_the_model_set_refusal(tmp_path):
    both = {
        **PEX_PASS_MODEL_SET_ENVELOPE,
        "corner_count": 0,
        "delta": [],
        "passed": 0,
        "coverage": {
            "testbenches": 1,
            "delta_rows": 0,
            "corners_compared": 0,
            "nothing_checked": True,
            "nothing_checked_reasons": ["no_delta_rows"],
        },
    }

    assert _item7(tmp_path, both)["reason"] == "nothing_checked"


# --- The CLI ---------------------------------------------------------------- #


def test_cli_names_the_reason_in_json_and_text(tmp_path, capsys):
    pex = _write(tmp_path, "pex.json", PEX_PASS_MODEL_SET_ENVELOPE)
    manifest = _write(tmp_path, "m.json", _manifest(evidence={"7": pex}))

    assert main(["signoff", "--manifest", manifest, "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["unmet_reason_counts"][REASON_MODEL_SET_MISMATCH] == 1
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert f"reason: {REASON_MODEL_SET_MISMATCH}" in out
    assert "[UNMET] T1 #7 Post-layout verification" in out


# --- The documentation grades as documented -------------------------------- #


def test_documented_refusal_grades_as_documented(tmp_path):
    heading = "**`model_set_mismatch` vs. all of them**"
    section = SIGNOFF_DOC.read_text(encoding="utf-8").split(heading, 1)[1]
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
    item = _item7(tmp_path, PEX_PASS_MODEL_SET_ENVELOPE)

    assert example == {
        key: item[key]
        for key in ("status", "reason", "citation", "detail")
        if key in item
    }
    table = (
        SIGNOFF_DOC.read_text(encoding="utf-8")
        .split("#### `reason` values", 1)[1]
        .split("\n## ", 1)[0]
    )
    assert f'| `"{REASON_MODEL_SET_MISMATCH}"` | yes |' in table
