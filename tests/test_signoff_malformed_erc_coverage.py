"""T1 item 11 refuses a malformed `erc_coverage` block (issue #12500).

A `klt erc` report carries two versioned blocks: `coverage` describes the
antenna checks, `erc_coverage` the connectivity checks item 11 grades. The
`malformed_coverage` gate of issue #5643 read only the first, so damage in
the second left the item `met` -- or raised before the gate was reached.
Kept apart from ``test_signoff_malformed_coverage.py`` to respect the per-file
size ratchet.
"""

from __future__ import annotations

import pytest

from klayout_tools.coverage import build_check_coverage, coverage_validation_error
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_malformed_coverage import (
    erc_connectivity_coverage_error,
    erc_work_records,
)
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_SUPPLY_SPEC,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    LVS_MISMATCH_ENVELOPE,
    _erc_coverage_block,
    _item_11,
    _manifest,
    _power_delivery_evidence,
)

_ANTENNA_CHECKED = 'antenna:["gate0","poly"]'
_TIE_CHECKED = 'erc.missing_tie:["nwell_tie"]'
#: The issue's reproduction edit: a `skipped` list trimmed by hand.
_TRIMMED = ["<entries omitted>"]
_RECORDS_MESSAGE = "work records require id and reason and disallow extra fields"


def _erc(**damage) -> dict:
    """The passing ERC report every case starts from: a valid antenna
    `coverage` block beside a valid connectivity `erc_coverage` block that
    keeps the declared tie in `checked`. `damage` replaces single fields of
    the connectivity block and nothing else."""
    connectivity = _erc_coverage_block(
        checked=[_TIE_CHECKED, 'erc.net_connectivity:["VPWR"]']
    )
    return {
        **ERC_CLEAN_ENVELOPE,
        "coverage": build_check_coverage(checked=[_ANTENNA_CHECKED]),
        "erc_coverage": {**connectivity, **damage},
    }


def _grade(
    tmp_path,
    erc: dict,
    *,
    kind: str = "analog",
    lvs: dict | None = None,
    erc_spec: dict = ERC_SUPPLY_SPEC,
) -> dict:
    parts = _power_delivery_evidence(
        tmp_path, kind=kind, erc_envelope=erc, erc_spec=erc_spec, lvs_envelope=lvs
    )
    return _item_11(build_tier_report(_manifest(kind=kind, evidence={"11": parts})))


# --------------------------------------------------------------------------- #
# The refusal, and what it names.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ["analog", "digital"])
@pytest.mark.parametrize(
    "damage,message",
    [
        ({"skipped": _TRIMMED}, f"skipped: {_RECORDS_MESSAGE}"),
        ({"skipped": 1}, "skipped: work must be an array"),
        ({"inapplicable": 1}, "inapplicable: work must be an array"),
        (None, "coverage must be an object"),
    ],
    ids=["skipped-trimmed", "skipped-int", "inapplicable-int", "null-block"],
)
def test_item_11_refuses_a_malformed_erc_coverage_block(
    tmp_path, kind, damage, message
):
    """Each edit leaves the antenna block valid and the declared tie in
    `checked`, so before #12500 the first graded `met`, as did the `null`
    block, and the two integers raised `TypeError`. `damage=None` is the
    `erc_coverage: null` report."""
    erc = _erc(**(damage or {}))
    if damage is None:
        erc["erc_coverage"] = None
    assert coverage_validation_error(erc["coverage"]) is None
    assert coverage_validation_error(erc["erc_coverage"]) == message

    item = _grade(tmp_path, erc, kind=kind)

    assert (item["status"], item["reason"]) == ("unmet", "malformed_coverage")
    assert item["citation"] is None
    evidence = item["detail"]["cited_evidence"]
    assert evidence["kind"] == "erc"
    assert evidence["file"].endswith("pd-erc.json")
    assert evidence["check_status"] == "clean"
    assert evidence["content_hash"] is not None
    # The prefix names the block; the rest is the validator's own message.
    assert item["detail"]["coverage_error"] == f"erc_coverage: {message}"


@pytest.mark.parametrize("kind", ["analog", "digital"])
@pytest.mark.parametrize("erc_coverage", [True, False], ids=["valid", "no-key"])
def test_item_11_grades_as_before_when_erc_coverage_is_valid_or_absent(
    tmp_path, kind, erc_coverage
):
    """The two controls, against the same passing evidence the refusals
    above damage: both blocks valid, and a report with no `erc_coverage` key
    at all (every report before #2179)."""
    erc = _erc()
    if not erc_coverage:
        del erc["erc_coverage"]

    item = _grade(tmp_path, erc, kind=kind)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["kind"] == "erc"
    assert item["citation"]["file"].endswith("pd-erc.json")


# --------------------------------------------------------------------------- #
# What still outranks it.
# --------------------------------------------------------------------------- #


def _antenna_block(**damage) -> dict:
    return {**build_check_coverage(checked=[_ANTENNA_CHECKED]), **damage}


@pytest.mark.parametrize("part", ["erc", "lvs"])
@pytest.mark.parametrize(
    "coverage,message",
    [
        # The issue's first row: the same edit, made in the antenna block.
        (
            _antenna_block(skipped=_TRIMMED, inapplicable=_TRIMMED),
            f"skipped: {_RECORDS_MESSAGE}",
        ),
        (_antenna_block(checked={"a": 1}), "checked: work must be an array"),
    ],
    ids=["lists-trimmed", "checked-object"],
)
@pytest.mark.parametrize("damage", [{}, {"skipped": _TRIMMED}], ids=["alone", "both"])
def test_a_malformed_coverage_block_keeps_its_refusal_and_diagnostic(
    tmp_path, part, coverage, message, damage
):
    """A malformed `coverage` block on either part is refused exactly as it
    was: the refusing part is the one named and the message carries no
    prefix, whether or not `erc_coverage` is malformed beside it."""
    erc = _erc(**damage)
    lvs = None
    if part == "erc":
        erc["coverage"] = coverage
    else:
        lvs = {**LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, "coverage": coverage}

    item = _grade(tmp_path, erc, lvs=lvs)

    assert (item["status"], item["reason"]) == ("unmet", "malformed_coverage")
    assert item["detail"]["cited_evidence"]["kind"] == part
    assert item["detail"]["coverage_error"] == message


def test_a_missing_declared_tie_outranks_the_malformed_erc_coverage_block(tmp_path):
    """The issue's third row: an object as the only entry of `checked` is
    rejected by the validator too, but the declared tie is gone from the
    list, and losing it is the more specific refusal (#6987)."""
    erc = _erc(checked=[{"id": _TIE_CHECKED}])
    assert (
        coverage_validation_error(erc["erc_coverage"])
        == "checked: work identity must be a nonempty string"
    )

    item = _grade(tmp_path, erc)

    assert (item["status"], item["reason"]) == ("unmet", "tie_coverage_incomplete")
    assert item["detail"] == {"ties_unchecked": ["nwell_tie"]}


@pytest.mark.parametrize("skipped", [_TRIMMED, 1], ids=["trimmed", "int"])
def test_a_failing_lvs_outranks_the_malformed_erc_coverage_block(tmp_path, skipped):
    item = _grade(tmp_path, _erc(skipped=skipped), lvs=LVS_MISMATCH_ENVELOPE)

    assert (item["status"], item["reason"]) == ("unmet", "lvs_did_not_pass")


# --------------------------------------------------------------------------- #
# The verdicts decided before the gate read a damaged block without raising.
# --------------------------------------------------------------------------- #

_NO_TIES_SPEC = {key: value for key, value in ERC_SUPPLY_SPEC.items() if key != "ties"}
_UNDECIDABLE = {
    "id": "erc.supply_short",
    "reason": "substrate_isolation_undecidable",
}


@pytest.mark.parametrize(
    "inapplicable",
    [
        1,
        # An unhashable reason used to raise inside the disclosed-reasons lookup.
        [{"id": "erc.missing_tie:[]", "reason": ["ties_disclosed_unexpressible"]}],
    ],
    ids=["int", "reason-list"],
)
def test_a_spec_without_ties_is_incomplete_whatever_inapplicable_holds(
    tmp_path, inapplicable
):
    """No `ties[]` means `erc.missing_tie` was never computed. A damaged
    `inapplicable` list discloses no reason for that, so the plain
    `supply_spec_incomplete` stands."""
    item = _grade(tmp_path, _erc(inapplicable=inapplicable), erc_spec=_NO_TIES_SPEC)

    assert (item["status"], item["reason"]) == ("unmet", "supply_spec_incomplete")


@pytest.mark.parametrize("missing", [1, "isolation_boxes"], ids=["int", "string"])
def test_an_undecidable_substrate_blocks_with_an_unreadable_missing_list(
    tmp_path, missing
):
    """The disclosure is what blocks (#5346). A `missing` value that is not a
    list names nothing; it neither raises nor is read as a list of characters."""
    erc = _erc(inapplicable=[{**_UNDECIDABLE, "missing": missing}])

    item = _grade(tmp_path, erc)

    assert item["reason"] == "substrate_isolation_undecidable"
    assert item["detail"] == {"power_delivery": {"substrate_isolation_missing": []}}


# --------------------------------------------------------------------------- #
# The two readers, directly.
# --------------------------------------------------------------------------- #


def test_erc_connectivity_coverage_error_is_decided_on_the_key():
    assert erc_connectivity_coverage_error(ERC_CLEAN_ENVELOPE) is None
    assert erc_connectivity_coverage_error(_erc()) is None
    assert (
        erc_connectivity_coverage_error({"erc_coverage": None})
        == "erc_coverage: coverage must be an object"
    )
    assert (
        erc_connectivity_coverage_error(_erc(known="yes"))
        == "erc_coverage: coverage.known must be a boolean"
    )


@pytest.mark.parametrize(
    "envelope",
    [
        {},
        {"erc_coverage": None},
        {"erc_coverage": [{"id": "a", "reason": "b"}]},
        {"erc_coverage": {}},
        {"erc_coverage": {"skipped": None}},
        {"erc_coverage": {"skipped": 1}},
        {"erc_coverage": {"skipped": "abc"}},
        {"erc_coverage": {"skipped": {"id": "a", "reason": "b"}}},
    ],
)
def test_erc_work_records_reads_nothing_from_an_unreadable_list(envelope):
    assert erc_work_records(envelope, "skipped") == []


def test_erc_work_records_keeps_the_object_entries_of_the_named_list():
    record = {"id": _TIE_CHECKED, "reason": "degenerate_tap_selection"}
    other = {"id": "erc.supply_short", "reason": "no_supply_pair"}
    envelope = _erc(skipped=["text", 1, None, record], inapplicable=[other])

    assert erc_work_records(envelope, "skipped") == [record]
    assert erc_work_records(envelope, "inapplicable") == [other]
