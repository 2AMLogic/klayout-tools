"""What `require_digital_in_place` binds since issue #10301: the digital cell
the manifest names (`digital_in_place_cell`), a `mixed-signal` block, and a
quoted switching card that changes value inside the run. The opt-in itself is
`tests/test_signoff_digital_in_place.py`; the card set is
`tests/test_signoff_digital_in_place_cards.py`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_pex_disclosure import (
    DIGITAL_IN_PLACE_CELL_OPTION,
    HINT_DIGITAL_IN_PLACE,
    REASON_DIGITAL_NOT_IN_PLACE,
    digital_in_place_block,
    digital_in_place_refusal,
)
from test_signoff import PEX_PASS_ENVELOPE, _manifest, _write
from test_signoff_digital_in_place import (
    _BLOCK,
    _COUPLED,
    _OPTION,
    _edited,
    _item7,
    _mixed,
    _stimulus,
)

SIGNOFF_DOC = Path(__file__).parent.parent / "docs" / "cli" / "signoff.md"

_CELL = {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: "INV"}
_CARD = _BLOCK["stimulus"]["cards"][0]


def _declaring(cell):
    return {**_COUPLED, "digital_in_place": _edited(cell=cell)}


# --- The manifest names the digital cell it expects ------------------------- #


def test_a_report_declaring_the_named_cell_is_met(tmp_path):
    item = _item7(tmp_path, _COUPLED, _CELL)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["digital_in_place"]["cell"] == "INV"
    assert "detail" not in item


def test_a_report_declaring_another_cell_is_digital_not_in_place(tmp_path):
    """AC 1: `klt pex --digital-in-place ANALOG_R` is a well-formed coupled
    report -- of the wrong cell."""
    item = _item7(tmp_path, _declaring("ANALOG_R"), _CELL)

    assert (item["status"], item["reason"]) == ("unmet", REASON_DIGITAL_NOT_IN_PLACE)
    assert item["citation"] is None
    assert item["detail"]["expected_cell"] == "INV"
    assert item["detail"]["reported_cell"] == "ANALOG_R"
    assert "--digital-in-place INV" in item["detail"]["hint"]


def test_the_cell_name_is_compared_exactly(tmp_path):
    assert _item7(tmp_path, _declaring("inv"), _CELL)["reason"] == (
        REASON_DIGITAL_NOT_IN_PLACE
    )
    padded = {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: " INV "}
    assert _item7(tmp_path, _COUPLED, padded)["status"] == "met"


def test_without_a_named_cell_any_declared_cell_grades_as_before(tmp_path):
    """Naming the cell is optional: `true` alone keeps its #10244 verdict."""
    item = _item7(tmp_path, _declaring("ANALOG_R"), _OPTION)

    assert (item["status"], item["reason"]) == ("met", None)


def test_a_report_with_no_block_keeps_the_plain_hint(tmp_path):
    item = _item7(tmp_path, PEX_PASS_ENVELOPE, _CELL)

    assert item["reason"] == REASON_DIGITAL_NOT_IN_PLACE
    assert item["detail"] == {"hint": HINT_DIGITAL_IN_PLACE}


def test_a_per_cell_list_names_the_member_declaring_another_cell(tmp_path):
    right = _write(tmp_path, "right.json", _COUPLED)
    wrong = _write(tmp_path, "wrong.json", _declaring("ANALOG_R"))
    report = build_tier_report(
        _mixed([{"file": right, **_CELL}, {"file": wrong, **_CELL}])
    )
    item = next(i for i in report["items"] if i["id"] == 7)

    assert item["reason"] == REASON_DIGITAL_NOT_IN_PLACE
    assert item["detail"]["failed_citations"] == [wrong]


@pytest.mark.parametrize(
    "entry",
    [
        {DIGITAL_IN_PLACE_CELL_OPTION: "INV"},
        {"require_digital_in_place": False, DIGITAL_IN_PLACE_CELL_OPTION: "INV"},
        {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: ""},
        {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: "  "},
        {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: None},
        {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: True},
        {**_OPTION, DIGITAL_IN_PLACE_CELL_OPTION: ["INV"]},
    ],
)
def test_a_malformed_cell_name_is_invalid_evidence(tmp_path, entry):
    """The name qualifies the opt-in, so it never fails open: without the
    opt-in beside it, or as anything but a non-blank string, the entry is
    malformed rather than read as "no cell named"."""
    item = _item7(tmp_path, _COUPLED, entry)

    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")


def test_refusal_reads_the_named_cell_off_the_spec():
    spec = {"require_digital_in_place": True, "digital_in_place_cell": "INV"}

    assert digital_in_place_refusal(spec, _COUPLED) is None
    assert digital_in_place_refusal(spec, _declaring("OTHER")) == (
        REASON_DIGITAL_NOT_IN_PLACE
    )


# --- The opt-in is a mixed-signal claim ------------------------------------- #


@pytest.mark.parametrize("kind", ["analog", "digital"])
@pytest.mark.parametrize("key", ["7", "7.{kind}"])
@pytest.mark.parametrize("envelope", [_COUPLED, PEX_PASS_ENVELOPE])
@pytest.mark.parametrize("listed", [False, True])
def test_opt_in_on_a_block_with_no_partitions_is_invalid_evidence(
    tmp_path, kind, key, envelope, listed
):
    """AC 3: a block that is not `mixed-signal` has no digital partition to
    be in place, so the entry is malformed whatever the report says."""
    pex = _write(tmp_path, "pex.json", envelope)
    entry = {"file": pex, **_OPTION}
    evidence = {key.format(kind=kind): [entry] if listed else entry}
    report = build_tier_report(_manifest(kind=kind, evidence=evidence))
    item = next(i for i in report["items"] if i["id"] == 7)

    assert (item["status"], item["reason"]) == ("unmet", "invalid_evidence")
    assert item["citation"] is None
    assert "'require_digital_in_place'" in item["detail"]["problem"]
    assert "mixed-signal" in item["detail"]["problem"]


@pytest.mark.parametrize("entry", [{}, {"require_digital_in_place": False}])
def test_an_entry_without_the_opt_in_is_untouched_on_any_kind(tmp_path, entry):
    pex = _write(tmp_path, "pex.json", PEX_PASS_ENVELOPE)
    report = build_tier_report(_manifest(evidence={"7": {"file": pex, **entry}}))
    item = next(i for i in report["items"] if i["id"] == 7)

    assert (item["status"], item["reason"]) == ("met", None)


# --- A quoted card has to switch inside the run ----------------------------- #


def _with_card(**changes):
    stimulus = _stimulus(cards=[{**_CARD, **changes}])
    return {**_COUPLED, "digital_in_place": _edited(stimulus=stimulus)}


@pytest.mark.parametrize(
    "changes",
    [
        {"card": "Vsw A 0 PULSE(0 0 2n 0.5n 0.5n 40n 80n)"},
        {"card": "Vsw A 0 PULSE(1.8 1.8 2n 0.5n 0.5n 40n 80n)"},
        {"card": "Vsw A 0 PWL(0 0 100n 0)"},
        {"card": "Vsw A 0 PULSE(0 1.8 900n 0.5n 0.5n 40n 80n)", "tran_stop_s": 2e-07},
        {"card": "Vsw A 0 PULSE(0 1.8 200n)", "tran_stop_s": 2e-07},
        {"card": "Vsw A 0 PWL(0 0 250n 0 251n 1.8)", "tran_stop_s": 2e-07},
    ],
)
def test_a_static_card_is_digital_not_in_place(tmp_path, changes):
    """The level checks reach every report, committed or not; the delay
    check reaches the ones that carry the stop time they were run with."""
    item = _item7(tmp_path, _with_card(**changes), _OPTION)

    assert (item["status"], item["reason"]) == ("unmet", REASON_DIGITAL_NOT_IN_PLACE)


@pytest.mark.parametrize(
    "changes",
    [
        {"tran_stop_s": 2e-07},
        {"tran_stop_s": None},
        # A report written before #10301 carries no stop time: its delay
        # cannot be re-checked here, and it grades as it did.
        {"card": "Vsw A 0 PULSE(0 1.8 900n 0.5n 0.5n 40n 80n)"},
        {"card": "Vsw A 0 PULSE(0 1.8 900n)", "tran_stop_s": None},
        {"card": "Vsw A 0 PULSE(0 {vdd} {delay})", "tran_stop_s": 2e-07},
    ],
)
def test_a_card_that_is_not_provably_static_is_met(tmp_path, changes):
    assert _item7(tmp_path, _with_card(**changes), _OPTION)["status"] == "met"


@pytest.mark.parametrize("stop", ["200n", True, 0, -2e-07, [2e-07]])
def test_a_stop_time_klt_pex_could_not_have_written_is_unmet(tmp_path, stop):
    item = _item7(tmp_path, _with_card(tran_stop_s=stop), _OPTION)

    assert item["reason"] == REASON_DIGITAL_NOT_IN_PLACE


def test_an_overflowing_stop_time_is_no_statement_either():
    """`1e999` is valid JSON that Python reads as `inf`; a file spelling the
    constant itself is refused earlier, as `unreadable_evidence`."""
    assert digital_in_place_block(_with_card(tran_stop_s=float("inf"))) is None
    assert digital_in_place_block(_with_card(tran_stop_s=2e-07)) is not None


# --- The documentation grades as documented --------------------------------- #


def test_documented_cell_name_grades_as_documented(tmp_path, monkeypatch):
    heading = "#### Item 7: a coupled run grades the digital-in-place claim"
    section = SIGNOFF_DOC.read_text(encoding="utf-8").split(heading, 1)[1]
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
    entry = example["evidence"]["7.analog"]

    assert entry["require_digital_in_place"] is True
    assert entry[DIGITAL_IN_PLACE_CELL_OPTION] == "INV"
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pex").mkdir()
    (tmp_path / "pex" / "mixed.json").write_text(json.dumps(_declaring("ANALOG_R")))
    item = next(
        i
        for i in build_tier_report(example)["items"]
        if i["id"] == 7 and i["partition"] == "analog"
    )
    assert (item["status"], item["reason"]) == ("unmet", REASON_DIGITAL_NOT_IN_PLACE)
