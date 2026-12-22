"""Issue #10243: a reported DRC coverage field that is not a list.

``drc_coverage_disclosure`` normalises a present, non-list ``coverage``
field to ``[]``, so under ``require_coverage_disclosure`` a claim that
declared nothing graded item 3 ``met`` against evidence that could not be
read as written. The ratchet now refuses it as ``malformed_coverage_field``.

Kept out of ``test_signoff_coverage_disclosure.py`` (file-size ratchet);
reuses its fixtures.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report, check_tier_report
from klayout_tools.signoff_coverage_ratchet import (
    COVERAGE_FIELDS,
    EXTENDED_COVERAGE_FIELDS,
    FULL_COVERAGE_FIELDS,
    malformed_coverage_fields,
)
from test_signoff import DRC_CLEAN_ENVELOPE, LVS_MATCH_ENVELOPE
from test_signoff_coverage_disclosure import _declared, _item3, _manifest, _write

#: A string, an object, an int and an explicit `null`: every shape but a list.
_NOT_A_LIST = ["met5.4", {"CO.6a": 1}, 7, None]
_MALFORMED = {"reason": "malformed_coverage_field"}


def _malformed_envelope(field: str, value) -> dict:
    """A clean report whose ``field`` is present but not a list. Every other
    disclosed field is an empty list, so nothing but ``field`` can refuse."""
    coverage = {**DRC_CLEAN_ENVELOPE["coverage"], "deck_scope": [], field: value}
    return {**DRC_CLEAN_ENVELOPE, "coverage": coverage}


def test_malformed_coverage_fields_names_present_non_list_keys():
    def named(block, fields=COVERAGE_FIELDS):
        return malformed_coverage_fields({"coverage": block}, fields)

    assert named({"rules_skipped": "met5.4", "deck_scope": []}) == ["rules_skipped"]
    assert named({"deck_scope": None}) == ["deck_scope"]
    assert named({"deck_layers": "65/20"}) == []
    assert named("not-a-block") == []
    assert malformed_coverage_fields(None, COVERAGE_FIELDS) == []
    # Only the fields the active ratchet compares are named (#10283).
    extended = {"unmodeled_rules": "CO.6a", "approximated_rules": 7}
    assert named(extended) == []
    assert named(extended, FULL_COVERAGE_FIELDS) == list(EXTENDED_COVERAGE_FIELDS)


@pytest.mark.parametrize("field", COVERAGE_FIELDS)
@pytest.mark.parametrize("value", _NOT_A_LIST)
def test_malformed_reported_field_is_refused_whatever_the_declaration(
    tmp_path, field, value
):
    """AC: present but not a list -- string, object, int or `null` -- grades
    `malformed_coverage_field` naming the field, whether the claim declares
    nothing, only the readable fields, or entries for the unreadable one."""
    drc = _write(tmp_path, "drc.json", _malformed_envelope(field, value))
    readable = {name: [] for name in COVERAGE_FIELDS if name != field}

    for entry in (
        {"file": drc},
        {"file": drc, "coverage_disclosed": readable},
        {"file": drc, "coverage_disclosed": {**readable, field: ["met5.4"]}},
    ):
        item = _item3(entry, require_coverage_disclosure=True)

        assert item["status"] == "unmet"
        assert item["reason"] == "coverage_undisclosed"
        assert item["citation"] is None
        assert item["detail"]["coverage_undisclosed"] == {
            **_MALFORMED,
            "fields": [field],
        }
        # The echoed citation is the ordinary, normalised one -- nothing more.
        assert item["detail"]["cited_evidence"]["file"] == drc
        assert item["detail"]["cited_evidence"]["coverage"][field] == []


@pytest.mark.parametrize("field", FULL_COVERAGE_FIELDS)
@pytest.mark.parametrize("value", _NOT_A_LIST)
def test_full_ratchet_refuses_every_compared_field_that_is_not_a_list(
    tmp_path, field, value
):
    """#10283: `require_full_coverage_disclosure` compares five fields, so all
    five are refused when present but not a list -- the two extra ones
    included -- whatever the declaration says."""
    drc = _write(tmp_path, "drc.json", _malformed_envelope(field, value))
    readable = {name: [] for name in FULL_COVERAGE_FIELDS if name != field}

    for entry in (
        {"file": drc},
        {"file": drc, "coverage_disclosed": readable},
        {"file": drc, "coverage_disclosed": {**readable, field: ["CO.6a"]}},
    ):
        item = _item3(entry, require_full_coverage_disclosure=True)

        assert item["status"] == "unmet"
        assert item["reason"] == "coverage_undisclosed"
        assert item["detail"]["coverage_undisclosed"] == {
            **_MALFORMED,
            "fields": [field],
        }
        assert item["detail"]["cited_evidence"]["coverage"][field] == []


@pytest.mark.parametrize("field", EXTENDED_COVERAGE_FIELDS)
@pytest.mark.parametrize("value", _NOT_A_LIST)
def test_three_field_ratchet_ignores_the_two_extended_fields(tmp_path, field, value):
    """`require_coverage_disclosure` alone does not compare them, so a
    malformed one grades as it did before."""
    drc = _write(tmp_path, "drc.json", _malformed_envelope(field, value))

    item = _item3({"file": drc}, require_coverage_disclosure=True)

    assert item["status"] == "met"
    assert "detail" not in item


def test_text_names_every_malformed_field_under_the_cite_line(tmp_path, capsys):
    envelope = _malformed_envelope("rules_skipped", "met5.4")
    envelope["coverage"]["deck_scope"] = None
    drc = _write(tmp_path, "drc.json", envelope)
    manifest_path = _write(
        tmp_path,
        "manifest.json",
        _manifest(evidence={"3": drc}, require_coverage_disclosure=True),
    )

    main(["signoff", "--manifest", manifest_path, "--format", "text"])

    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    cite = next(i for i, line in enumerate(lines) if line.startswith("cite:"))
    undisclosed = next(
        i for i, line in enumerate(lines) if line.startswith("coverage undisclosed:")
    )
    assert cite < undisclosed
    assert lines[undisclosed] == (
        "coverage undisclosed: cited evidence reports coverage fields that "
        "are not lists: rules_skipped, deck_scope"
    )


@pytest.mark.parametrize("value", _NOT_A_LIST)
def test_ratchet_off_output_is_unchanged_by_a_malformed_field(tmp_path, value):
    """AC: with the ratchet off the JSON is the one the normalised `[]`
    always produced -- equal to a report over a well-formed empty field, for
    an absent, `false` and `null` key alike."""
    path = str(tmp_path / "drc.json")

    def report(envelope, **overrides) -> str:
        _write(tmp_path, "drc.json", envelope)
        return json.dumps(
            build_tier_report(_manifest(evidence={"3": path}, **overrides)),
            sort_keys=True,
        )

    baseline = report(_malformed_envelope("rules_skipped", []))
    item = next(i for i in json.loads(baseline)["items"] if i["id"] == 3)
    assert item["status"] == "met"
    assert item["citation"]["coverage"]["rules_skipped"] == []

    for overrides in (
        {},
        {"require_coverage_disclosure": False},
        {"require_coverage_disclosure": None},
    ):
        malformed = _malformed_envelope("rules_skipped", value)
        assert report(malformed, **overrides) == baseline


def test_absent_reported_field_still_compares_as_the_empty_set(tmp_path):
    """AC (#10182 unchanged): a field absent from a present `coverage` block
    is not the malformed case -- only a present, non-list key is."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_ENVELOPE)
    assert "deck_scope" not in DRC_CLEAN_ENVELOPE["coverage"]
    declared = _declared(layers_in_stream_without_rules=[], rules_skipped=[])

    item = _item3(
        {"file": drc, "coverage_disclosed": declared},
        require_coverage_disclosure=True,
    )

    assert item["status"] == "met"
    assert "detail" not in item


def test_non_drc_citation_is_untouched_by_a_malformed_coverage_block(tmp_path):
    """The ratchet is item 3's: an `lvs` report carrying the same malformed
    block grades item 4 exactly as it does with the ratchet off."""
    lvs = _write(
        tmp_path, "lvs.json", {**LVS_MATCH_ENVELOPE, "coverage": {"rules_skipped": "x"}}
    )

    on = build_tier_report(
        _manifest(evidence={"4": lvs}, require_coverage_disclosure=True)
    )

    item = next(i for i in on["items"] if i["id"] == 4)
    assert item["status"] == "met"
    assert "coverage_undisclosed" not in (item.get("detail") or {})
    assert on == build_tier_report(_manifest(evidence={"4": lvs}))


def test_report_list_member_with_a_malformed_field_names_the_citation(tmp_path):
    """Item 3's per-cell report list is gated per member (#5031); the member
    carrying the malformed field is the one named."""
    good = _write(tmp_path, "a.json", DRC_CLEAN_ENVELOPE)
    bad = _write(tmp_path, "b.json", _malformed_envelope("deck_scope", 7))

    item = _item3([{"file": good}, {"file": bad}], require_coverage_disclosure=True)

    assert item["status"] == "unmet"
    assert item["reason"] == "coverage_undisclosed"
    assert item["detail"]["failed_citations"] == [bad]
    assert item["detail"]["coverage_undisclosed"] == {
        **_MALFORMED,
        "fields": ["deck_scope"],
    }
    assert item["detail"]["cited_evidence"]["file"] == bad


def test_malformed_declaration_outranks_a_malformed_reported_field(tmp_path):
    """The manifest's own unreadable key is still named first, as before."""
    drc = _write(tmp_path, "drc.json", _malformed_envelope("rules_skipped", "met5.4"))

    item = _item3(
        {"file": drc, "coverage_disclosed": ["not-an-object"]},
        require_coverage_disclosure=True,
    )

    assert item["reason"] == "invalid_evidence"


def test_check_reproduces_a_report_over_a_malformed_field(tmp_path):
    """The refusal is a function of the manifest and the report alone: a
    committed report re-grades to `status: match` under `--check`."""
    drc = _write(tmp_path, "drc.json", _malformed_envelope("rules_skipped", "met5.4"))
    manifest = _manifest(evidence={"3": drc}, require_coverage_disclosure=True)
    manifest_path = _write(tmp_path, "manifest.json", manifest)
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))

    assert check_tier_report(committed, manifest)["status"] == "match"
    assert main(["signoff", "--manifest", manifest_path, "--check", committed]) == 0
