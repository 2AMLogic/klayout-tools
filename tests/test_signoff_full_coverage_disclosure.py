"""Issue #10182: the manifest's opt-in ``require_full_coverage_disclosure``,
the five-field widening of the ``require_coverage_disclosure`` ratchet.

The three-field ratchet (``test_signoff_coverage_disclosure.py``) could not
declare a `klt drc` report's ``unmodeled_rules`` or ``approximated_rules``,
so a claim that said nothing about a non-empty one graded ``met``. These
cover the second key: that it implies the first, what it compares, and that
nothing changes without it.
"""

from __future__ import annotations

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import (
    build_fleet_report,
    build_tier_report,
    check_tier_report,
)
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    DRC_VIOLATIONS_ENVELOPE,
)
from test_signoff_coverage_disclosure import (
    _GAPS,
    _declared,
    _item3,
    _manifest,
    _write,
)

#: Two checked rules that declare approximations, one under two classes --
#: the ``{rule, class, description}`` shape `klt drc` emits one entry per
#: approximation for, so the report states three entries for two rules.
_RULE_TWO_CLASSES = "comp.tap_distance.nwell.lv.1"
_RULE_ONE_CLASS = "comp.tap_distance.psub.lv.1"
_APPROXIMATED = [
    {
        "rule": _RULE_TWO_CLASSES,
        "class": "whole_polygon_selection",
        "description": "the well domain is taken as a whole polygon",
    },
    {
        "rule": _RULE_TWO_CLASSES,
        "class": "non_complement_voltage_selection",
        "description": "complement voltages are not selected",
    },
    {
        "rule": _RULE_ONE_CLASS,
        "class": "whole_polygon_selection",
        "description": "the substrate is taken as a whole polygon",
    },
]
_UNMODELED = ["ct.4", "li.5"]

#: The report the issue was filed against: `status: "clean"`, every
#: three-field gap stated, and two more statements a `clean` must not be
#: read as covering -- foundry rule ids the deck does not transcribe, and
#: checked rules whose result is an approximation.
DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE = {
    **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
    "coverage": {
        **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE["coverage"],
        "unmodeled_rules": [*_UNMODELED],
        "approximated_rules": [*_APPROXIMATED],
    },
}

#: The two fields declared as the ratchet reads them: strings, an
#: approximated rule named once by rule id.
_FIDELITY = {
    "unmodeled_rules": [*_UNMODELED],
    "approximated_rules": [_RULE_TWO_CLASSES, _RULE_ONE_CLASS],
}
_FULL = {"require_full_coverage_disclosure": True}
_FULL_DECLARED = {**_declared(**_GAPS), **_FIDELITY}


def test_base_ratchet_leaves_a_report_stating_both_fields_as_it_did(tmp_path):
    """AC: nothing changes without the opt-in. Under `require_coverage_disclosure`
    alone a report stating both fields still grades `met` on a three-field
    declaration, with a three-field `citation.coverage`."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    item = _item3(
        {"file": drc, "coverage_disclosed": _declared(**_GAPS)},
        require_coverage_disclosure=True,
    )

    assert item["status"] == "met"
    assert item["citation"]["coverage"] == _GAPS


def test_full_ratchet_absent_false_or_null_renders_byte_identically(tmp_path):
    """Off by default -- and with the ratchet off a declaration naming the
    new fields is not even read as malformed."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    evidence = {"3": {"file": drc, "coverage_disclosed": _FULL_DECLARED}}

    absent = build_tier_report(_manifest(evidence=evidence))
    for value in (False, None):
        explicit = build_tier_report(
            _manifest(evidence=evidence, require_full_coverage_disclosure=value)
        )
        assert explicit == absent


def test_full_ratchet_implies_the_base_ratchet(tmp_path):
    """The combination: the full key alone turns the ratchet on for all
    five fields, so a three-field declaration is now refused on the two it
    says nothing about; and the base key alone still refuses a declaration
    naming the new fields, with the three-key message -- the issue's
    observed `invalid_evidence`, unchanged."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    three_only = {"file": drc, "coverage_disclosed": _declared(**_GAPS)}

    full = _item3(three_only, **_FULL)

    assert full["status"] == "unmet"
    assert full["reason"] == "coverage_undisclosed"
    assert set(full["detail"]["coverage_undisclosed"]) == set(_FIDELITY)

    base = _item3(
        {**three_only, "coverage_disclosed": _FULL_DECLARED},
        require_coverage_disclosure=True,
    )

    assert base["status"] == "unmet"
    assert base["reason"] == "invalid_evidence"
    assert "approximated_rules" not in base["detail"]["problem"]


def test_full_ratchet_matching_declaration_is_met_with_a_five_field_citation(
    tmp_path,
):
    """A rule with two approximation classes is declared once, by rule id;
    the citation quotes the report verbatim, classes and all."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    item = _item3({"file": drc, "coverage_disclosed": _FULL_DECLARED}, **_FULL)

    assert item["status"] == "met"
    assert item["reason"] is None
    assert "detail" not in item
    coverage = item["citation"]["coverage"]
    assert set(coverage) == {*_GAPS, *_FIDELITY}
    assert coverage["unmodeled_rules"] == _UNMODELED
    assert coverage["approximated_rules"] == _APPROXIMATED


def test_full_ratchet_names_both_undeclared_fields_one_entry_per_rule(tmp_path):
    """The reported case: non-empty in the report, absent from the
    declaration, so every entry is `missing` -- and a rule that declares
    two approximation classes is one missing entry."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    item = _item3({"file": drc, "coverage_disclosed": _declared(**_GAPS)}, **_FULL)

    assert item["status"] == "unmet"
    assert item["reason"] == "coverage_undisclosed"
    assert item["citation"] is None
    assert item["detail"]["coverage_undisclosed"] == {
        "unmodeled_rules": {"missing": sorted(_UNMODELED), "extra": []},
        "approximated_rules": {
            "missing": sorted([_RULE_TWO_CLASSES, _RULE_ONE_CLASS]),
            "extra": [],
        },
    }
    assert item["detail"]["cited_evidence"]["coverage"]["approximated_rules"] == (
        _APPROXIMATED
    )


def test_full_ratchet_names_claimed_entries_the_report_no_longer_states(tmp_path):
    """Set equality, like the three fields: deck drift is a false claim too."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    drifted = {
        **_declared(**_GAPS),
        "unmodeled_rules": ["ct.4", "met.9"],
        "approximated_rules": ["poly.space.2", _RULE_TWO_CLASSES],
    }

    item = _item3({"file": drc, "coverage_disclosed": drifted}, **_FULL)

    assert item["reason"] == "coverage_undisclosed"
    assert item["detail"]["coverage_undisclosed"] == {
        "unmodeled_rules": {"missing": ["li.5"], "extra": ["met.9"]},
        "approximated_rules": {"missing": [_RULE_ONE_CLASS], "extra": ["poly.space.2"]},
    }


def test_full_ratchet_reads_an_absent_or_empty_field_as_the_empty_set(tmp_path):
    """`klt drc` omits `approximated_rules` when no checked rule declares
    an approximation, and a deck may transcribe every rule: nothing has to
    be declared for either."""
    coverage = {
        **DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE["coverage"],
        "unmodeled_rules": [],
    }
    del coverage["approximated_rules"]
    drc = _write(tmp_path, "drc.json", {**DRC_CLEAN_ENVELOPE, "coverage": coverage})

    item = _item3({"file": drc, "coverage_disclosed": _declared(**_GAPS)}, **_FULL)

    assert item["status"] == "met"
    assert item["citation"]["coverage"]["unmodeled_rules"] == []
    assert item["citation"]["coverage"]["approximated_rules"] == []
    plain = _write(tmp_path, "plain.json", DRC_CLEAN_ENVELOPE)
    assert _item3(plain, **_FULL)["status"] == "met"


def test_full_ratchet_never_drops_an_unreadable_approximation_entry(tmp_path):
    """A hand-edited report entry carrying no rule id compares as its
    verbatim text -- refused, never silently skipped, never raised."""
    envelope = {
        **DRC_CLEAN_WITH_COVERAGE_GAPS_ENVELOPE,
        "coverage": {**_GAPS, "approximated_rules": ["oops"]},
    }
    drc = _write(tmp_path, "drc.json", envelope)

    item = _item3({"file": drc, "coverage_disclosed": _FULL_DECLARED}, **_FULL)

    assert item["reason"] == "coverage_undisclosed"
    assert item["detail"]["coverage_undisclosed"]["approximated_rules"] == {
        "missing": ["oops"],
        "extra": _FIDELITY["approximated_rules"],
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"unmodeled_rules": "ct.4"},
        {"approximated_rules": [_RULE_TWO_CLASSES, 1]},
        {"approximated_rules": [_APPROXIMATED[0]]},
        {"unknown_field": ["x"]},
    ],
)
def test_full_ratchet_refuses_a_malformed_declaration_of_either_field(tmp_path, bad):
    """Either new field is a list of strings like the other three -- an
    object-shaped `approximated_rules` entry is refused, pinning the
    by-rule-id declaration -- and the message names the five keys."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    item = _item3(
        {"file": drc, "coverage_disclosed": {**_FULL_DECLARED, **bad}}, **_FULL
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"
    assert item["detail"]["problem"] == (
        "'coverage_disclosed' must be an object whose keys are "
        "layers_in_stream_without_rules, rules_skipped, deck_scope, "
        "unmodeled_rules or approximated_rules and whose values are lists "
        "of strings"
    )


@pytest.mark.parametrize("value", ["true", 1, 0, {}, []])
def test_non_boolean_full_ratchet_degrades_only_item_3(tmp_path, value):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    def report(**overrides):
        return build_tier_report(_manifest(evidence={"3": drc}, **overrides))

    bad = report(**{"require_full_coverage_disclosure": value})

    item = next(i for i in bad["items"] if i["id"] == 3)
    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"
    assert item["detail"]["problem"] == (
        "'require_full_coverage_disclosure' must be a boolean"
    )
    baseline = report()
    assert [i for i in bad["items"] if i["id"] != 3] == [
        i for i in baseline["items"] if i["id"] != 3
    ]


def test_non_boolean_full_ratchet_degrades_with_no_item_3_evidence(tmp_path):
    item = _item3(None, **{"require_full_coverage_disclosure": "true"})

    assert item["status"] == "unmet"
    assert item["reason"] == "invalid_evidence"
    assert item["detail"]["problem"] == (
        "'require_full_coverage_disclosure' must be a boolean"
    )


def test_two_malformed_ratchet_keys_name_the_base_key_first(tmp_path):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    item = _item3(
        drc, require_coverage_disclosure="yes", require_full_coverage_disclosure=1
    )

    assert item["reason"] == "invalid_evidence"
    assert (
        item["detail"]["problem"] == "'require_coverage_disclosure' must be a boolean"
    )


def test_full_ratchet_leaves_a_failing_envelope_reason_untouched(tmp_path):
    """The ratchet only narrows what already passes."""
    drc = _write(
        tmp_path,
        "drc.json",
        {
            **DRC_VIOLATIONS_ENVELOPE,
            "coverage": DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE["coverage"],
        },
    )

    item = _item3(drc, **_FULL)

    assert item["status"] == "unmet"
    assert item["reason"] == "check_failed"


def test_full_ratchet_report_list_member_refusal_names_the_citation(tmp_path):
    disclosed = _write(tmp_path, "a.json", DRC_CLEAN_ENVELOPE)
    hidden = _write(tmp_path, "b.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)

    item = _item3(
        [
            {
                "file": disclosed,
                "coverage_disclosed": _declared(**{k: [] for k in _GAPS}),
            },
            {"file": hidden, "coverage_disclosed": _declared(**_GAPS)},
        ],
        **_FULL,
    )

    assert item["status"] == "unmet"
    assert item["reason"] == "coverage_undisclosed"
    assert item["detail"]["failed_citations"] == [hidden]
    assert item["detail"]["coverage_undisclosed"]["unmodeled_rules"]["missing"] == (
        sorted(_UNMODELED)
    )


def test_check_reproduces_a_report_from_the_same_full_ratcheted_manifest(
    tmp_path, capsys
):
    """The verdict is a function of the manifest alone, so a report
    committed under the full ratchet re-checks `match`."""
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    manifest = _manifest(
        evidence={"3": {"file": drc, "coverage_disclosed": _FULL_DECLARED}}, **_FULL
    )
    manifest_path = _write(tmp_path, "manifest.json", manifest)
    committed = _write(tmp_path, "committed.json", build_tier_report(manifest))

    result = check_tier_report(committed, manifest)
    assert result["status"] == "match"

    exit_code = main(["signoff", "--manifest", manifest_path, "--check", committed])
    assert exit_code == 0
    assert "status: match" in capsys.readouterr().out


def test_text_names_the_extra_fields_under_the_full_ratchet(tmp_path, capsys):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    manifest_path = _write(
        tmp_path, "manifest.json", _manifest(evidence={"3": drc}, **_FULL)
    )

    main(["signoff", "--manifest", manifest_path, "--format", "text"])

    lines = [line.strip() for line in capsys.readouterr().out.splitlines()]
    coverage = next(line for line in lines if line.startswith("coverage:"))
    assert "unmodeled_rules=2 (ct.4, li.5)" in coverage
    assert (
        "approximated_rules=2 (comp.tap_distance.nwell.lv.1, "
        "comp.tap_distance.psub.lv.1)" in coverage
    )
    undisclosed = next(
        line for line in lines if line.startswith("coverage undisclosed:")
    )
    assert "unmodeled_rules: missing ct.4, li.5" in undisclosed
    assert (
        "approximated_rules: missing comp.tap_distance.nwell.lv.1, "
        "comp.tap_distance.psub.lv.1" in undisclosed
    )


def test_fleet_rollup_carries_the_extra_fields_only_under_the_full_ratchet(
    tmp_path,
):
    drc = _write(tmp_path, "drc.json", DRC_CLEAN_WITH_RULE_FIDELITY_GAPS_ENVELOPE)
    declared = {"file": drc, "coverage_disclosed": _FULL_DECLARED}

    def row(**overrides):
        result = build_fleet_report(
            {"blocks": [_manifest(evidence={"3": declared}, **overrides)]}
        )
        return result["blocks"][0]["drc_coverage"][0]

    assert set(row()) == {"item", "partition", *_GAPS}
    full = row(**_FULL)
    assert set(full) == {"item", "partition", *_GAPS, *_FIDELITY}
    assert full["approximated_rules"] == _APPROXIMATED
