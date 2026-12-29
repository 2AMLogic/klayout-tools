"""Item 11: resolving a route's skipped LEF rules (issue #11758).

Split out of ``test_signoff.py`` to respect the per-file size ratchet. No
OpenROAD or PDK is needed here; the real runset is exercised in
``test_signoff_power_delivery_lef_skips_live.py``.
"""

from __future__ import annotations

import copy

import pytest

from helpers.lef_rule_skips import GF180MCU_SKIPPED_LEF_RULES
from klayout_tools.cli import main
from klayout_tools.coverage import build_check_coverage
from klayout_tools.place_and_route_lef_warnings import (
    lef_rule_coverage,
    lef_rule_skip_records,
)
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_power_delivery_route import PINNED_DRC_RUNSETS
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    LVS_MATCH_POWER_UNCHECKED_ENVELOPE,
    PLACE_AND_ROUTE_ENVELOPE,
    _item_11,
    _manifest,
    _power_delivery_evidence,
    _write,
)

PDK = {"name": "gf180mcuD", "source": "volare", "version": "f6eeac7"}
VIAS = (1, 2, 3, 4)
FOUNDRY_RULES = [f"V{n}.{rule}" for n in VIAS for rule in ("3c", "4b")]
ERC = {**ERC_CLEAN_ENVELOPE, "top": "gcd"}
[(RUNSET_HASH, _PIN)] = PINNED_DRC_RUNSETS.items()
RUNSET_TREE = _PIN["tree"]


def _route(rules=GF180MCU_SKIPPED_LEF_RULES, *, pdk=PDK, **overrides) -> dict:
    """The ``ok_partial`` route shape, built by the producer's own functions."""
    records = lef_rule_skip_records(
        "\n".join(
            f"[INFO ODB-0388] unsupported {prop} property for layer {layer} :x"
            for layer, prop in rules
        )
    )
    envelope = copy.deepcopy(PLACE_AND_ROUTE_ENVELOPE)
    envelope["status"] = "ok_partial"
    envelope["lef_rule_coverage"] = lef_rule_coverage([{"name": "route"}], records)
    envelope["provenance"]["pdk"] = pdk
    return {**envelope, **overrides}


def _drc(*, checked=FOUNDRY_RULES, violated=(), layout="sha256:layoutA") -> dict:
    """A ``klt drc --engine klayout`` report of the PDK runset."""
    return {
        "schema_version": 3,
        "file": "routed.gds",
        "deck": "$PDK_ROOT/gf180mcuD/libs.tech/klayout/tech/drc/gf180mcu.drc",
        "engine": "klayout",
        "dbu_um": 0.001,
        "status": "violations" if violated else "clean",
        "violation_count": len(violated),
        "rule_counts": dict.fromkeys(violated, 1),
        "violations": [],
        "coverage": build_check_coverage(checked=list(checked)),
        "provenance": {
            "klt_version": "0.10.15",
            "klayout_version": "0.30.12",
            "pdk": PDK,
            "deck": {
                "name": "gf180mcu.drc",
                "content_hash": RUNSET_HASH,
                "tree": {"file_count": 47, "content_hash": RUNSET_TREE},
                "options": {"variant": "gf180mcuD"},
            },
            "input": {"content_hash": layout, "role": "layout"},
        },
    }


def _grade(tmp_path, *, route=None, drc=None, **evidence) -> dict:
    parts = _power_delivery_evidence(
        tmp_path,
        kind="digital",
        erc_envelope=evidence.pop("erc", ERC),
        par_envelope=_route() if route is None else route,
        **evidence,
    )
    if drc is not None:
        parts.append(_write(tmp_path, "drc-via.json", drc))
    return _item_11(
        build_tier_report(_manifest(kind="digital", evidence={"11": parts}))
    )


def _resolutions(item: dict) -> dict[str, str]:
    rules = item["detail"]["lef_rule_skips"]["skipped_rules"]
    return {rule["layer"]: rule["resolution"] for rule in rules}


def test_resolved_route_is_met_and_names_each_skipped_rule(tmp_path):
    item = _grade(tmp_path, drc=_drc())

    assert (item["status"], item["reason"]) == ("met", None)
    block = item["citation"]["power_delivery"]["lef_rule_skips"]
    assert block["route_status"] == "ok_partial"
    assert block["skipped_rules"] == [
        {
            "layer": f"Via{n}",
            "property": "LEF58_EOLENCLOSURE",
            "code": "ODB-0388",
            "foundry_rules": [f"V{n}.3c", f"V{n}.4b"],
            "resolution": "foundry_rules_checked",
        }
        for n in VIAS
    ]
    assert "0.28 um" in block["evidence_scope"]
    parts = {part["kind"]: part for part in item["citation"]["parts"]}
    assert parts["place-and-route"]["check_status"] == "ok_partial"
    assert parts["drc"]["content_hash"] == "sha256:layoutA"


def test_without_the_drc_part_the_route_stays_check_failed(tmp_path):
    item = _grade(tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert _resolutions(item) == {f"Via{n}": "unresolved" for n in VIAS}
    assert "--engine klayout" in item["detail"]["lef_rule_skips"]["hint"]


def test_one_unevaluated_via_leaves_the_item_unmet(tmp_path):
    item = _grade(tmp_path, drc=_drc(checked=FOUNDRY_RULES[:-1]))

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert _resolutions(item) == {
        "Via1": "foundry_rules_checked",
        "Via2": "foundry_rules_checked",
        "Via3": "foundry_rules_checked",
        "Via4": "unresolved",
    }


@pytest.mark.parametrize(
    "extra", [("Via1", "LEF58_SPACING"), ("Metal1", "LEF58_EOLENCLOSURE")]
)
def test_an_extra_skipped_rule_is_never_resolved(tmp_path, extra):
    route = _route([*GF180MCU_SKIPPED_LEF_RULES, extra])

    item = _grade(tmp_path, route=route, drc=_drc())

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    rules = item["detail"]["lef_rule_skips"]["skipped_rules"]
    unresolved = [
        (r["layer"], r["property"]) for r in rules if r["resolution"] == "unresolved"
    ]
    assert unresolved == [extra]


def test_a_skip_missing_from_skipped_rules_is_not_resolved(tmp_path):
    route = _route()
    route["lef_rule_coverage"]["skipped_rules"].pop()

    item = _grade(tmp_path, route=route, drc=_drc())

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert "does not list" in item["detail"]["lef_rule_skips"]["problem"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda block: block.update(scope="something_else"),
        lambda block: block.update(skipped_rules=[], skipped=[]),
        lambda block: block["skipped_rules"][0].pop("layer"),
    ],
    ids=["other-scope", "no-rules", "rule-without-layer"],
)
def test_an_unreadable_skip_list_is_not_resolved(tmp_path, mutate):
    route = _route()
    mutate(route["lef_rule_coverage"])

    item = _grade(tmp_path, route=route, drc=_drc())

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")


@pytest.mark.parametrize("part", ["route", "drc"])
def test_a_critical_metric_still_blocks_a_resolved_route(tmp_path, part):
    reports = {"route": _route(), "drc": _drc()}
    reports[part]["metrics"] = {"drc__error__count": 1}

    item = _grade(tmp_path, **reports)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")


@pytest.mark.parametrize("rule", ["V1.3c", "V4.4b"])
def test_a_violating_layout_is_unmet(tmp_path, rule):
    item = _grade(tmp_path, drc=_drc(violated=(rule,)))

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    via = f"Via{rule[1]}"
    assert _resolutions(item)[via] == "violated"


def test_an_unrelated_violation_does_not_block(tmp_path):
    item = _grade(tmp_path, drc=_drc(violated=("M1.2a",)))

    assert (item["status"], item["reason"]) == ("met", None)


def _set(path, value):
    def mutate(report):
        *head, last = path
        for key in head:
            report = report[key]
        report[last] = value

    return mutate


_DECK = ["provenance", "deck"]
_NOT_PINNED = "not a pinned PDK revision"


@pytest.mark.parametrize(
    ("mutate", "problem"),
    [
        # The built-in deck's `clean`, and a runset run without a category
        # assertion, evaluated none of the rules.
        (_set(["engine"], "curated"), "not a `klt drc --engine klayout` run"),
        (_set(["provenance", "deck", "name"], "gf180mcu"), "not a `klt drc"),
        (_set(["coverage", "checked"], []), "did not evaluate"),
        (_set(["engine_deck_errors"], {"exit_status": 1}), "reported errors"),
        (_set(["provenance", "deck", "options", "input"], "x.gds"), "another stream"),
        (_set(["provenance", "deck", "options", "topcell"], "leaf"), "'leaf'"),
        (_set(["top"], "leaf"), "'leaf'"),
        (_set(["provenance", "pdk"], {"name": "gf180mcuA"}), "'gf180mcuA'"),
        # A runset that has the PDK's file name but not its content.
        (_set([*_DECK, "content_hash"], "sha256:own"), _NOT_PINNED),
        (_set([*_DECK, "content_hash"], None), _NOT_PINNED),
        (_set([*_DECK, "tree", "content_hash"], "sha256:own-via-rb"), _NOT_PINNED),
        (_set([*_DECK, "tree"], None), _NOT_PINNED),
        (_set([*_DECK, "defines"], {"changes": []}), "a deck define"),
        (_set([*_DECK, "preludes"], [{"path": "m.lym"}]), "preloaded macro"),
    ],
)
def test_a_report_that_is_not_evidence_resolves_nothing(tmp_path, mutate, problem):
    report = copy.deepcopy(_drc())
    mutate(report)

    item = _grade(tmp_path, drc=report)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    rules = item["detail"]["lef_rule_skips"]["skipped_rules"]
    assert {rule["resolution"] for rule in rules} == {"unresolved"}
    assert all(problem in rule["problem"] for rule in rules)


def test_a_same_named_deck_under_the_same_pdk_resolves_nothing(tmp_path):
    # A project's own `--deck-file`: the file name and `--pdk` are both
    # recorded as asked, so only the content tells it from the PDK's runset.
    report = _drc()
    report["deck"] = "archive/gf180mcu.drc"
    report["provenance"]["deck"]["content_hash"] = "sha256:" + "0" * 64

    item = _grade(tmp_path, drc=report)

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")
    assert _resolutions(item) == {f"Via{n}": "unresolved" for n in VIAS}


def test_a_drc_of_another_layout_is_refused(tmp_path):
    item = _grade(tmp_path, drc=_drc(layout="sha256:layoutB"))

    assert (item["status"], item["reason"]) == ("unmet", "layout_stream_mismatch")
    assert "sha256:layoutB" in item["detail"]["lef_rule_skips"]["problem"]


def test_a_drc_with_no_layout_hash_is_unverifiable(tmp_path):
    report = _drc()
    del report["provenance"]["input"]

    item = _grade(tmp_path, drc=report)

    assert (item["status"], item["reason"]) == ("unmet", "unverifiable_provenance")


def test_a_drc_whose_layout_drifted_on_disk_is_stale(tmp_path):
    (tmp_path / "routed-now.gds").write_bytes(b"rewritten")
    report = {**_drc(), "file": "routed-now.gds"}

    item = _grade(tmp_path, drc=report)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")


def test_a_failed_route_is_never_rescued(tmp_path):
    item = _grade(tmp_path, route=_route(status="failed"), drc=_drc())

    assert (item["status"], item["reason"]) == ("unmet", "check_failed")


@pytest.mark.parametrize(
    ("power", "reason"),
    [
        ({"pdn": False}, "no_pdn"),
        ({"tapcell_master": None}, "no_tapcell_master"),
        ({"straps": [{"layer": "met5"}]}, "supply_spec_incomplete"),
    ],
)
def test_pdn_conditions_still_apply_to_a_resolved_route(tmp_path, power, reason):
    route = _route()
    route["power"].update(power)

    item = _grade(tmp_path, route=route, drc=_drc())

    assert (item["status"], item["reason"]) == ("unmet", reason)


def test_lvs_supply_condition_still_applies_to_a_resolved_route(tmp_path):
    item = _grade(tmp_path, drc=_drc(), lvs_envelope=LVS_MATCH_POWER_UNCHECKED_ENVELOPE)

    assert (item["status"], item["reason"]) == ("unmet", "lvs_supply_unproven")


def test_an_ok_route_reads_a_cited_drc_only_to_refuse_it(tmp_path):
    clean = _grade(tmp_path, route=PLACE_AND_ROUTE_ENVELOPE, drc=_drc())
    dirty = _grade(
        tmp_path, route=PLACE_AND_ROUTE_ENVELOPE, drc=_drc(violated=("V1.3c",))
    )

    assert (clean["status"], clean["reason"]) == ("met", None)
    assert "lef_rule_skips" not in clean["citation"]["power_delivery"]
    assert (dirty["status"], dirty["reason"]) == ("unmet", "check_failed")


def test_a_drc_part_without_a_route_is_still_wrong_kind(tmp_path):
    parts = _power_delivery_evidence(tmp_path, kind="analog")
    parts.append(_write(tmp_path, "drc-via.json", _drc()))

    item = _item_11(build_tier_report(_manifest(kind="analog", evidence={"11": parts})))

    assert (item["status"], item["reason"]) == ("unmet", "wrong_kind")


def test_text_rendering_names_the_resolved_skips(tmp_path, capsys):
    parts = _power_delivery_evidence(
        tmp_path, kind="digital", erc_envelope=ERC, par_envelope=_route()
    )
    parts.append(_write(tmp_path, "drc-via.json", _drc()))
    manifest = _write(
        tmp_path, "manifest.json", _manifest(kind="digital", evidence={"11": parts})
    )

    main(["signoff", "--manifest", manifest])

    out = capsys.readouterr().out
    assert "route ok_partial, skipped LEF rules: Via1" in out
    assert "checked by V4.3c, V4.4b" in out


def test_a_resolved_route_still_passes_the_routed_def_gate(tmp_path):
    # Issue #11569's gate runs after the skip verdict; both details are kept.
    item = _grade(tmp_path, route=_route(stage_reached="merge"), drc=_drc())

    assert (item["status"], item["reason"]) == ("unmet", "def_gds_unverified")
    assert item["detail"]["routed_def"] == {"problem": "no_from_def_block"}
    assert set(_resolutions(item).values()) == {"foundry_rules_checked"}
