"""Curated citations and disclosures for native findings outside the mapping."""

from copy import deepcopy
from dataclasses import replace

import pytest

import klayout_tools.drc_crosscheck as cc
from klayout_tools import decks
from klayout_tools.cli.drc_text import _print_crosscheck_text
from klayout_tools.drc import CODE_KLAYOUT_UNAVAILABLE, DrcError
from test_drc_crosscheck import _report, _run, _violation


def test_unmapped_fired_categories_and_existing_verdict(monkeypatch, capsys):
    curated = _report(
        engine="curated",
        checked=["comp.enclosing.contact.1"],
        violations=[_violation("comp.enclosing.contact.1")],
    )
    curated["deck"] = "gf180mcu"
    curated["coverage"]["unmodeled_rules"] = ["PL.1_MV"]
    native = _report(
        engine="native",
        checked=["CO.4"],
        categories=["CO.4", "M1.1", "MT.99", "PL.1_MV", "ZERO"],
        violations=[_violation("CO.4")],
    )
    # Only one marker is materialized. Report totals include all findings.
    native["violation_count"] = 9
    native["rule_counts"] = {"MT.99": 2, "PL.1_MV": 1, "M1.1": 5, "CO.4": 1, "ZERO": 0}
    original_reports = deepcopy({"curated": curated, "native": native})
    result = _run(monkeypatch, curated, native, mapping=None, deck="gf180mcu")

    assert result["comparison"]["native_fired"] == [
        {
            "id": "M1.1",
            "markers": 5,
            "curated": "transcribed",
            "curated_rules": [{"rule": "metal1.width.1", "checked": False}],
        },
        {"id": "MT.99", "markers": 2, "curated": "undisclosed"},
        {"id": "PL.1_MV", "markers": 1, "curated": "unmodeled"},
    ]
    comparison = result["comparison"]
    assert comparison["state"] == "not_comparable"
    assert comparison["reason"] == "unmapped_rules_ran"
    assert comparison["groups"] == [
        {
            "id": "contact.enclosure",
            "curated_rules": ["comp.enclosing.contact.1"],
            "native_categories": ["CO.4"],
            "curated_markers": 1,
            "native_markers": 1,
            "state": "agree_violations",
        }
    ]
    assert comparison["unmapped"] == {
        "curated": [],
        "native": ["M1.1", "MT.99", "PL.1_MV", "ZERO"],
    }
    assert result["reports"] == original_reports
    assert result["schema_version"] == 2
    assert result["status"] == "violations"
    assert cc.crosscheck_exit_code(result) == 3
    _print_crosscheck_text(result)
    assert [
        line for line in capsys.readouterr().out.splitlines() if "markers=" in line
    ] == [
        "  M1.1: markers=5 curated=transcribed",
        "  MT.99: markers=2 curated=undisclosed",
        "  PL.1_MV: markers=1 curated=unmodeled",
    ]


def test_exact_citations_precede_disclosures_and_disclosures_precede_aliases():
    rules = decks.get_deck("gf180mcu")
    curated = {
        "deck": "gf180mcu",
        "coverage": {
            "rules_checked": ["metal1.width.1"],
            "rules_skipped": ["metal2.width.1"],
            "unmodeled_rules": ["Mn.1", "M2.1"],
            "unchecked_rules": [{"rule": "unchecked.only"}],
        },
    }
    native = {"rule_counts": dict.fromkeys(["Mn.1", "M2.1", "unchecked.only"], 1)}
    fired = cc.compare_reports(curated, native, [], deck_rules=rules[::-1])[
        "native_fired"
    ]
    assert fired == [
        {"id": "M2.1", "markers": 1, "curated": "unmodeled"},
        {
            "id": "Mn.1",
            "markers": 1,
            "curated": "transcribed",
            "curated_rules": [
                {"rule": f"metal{i}.width.1", "checked": i == 1} for i in range(1, 6)
            ],
        },
        {"id": "unchecked.only", "markers": 1, "curated": "unmodeled"},
    ]


def test_spelling_bridge_matches_real_citations_and_only_the_named_rule():
    rules = decks.get_deck("gf180mcu")
    cited = {r.id: r.provenance.rule_id for r in rules if r.provenance}
    bridge = cc.GF180MCU_NATIVE_SPELLINGS
    expected = {
        "DF.4d_LV": "nwell.enclosing.comp.1",
        "NW.2a_LV": "nwell.space.1",
        "PL.1_LV": "poly2.width.1",
        "PL.5b_LV": "poly2.separation.comp.1",
        "PL.5b_MV": "poly2.separation.comp.mv.1",
    }
    for prefix, layer, levels in [("M", "metal", 5), ("V", "via", 4)]:
        for i in range(1, levels + 1):
            expected[f"{prefix}{i}.1"] = f"{layer}{i}.width.1"
            expected[f"{prefix}{i}.2a"] = f"{layer}{i}.space.1"
    assert bridge == expected
    for category, rule in bridge.items():
        if category.startswith("PL.5b"):  # one statement, cited as `PL.5a`
            citation = category.replace("5b", "5a")
        elif category.endswith("_LV"):
            citation = category.removesuffix("_LV")
        else:
            citation = category[0] + "n." + category.split(".")[1]
        assert cited[rule] == citation
    curated = {"deck": "gf180mcu", "coverage": {"rules_checked": list(cited)}}
    native = {"rule_counts": dict.fromkeys(bridge, 1)}
    assert cc.compare_reports(curated, native, [], deck_rules=rules)[
        "native_fired"
    ] == [
        {
            "id": category,
            "curated": "transcribed",
            "markers": 1,
            "curated_rules": [{"rule": rule, "checked": True}],
        }
        for category, rule in sorted(bridge.items())
    ]


def test_missing_rule_table_or_uncited_rules_leave_unmatched_ids_unknown():
    native = {"rule_counts": {"M1.1": 1}}
    curated = {"deck": "gf180mcu", "coverage": {}}
    unknown = [{"id": "M1.1", "markers": 1, "curated": "unknown"}]
    assert cc.compare_reports(curated, native, [])["native_fired"] == unknown
    rule = next(r for r in decks.get_deck("gf180mcu") if r.id == "metal1.width.1")
    assert (
        cc.compare_reports(
            curated, native, [], deck_rules=[replace(rule, provenance=None)]
        )["native_fired"]
        == unknown
    )
    # Even a curated rule with the same name on another deck gets no gf180 alias.
    curated["deck"] = "other"
    assert cc.compare_reports(curated, native, [], deck_rules=[rule])[
        "native_fired"
    ] == [
        {"id": "M1.1", "markers": 1, "curated": "undisclosed"},
    ]


@pytest.mark.parametrize(
    "exc",
    [DrcError("no klayout", code=CODE_KLAYOUT_UNAVAILABLE), DrcError("deck failed")],
)
def test_native_failure_omits_fired_list(monkeypatch, exc):
    result = _run(monkeypatch, _report(engine="curated"), exc)
    assert result["reports"]["native"] is None
    assert "native_fired" not in result["comparison"]


def test_completed_native_run_with_only_mapped_findings_has_empty_list(monkeypatch):
    native = _report(engine="native", violations=[_violation("m1.1")])
    native["rule_counts"] = {"m1.1": 1}
    result = _run(monkeypatch, _report(engine="curated"), native)
    assert result["comparison"]["native_fired"] == []
