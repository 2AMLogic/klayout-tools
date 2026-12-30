"""GF180 deep-well supply-domain ERC: ``DF.15a`` / ``DF.15b`` (issue #8931).

Synthetic gf180mcu-layered fixtures only (``helpers/
erc_supply_domain_fixtures.py``); nothing here reads the external
``gf180-charge-pump`` repository.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.erc_supply_domain_fixtures import (
    RAILS,
    both_predicates,
    build,
    cathode_array,
    normalise,
    run,
    spec,
    supply_findings,
    supply_records,
    write_layout,
)
from klayout_tools.cli import main
from klayout_tools.coverage import work_id
from klayout_tools.decks import get_extraction_deck
from klayout_tools.decks.gf180mcu_unmodeled import UNMODELED_DUALGATE_RULES
from klayout_tools.erc import ErcError, validate_erc_spec
from klayout_tools.erc_supply_domain import (
    REASON_CONTACT_LAYER_NOT_DECLARED,
    REASON_MV_DEVICE_UNRESOLVED,
    REASON_NO_CHECKABLE_GEOMETRY,
    REASON_RAIL_NOT_BOUND,
    STATE_NET_UNNAMED,
    STATE_NET_UNRESOLVED,
    STATE_WRONG_RAIL,
    _mv_markers,
)

_RULE = "erc.supply_domain"
_DF15B_VDD = work_id(_RULE, "DF.15b", "VDD")
_DF15A_VDDX = work_id(_RULE, "DF.15a", "VDDX")
_DF15B_BARE = work_id(_RULE, "DF.15b")
#: Slot 0's NCOMP (Comp 3..5 um x 1..3 um) and slot 1's, in database units.
_SLOT0 = "ncomp@3000,1000,5000,3000"
_SLOT0_BOX = {"left": 3000, "bottom": 1000, "right": 5000, "top": 3000}
_SLOT1 = "ncomp@15000,1000,17000,3000"
_FIXTURES = Path(__file__).parent / "fixtures" / "erc_supply_domain"

#: The baseline goldens are the CLI output of the build *before* issue #8931
#: (``95fb328d9``, spec without ``rail_bindings``), normalised by
#: ``normalise``. They are a compatibility pin, not a regeneration target:
#: capturing them on a later build would compare the change with itself.
#: Amended five times by hand, never regenerated: issue #9357 added the
#: always-present ``erc_coverage.well_selection_coverage: []`` to every
#: envelope, issue #10122 the always-present
#: ``erc_coverage.tap_class_coverage: []``, issue #10423 the
#: always-present ``gate_population`` block beside ``gate_count`` and issue
#: #11204 the always-present ``same_net_groups: []`` beside ``nets``; each
#: time that one entry was added to each golden and nothing else. Issue
#: #12244 added ``provenance.spec.canonical_content_hash`` the same way.
_BASELINES = (
    ([], "baseline.json"),
    (["--deck", "gf180mcu"], "baseline_deck_gf180mcu.json"),
)


def _cli(tmp_path, capsys, gds, path, deck_args, expected):
    assert main(["erc", gds, path, "--format", "json", *deck_args]) == expected
    return capsys.readouterr().out


@pytest.mark.parametrize(("deck_args", "golden"), _BASELINES)
def test_fragment_omitted_is_byte_identical_to_the_baseline(
    tmp_path, capsys, deck_args, golden
):
    """Both predicates are drawn and the spec omits ``rail_bindings``: the
    whole report, ``erc_coverage`` included, is byte-identical to the
    pre-change output, and neither DF.15 identity appears."""
    gds = write_layout(tmp_path, both_predicates())
    out = _cli(tmp_path, capsys, gds, spec(tmp_path), deck_args, expected=4)
    assert "DF.15" not in out and "supply_domain" not in out
    assert normalise(out, tmp_path) == (_FIXTURES / golden).read_text()
    # The same layout with both rails bound and the deck selected: the rows
    # are checked work and each tie is confirmed on its own rail.
    bound = json.loads(
        _cli(
            tmp_path,
            capsys,
            gds,
            spec(tmp_path, bindings=RAILS, name="bound"),
            ["--deck", "gf180mcu"],
            expected=4,
        )
    )
    assert bound["erc_coverage"]["checked"] == [
        'erc.net_connectivity:["VDD"]',
        'erc.net_connectivity:["VDDX"]',
        _DF15A_VDDX,
        _DF15B_VDD,
    ]
    assert bound["erc_findings"] == [] and bound["erc_status"] == "clean"


def test_validate_spec_counts_the_bound_rails(tmp_path):
    assert "rail_bindings" not in validate_erc_spec(spec(tmp_path))["counts"]
    counts = validate_erc_spec(spec(tmp_path, bindings=RAILS))["counts"]
    assert counts["rail_bindings"] == 2 and counts["nets"] == 2
    assert (
        validate_erc_spec(spec(tmp_path, bindings={"vdd_3v3": " VDD "}))["counts"][
            "rail_bindings"
        ]
        == 1
    )


@pytest.mark.parametrize(
    ("bindings", "message"),
    [
        (None, "rail_bindings must be a JSON object"),
        ([], "rail_bindings must be a JSON object"),
        ({"vdd33": "VDD"}, "unknown field 'rail_bindings.vdd33'"),
        ({}, "must name at least one of vdd_3v3, vdd_5v6v"),
        ({"vdd_3v3": None}, "rail_bindings.vdd_3v3 must be a non-empty net name"),
        (
            {"vdd_3v3": "VDD", "vdd_5v6v": None},
            "rail_bindings.vdd_5v6v must be a non-empty net name",
        ),
        ({"vdd_3v3": ""}, "rail_bindings.vdd_3v3 must be a non-empty net name"),
        ({"vdd_3v3": "  "}, "rail_bindings.vdd_3v3 must be a non-empty net name"),
        ({"vdd_3v3": 3}, "rail_bindings.vdd_3v3 must be a non-empty net name"),
        ({"vdd_5v6v": ["VDDX"]}, "rail_bindings.vdd_5v6v must be a non-empty net name"),
    ],
)
def test_malformed_fragment_is_a_spec_error(tmp_path, bindings, message):
    with pytest.raises(ErcError, match=re.escape(message)):
        validate_erc_spec(spec(tmp_path, bindings=bindings))


@pytest.mark.parametrize("deck", [None, "sky130"])
def test_bindings_need_the_gf180mcu_deck(tmp_path, deck):
    with pytest.raises(ErcError, match="needs --deck gf180mcu"):
        run(tmp_path, [(0, "VDD")], RAILS, deck=deck)


def test_control_a_named_rail_is_confirmed_allowed(tmp_path):
    report = run(tmp_path, [(0, "VDD")], RAILS)
    assert supply_findings(report) == []
    assert report["erc_status"] == "clean"
    assert supply_records(report, "checked") == [_DF15B_VDD]
    assert supply_records(report, "skipped") == []
    assert supply_records(report, "inapplicable") == [
        {"id": _DF15A_VDDX, "reason": REASON_NO_CHECKABLE_GEOMETRY}
    ]


def test_control_b_switched_net_is_one_finding_naming_instance_net_row(
    tmp_path, capsys
):
    """Otherwise identical geometry, contacted by another net: one DF.15b
    finding carrying the instance, the net and the foundry row."""
    gds = write_layout(tmp_path, build([(0, "PUMP")]))
    path = spec(tmp_path, bindings=RAILS, nets=())
    report = json.loads(
        _cli(tmp_path, capsys, gds, path, ["--deck", "gf180mcu"], expected=3)
    )
    (finding,) = supply_findings(report)
    assert finding == {
        "rule": _RULE,
        "description": (
            f"NCOMP in DNWELL outside LVPWELL (DF.15b, instance {_SLOT0}) is "
            "connected to net 'PUMP', not the declared 3.3 V VDD rail 'VDD'"
        ),
        "net": "PUMP",
        "other_net": None,
        "gate_id": None,
        "layer": "22/0",
        "bbox": _SLOT0_BOX,
        "islands": None,
        "foundry_rule": "DF.15b",
        "instance": _SLOT0,
        "bound_rail": "VDD",
        "net_state": STATE_WRONG_RAIL,
        "device_markers": [],
    }
    assert report["erc_finding_count"] == 1
    assert report["erc_status"] == report["status"] == "violations"
    assert supply_records(report, "checked") == [_DF15B_VDD]
    # The courtesy text view names the net and the description, like every
    # other rule, and the exit code is the finding's.
    assert main(["erc", gds, path, "--deck", "gf180mcu"]) == 3
    assert (
        f"  [erc.supply_domain] PUMP: {finding['description']}"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(("net", "violates"), [("VDDX", False), ("VDD", True)])
def test_control_c_dualgate_is_graded_against_the_5v6v_rail(tmp_path, net, violates):
    report = run(tmp_path, [(0, {"net": net, "dualgate": True})], RAILS)
    assert supply_records(report, "checked") == [_DF15A_VDDX]
    assert supply_records(report, "inapplicable") == [
        {"id": work_id(_RULE, "DF.15b", "VDD"), "reason": REASON_NO_CHECKABLE_GEOMETRY}
    ]
    if not violates:
        assert supply_findings(report) == [] and report["erc_status"] == "clean"
        return
    (finding,) = supply_findings(report)
    assert (finding["foundry_rule"], finding["net"], finding["bound_rail"]) == (
        "DF.15a",
        "VDD",
        "VDDX",
    )
    assert finding["net_state"] == STATE_WRONG_RAIL
    # The deck's own Dualgate marker identifies the device context.
    assert finding["device_markers"] == ["Dualgate 55/0"]
    assert report["erc_status"] == "violations"


@pytest.mark.parametrize(
    ("options", "state", "unconfirmed"),
    [
        ({"label": False}, STATE_NET_UNNAMED, "connected to an unnamed net"),
        (
            {"contact": False},
            STATE_NET_UNRESOLVED,
            "has no Contact cut to a declared conductor",
        ),
    ],
)
def test_unnamed_or_unresolved_net_is_unknown_never_a_pass(
    tmp_path, options, state, unconfirmed
):
    report = run(tmp_path, [(0, options)], RAILS)
    (finding,) = supply_findings(report)
    assert (finding["net"], finding["net_state"], finding["foundry_rule"]) == (
        None,
        state,
        "DF.15b",
    )
    assert finding["bound_rail"] == "VDD"
    assert finding["description"].endswith(
        f"{unconfirmed}, so the declared 3.3 V VDD rail 'VDD' is unconfirmed"
    )
    assert report["erc_status"] == "violations"
    assert supply_records(report, "checked") == [_DF15B_VDD]


def test_rail_only_spec_with_no_extracted_circuit_reports_unresolved(tmp_path):
    layout = build([(0, {"contact": False, "label": False})])
    report = run(tmp_path, layout, nets=())
    (finding,) = supply_findings(report)
    assert (finding["foundry_rule"], finding["net_state"], finding["net"]) == (
        "DF.15b",
        STATE_NET_UNRESOLVED,
        None,
    )
    assert report["erc_status"] == "violations"


@pytest.mark.parametrize("label", [False, True])
def test_generated_net_name_needs_a_drawn_label_to_match_a_rail(tmp_path, label):
    report = run(tmp_path, [(0, {"net": "$1", "label": label})], {"vdd_3v3": "$1"})
    assert [(f["net_state"], f["net"]) for f in supply_findings(report)] == (
        [] if label else [(STATE_NET_UNNAMED, None)]
    )


def test_ncomp_inside_lvpwell_is_outside_both_predicates(tmp_path):
    report = run(tmp_path, [(0, {"net": "PUMP", "lvpwell": True})], RAILS)
    assert supply_findings(report) == []
    assert supply_records(report, "checked") == []
    assert supply_records(report, "inapplicable") == [
        {"id": _DF15A_VDDX, "reason": REASON_NO_CHECKABLE_GEOMETRY},
        {"id": _DF15B_VDD, "reason": REASON_NO_CHECKABLE_GEOMETRY},
    ]
    assert report["erc_status"] == "clean"


def test_marked_10v_device_is_surfaced_and_never_decided(tmp_path):
    """A marked instance is neither passed when tied to the rail nor failed
    when tied to a switched net: each is a skip naming the device context,
    and the connectivity scope is partial rather than clean."""
    marked = {"markers": [(210, 0), (226, 0)]}
    report = run(
        tmp_path, [(0, {"net": "VDD", **marked}), (1, {"net": "PUMP", **marked})]
    )
    assert supply_findings(report) == [] and supply_records(report, "checked") == []
    missing = [
        "the foundry's DF.15b interpretation for 10 V devices "
        "(MVSD 210/0, LDMOS_XTOR 226/0)"
    ]
    assert supply_records(report, "skipped") == [
        {
            "id": work_id(_RULE, "DF.15b", "instance", instance),
            "reason": REASON_MV_DEVICE_UNRESOLVED,
            "missing": missing,
        }
        for instance in sorted((_SLOT0, _SLOT1))
    ]
    assert report["erc_status"] == "clean_partial"
    # The 10 V markers are the deck's own, not a second list kept here.
    assert _mv_markers(get_extraction_deck("gf180mcu")) == {
        (210, 0),
        (11, 39),
        (226, 0),
    }


def test_mixed_row_is_checked_with_its_marked_instance_skipped(tmp_path):
    report = run(tmp_path, [(0, "VDD"), (1, {"net": "PUMP", "markers": [(210, 0)]})])
    assert supply_findings(report) == []
    assert supply_records(report, "checked") == [_DF15B_VDD]
    assert [r["reason"] for r in supply_records(report, "skipped")] == [
        REASON_MV_DEVICE_UNRESOLVED
    ]
    assert report["erc_status"] == "clean_partial"


@pytest.mark.parametrize("edge", [3700, 4000, 4300])
def test_dualgate_boundary_splits_one_diffusion(tmp_path, edge):
    """One NCOMP straddling Dualgate is two instances: the part inside is
    DF.15a and fails on the 3.3 V rail, the part outside is DF.15b and
    passes on it."""
    options = {
        "net": "VDD",
        "dualgate": True,
        "dualgate_box": (3, 0.5, edge / 1000, 3.5),
    }
    report = run(tmp_path, [(0, options)])
    (finding,) = supply_findings(report)
    assert (finding["foundry_rule"], finding["bound_rail"]) == ("DF.15a", "VDDX")
    assert (finding["net_state"], finding["net"]) == (STATE_WRONG_RAIL, "VDD")
    assert finding["instance"] == f"ncomp@3000,1000,{edge},3000"
    assert finding["bbox"] == {
        "left": 3000,
        "bottom": 1000,
        "right": edge,
        "top": 3000,
    }
    assert supply_records(report, "checked") == [_DF15A_VDDX, _DF15B_VDD]


def test_unbound_row_with_geometry_is_inapplicable(tmp_path):
    report = run(tmp_path, [(0, "PUMP")], {"vdd_5v6v": "VDDX"})
    assert supply_findings(report) == [] and supply_records(report, "checked") == []
    assert supply_records(report, "inapplicable") == [
        {"id": _DF15A_VDDX, "reason": REASON_NO_CHECKABLE_GEOMETRY},
        {"id": _DF15B_BARE, "reason": REASON_RAIL_NOT_BOUND},
    ]
    assert report["erc_status"] == "clean"


def test_missing_contact_layer_is_skipped_not_passed(tmp_path):
    """Without a stackup role on Metal1 no net can be resolved: the row is
    skipped work, and no instance is reported as either state."""
    report = run(tmp_path, [(0, "PUMP")], RAILS, metal1=False)
    assert supply_findings(report) == [] and supply_records(report, "checked") == []
    assert supply_records(report, "skipped") == [
        {
            "id": _DF15B_VDD,
            "reason": REASON_CONTACT_LAYER_NOT_DECLARED,
            "missing": [
                "a stackup role on Metal1 34/0, the layer that contacts NCOMP "
                "through the deck's Contact"
            ],
        }
    ]
    assert report["erc_status"] == "clean_partial"


def test_missing_contact_layer_also_discloses_marked_instance(tmp_path):
    report = run(tmp_path, [(0, {"markers": [(210, 0)]}), (1, "PUMP")], metal1=False)
    assert supply_findings(report) == [] and supply_records(report, "checked") == []
    by_reason = {entry["reason"]: entry for entry in supply_records(report, "skipped")}
    assert by_reason[REASON_CONTACT_LAYER_NOT_DECLARED]["id"] == _DF15B_VDD
    assert by_reason[REASON_MV_DEVICE_UNRESOLVED] == {
        "id": work_id(_RULE, "DF.15b", "instance", _SLOT0),
        "reason": REASON_MV_DEVICE_UNRESOLVED,
        "missing": [
            "the foundry's DF.15b interpretation for 10 V devices (MVSD 210/0)"
        ],
    }
    assert report["erc_status"] == "clean_partial"


def test_schottky_cathode_has_no_blanket_exemption(tmp_path):
    """The motivating case: a Schottky cathode on a pumped net is a DF.15b
    finding like any other, annotated with the device context."""
    report = run(tmp_path, [(0, {"net": "PUMP", "markers": [(241, 0)]})], RAILS)
    (finding,) = supply_findings(report)
    assert finding["net_state"] == STATE_WRONG_RAIL
    assert finding["device_markers"] == ["Schottky_diode 241/0"]


def test_child_cell_instances_are_graded_one_per_placement(tmp_path):
    report = run(tmp_path, cathode_array(3))
    findings = supply_findings(report)
    assert [(f["net"], f["instance"]) for f in findings] == [
        ("PUMP", f"ncomp@3000,{1000 + 20000 * i},5000,{3000 + 20000 * i}")
        for i in range(3)
    ]
    assert all(f["device_markers"] == ["Schottky_diode 241/0"] for f in findings)


def test_drc_inventory_still_lists_both_mv_ids():
    assert {"DF.15a_MV", "DF.15b_MV"} <= set(UNMODELED_DUALGATE_RULES)


def test_tokens_are_documented():
    """Every emitted token is in the CLI page and the shared contract; the
    spec keys are the CLI page's own."""
    docs = Path(__file__).parents[1] / "docs"
    page = (docs / "cli" / "erc.md").read_text()
    contract = (docs / "json-contract.md").read_text()
    for token in (
        _RULE,
        STATE_WRONG_RAIL,
        STATE_NET_UNNAMED,
        STATE_NET_UNRESOLVED,
        REASON_MV_DEVICE_UNRESOLVED,
        REASON_CONTACT_LAYER_NOT_DECLARED,
        REASON_RAIL_NOT_BOUND,
        REASON_NO_CHECKABLE_GEOMETRY,
        "rail_bindings",
        "foundry_rule",
        "bound_rail",
        "net_state",
        "device_markers",
        "DF.15a",
        "DF.15b",
    ):
        assert token in page, token
        assert token in contract, token
    for key in RAILS:
        assert key in page, key
