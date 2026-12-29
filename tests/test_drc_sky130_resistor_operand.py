"""sky130 ``rpm.4`` / ``rpm.5`` / ``rpm.8`` on clipped operands (issue #11358).

``poly.and(poly_rs).and(rpm)`` enclosed by ``psdm`` and ``npc``, and poly not
straddling ``rpm``, from ``sky130A.lydrc`` lines 310-314 (open_pdks
``f6eeac7d``), plus the deck registration of every rule #11358 transcribed.
The ``licon`` rules are in ``tests/test_drc_sky130_licon_rules.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.sky130_resistor_fixtures import (
    CASES,
    INAPPLICABLE,
    LYDRC,
    NEW_RULES,
    NPC,
    NPC_RULE,
    OTHER_LICON_RULE,
    POLY,
    POLY_LICON_RULE,
    POLY_RS,
    PSDM,
    PSDM_RULE,
    RPM,
    SHORT_EDGE_RULE,
    SLOT_RULE,
    STRADDLE_RULE,
    URPM,
    outcomes,
    resistor,
    run_boxes,
    slot,
    square,
)
from klayout_tools.decks import get_deck, get_unmodeled_rules
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# rpm.4: psdm.enclosing(poly.and(poly_rs).and(rpm), 0.11, euclidian)
# rpm.5: npc.enclosing(poly.and(poly_rs).and(rpm), 0.095, euclidian)
_BODY = kdb.Box(0, 0, 1000, 1000)
_MARKED = [(POLY, _BODY), (POLY_RS, _BODY), (RPM, _BODY.enlarged(200, 200))]


@pytest.mark.parametrize(
    ("cover", "rule", "by", "expected"),
    [
        (PSDM, PSDM_RULE, 105, 4),  # 0.105 um: 5 nm short on every side
        (PSDM, PSDM_RULE, 110, 0),  # 0.11 um: exactly rpm.4
        (NPC, NPC_RULE, 90, 4),  # 0.09 um: 5 nm short on every side
        (NPC, NPC_RULE, 95, 0),  # 0.095 um: exactly rpm.5
    ],
)
def test_psdm_and_npc_enclose_the_marked_body_by_their_limits(
    tmp_path, cover, rule, by, expected
):
    boxes = [*_MARKED, (cover, _BODY.enlarged(by, by))]

    assert outcomes(tmp_path, f"{rule}_{by}", boxes, [rule])[rule] == (
        "checked",
        expected,
    )


def test_the_measured_body_is_poly_and_poly_rs_and_rpm(tmp_path):
    """A partly marked head: only the half of the body under ``rpm`` is the
    operand, so ``psdm`` around that half alone satisfies rpm.4 although the
    other half of the resistor has no ``psdm`` at all (the legacy clip, not
    the published whole-polygon ``precresistor``)."""
    marked = kdb.Box(0, 0, 700, 1000)  # the body under rpm
    boxes = [
        (POLY, _BODY),
        (POLY_RS, _BODY),
        (RPM, kdb.Box(-200, -200, 700, 1200)),  # over the left 0.7um only
        (PSDM, marked.enlarged(110, 110)),
    ]

    assert outcomes(tmp_path, "rpm4_head", boxes, [PSDM_RULE])[PSDM_RULE] == (
        "checked",
        0,
    )


def test_a_body_only_partly_on_poly_rs_is_clipped_to_poly_rs(tmp_path):
    """``poly_rs`` over the left half alone: the right half is outside the
    operand, so ``psdm`` 0.105um around that half fails rpm.4 on it and
    0.11um passes."""
    half = kdb.Box(0, 0, 500, 1000)
    for by, expected in ((105, 4), (110, 0)):
        boxes = [
            (POLY, _BODY),
            (POLY_RS, half),
            (RPM, _BODY.enlarged(200, 200)),
            (PSDM, half.enlarged(by, by)),
        ]

        assert outcomes(tmp_path, f"rpm4_partial_{by}", boxes, [PSDM_RULE])[
            PSDM_RULE
        ] == ("checked", expected)


@pytest.mark.parametrize(
    ("cover", "rule"), [(None, PSDM_RULE), (kdb.Box(5000, 5000, 6000, 6000), NPC_RULE)]
)
def test_a_cover_absent_from_the_stream_is_the_violation(tmp_path, cover, rule):
    """No ``psdm`` (or ``npc``) over the resistor -- the layer absent, or
    drawn only elsewhere: the rule is not skipped the way an ``"enclosed"``
    rule is, and the body escapes the empty cover and is reported whole (the
    published operand, which intersects ``psdm``, would have nothing to
    measure)."""
    boxes = [*_MARKED] + ([(NPC, cover)] if cover is not None else [])
    report = run_boxes(tmp_path, f"rpm_missing_{cover is not None}", boxes)

    assert rule in report["coverage"]["rules_checked"]
    findings = [v for v in report["violations"] if v["rule"] == rule]
    assert [v["polygon"] for v in findings] == [
        [[0, 0], [0, 1000], [1000, 1000], [1000, 0]]
    ]


def test_sibling_marker_waiver_preserves_the_clipped_poly_body_finding(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for name, layer, box in (
        ("POLY_BODY", POLY, _BODY),
        ("MARKER", POLY_RS, _BODY.enlarged(100)),
    ):
        child = layout.create_cell(name)
        child.shapes(layout.layer(*layer)).insert(box)
        top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    top.shapes(layout.layer(*RPM)).insert(_BODY.enlarged(200))
    path = tmp_path / "siblings.gds"
    layout.write(str(path))
    waiver = {"cell": "MARKER", "rule": NPC_RULE, "justification": "marker cell only"}
    waivers = tmp_path / "waivers.json"
    waivers.write_text(json.dumps({"waivers": [waiver]}))

    report = run_drc(str(path), "sky130", rules=[NPC_RULE], waivers_file=str(waivers))

    (finding,) = report["violations"]
    assert finding["source_cell"] == "POLY_BODY"
    assert finding["source_path"] == ["POLY_BODY"]
    assert report["waived_count"] == 0
    assert [w["cell"] for w in report["unused_waivers"]] == ["MARKER"]


def test_an_urpm_resistor_is_outside_rpm_4_and_rpm_5(tmp_path):
    """The source lines read ``rpm``: an ``xhigh`` resistor under ``urpm`` is
    not measured, whether or not ``rpm`` is drawn elsewhere in the layout."""
    boxes = [(POLY, _BODY), (POLY_RS, _BODY), (URPM, _BODY.enlarged(200, 200))]
    rules = [PSDM_RULE, NPC_RULE]
    assert outcomes(tmp_path, "rpm4_urpm", boxes, rules) == dict.fromkeys(
        rules, INAPPLICABLE
    )
    boxes.append((RPM, kdb.Box(10000, 0, 12000, 2000)))
    report = run_boxes(tmp_path, "rpm4_urpm_rpm_elsewhere", boxes, rules=rules)

    assert report["status"] == "not_checked"
    coverage = report["coverage"]
    assert coverage["nothing_checked"] is True
    assert coverage["rules_checked"] == []
    assert coverage["inapplicable"] == [
        {"id": rule, "reason": "inapplicable_empty_checked_region"}
        for rule in sorted(rules)
    ]


def test_operand_coverage_uses_the_selected_tops(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    for name, rpm in (("DISJOINT", _BODY.moved(10000, 0)), ("MARKED", _BODY)):
        cell = layout.create_cell(name)
        for layer, box in ((POLY, _BODY), (POLY_RS, _BODY), (RPM, rpm)):
            cell.shapes(layout.layer(*layer)).insert(box)
    path = tmp_path / "two_tops.gds"
    layout.write(str(path))

    all_tops = run_drc(str(path), "sky130", rules=[NPC_RULE])
    assert all_tops["coverage"]["rules_checked"] == [NPC_RULE]
    assert [v["cell"] for v in all_tops["violations"]] == ["MARKED"]

    disjoint = run_drc(str(path), "sky130", rules=[NPC_RULE], top="DISJOINT")
    assert disjoint["status"] == "not_checked"
    assert disjoint["coverage"]["inapplicable"] == [
        {"id": NPC_RULE, "reason": "inapplicable_empty_checked_region"}
    ]


def test_ordinary_poly_under_rpm_is_not_a_marked_body(tmp_path):
    """Plain poly under rpm: with ``poly_rs`` drawn only elsewhere the
    operand is empty; with none at all the rules are inapplicable."""
    rules = [PSDM_RULE, NPC_RULE]
    boxes = [(POLY, _BODY), (RPM, _BODY.enlarged(200, 200))]
    assert outcomes(tmp_path, "rpm4_ordinary", boxes, rules) == dict.fromkeys(
        rules, INAPPLICABLE
    )
    boxes.append((POLY_RS, kdb.Box(10000, 0, 11000, 1000)))
    assert outcomes(tmp_path, "rpm4_ordinary_elsewhere", boxes, rules) == dict.fromkeys(
        rules, INAPPLICABLE
    )


# rpm.8: rpm.and(poly).edges.not(poly.edges)


@pytest.mark.parametrize(
    ("poly", "expected"),
    [
        (kdb.Box(2000, 1000, 4000, 2000), 1),  # crosses the rpm boundary
        (kdb.Box(500, 500, 3000, 2500), 0),  # exactly flush with it
        (kdb.Box(500, 500, 2500, 2500), 0),  # interior poly
        (kdb.Box(3200, 500, 4000, 2500), None),  # empty intersection
    ],
    ids=["crossing", "flush", "interior", "disjoint"],
)
def test_poly_must_not_straddle_rpm(tmp_path, poly, expected):
    report = run_boxes(
        tmp_path, f"rpm8_{poly.left}", [(RPM, kdb.Box(0, 0, 3000, 3000)), (POLY, poly)]
    )
    straddles = [v for v in report["violations"] if v["rule"] == STRADDLE_RULE]

    assert (STRADDLE_RULE in report["coverage"]["rules_checked"]) == (
        expected is not None
    )
    assert [v["polygon"] for v in straddles] == (
        [[[3000, 1000], [3000, 2000]]] if expected else []
    )


# --- deck registration ----------------------------------------------------


@pytest.mark.parametrize(
    ("rule_id", "source", "threshold", "other"),
    [(rule_id, *case) for rule_id, case in sorted(CASES.items())],
)
def test_rules_cite_their_source_line(rule_id, source, threshold, other):
    (rule,) = [r for r in get_deck("sky130") if r.id == rule_id]

    assert rule.provenance.rule_id == source
    assert rule.provenance.source_path == LYDRC
    assert rule.provenance.commit == "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
    assert rule.threshold_dbu == threshold and rule.other_layer == other
    assert rule.scope == source.split(".")[0]


def test_approximations_are_declared_for_the_checked_rules(tmp_path):
    def declared(boxes):
        report = run_boxes(tmp_path, "declared", boxes)
        return {a["rule"]: a["class"] for a in report["coverage"]["approximated_rules"]}

    body = declared(_MARKED)
    assert body[PSDM_RULE] == body[NPC_RULE] == "source_operand"
    slots = declared(resistor([slot(0, 0)]))
    assert slots[SLOT_RULE] == slots[OTHER_LICON_RULE] == "published_semantics"
    assert slots[SHORT_EDGE_RULE] == "source_operand"
    assert (
        declared([square(0, 0), (POLY, kdb.Box(-200, -200, 400, 400))])[POLY_LICON_RULE]
        == "source_operand"
    )


@pytest.mark.parametrize("dbu", [0.001, 0.038], ids=["1nm", "38nm"])
def test_a_half_unit_enclosure_rounds_up(tmp_path, dbu):
    """0.095um is 2.5 units of a 38 nm database unit: KLayout DRC measures 3,
    so ``npc`` 76 nm (2 units) around the body still fails rpm.5."""
    body = kdb.Box(0, 0, 988, 988)
    boxes = [
        (POLY, body),
        (POLY_RS, body),
        (RPM, body.enlarged(190, 190)),
        (NPC, body.enlarged(76, 76)),
    ]
    report = run_boxes(tmp_path, "rpm5_dbu", boxes, dbu=dbu, rules=[NPC_RULE])

    assert report["rule_counts"] == {NPC_RULE: 4}


def test_a_partly_tagged_body_is_clean_and_says_what_was_not_measured(tmp_path):
    """``poly_rs`` over the left half: the published ``prec_resistor`` is the
    whole 4 x 2 um poly, of which ``npc`` covers only the tagged half. The
    legacy clip is clean, and the report says it can hide that failure."""
    body, half = kdb.Box(0, 0, 4000, 2000), kdb.Box(0, 0, 2000, 2000)
    boxes = [
        (POLY, body),
        (POLY_RS, half),
        (RPM, body.enlarged(200, 200)),
        (PSDM, body.enlarged(110, 110)),
        (NPC, half.enlarged(95, 95)),
    ]

    report = run_boxes(tmp_path, "rpm5_partial_tag", boxes, rules=[NPC_RULE])

    assert report["rule_counts"] == {}
    (note,) = report["coverage"]["approximated_rules"]
    assert "can hide a published enclosure failure" in note["description"]


def test_transcribed_rules_leave_the_unmodeled_list():
    cited = {r.provenance.rule_id for r in get_deck("sky130") if r.provenance}

    sources = {case[0] for case in CASES.values()}

    assert sources <= cited
    assert sources.isdisjoint(get_unmodeled_rules("sky130"))


@pytest.mark.parametrize(
    "rule_id",
    ["rpm.1h", "rpm.1i", "licon.18", "licon.1b/c", "urpm.3", "urpm.7"],
)
def test_not_enforced_rules_are_neither_checked_nor_cited(rule_id):
    cited = {r.provenance.rule_id for r in get_deck("sky130") if r.provenance}

    assert rule_id not in cited
    # rpm.1h/i are published ids and are disclosed; the urpm analogues have
    # no published rule or runset id, so there is no id to list (docs only).
    assert (rule_id in get_unmodeled_rules("sky130")) == rule_id.startswith(
        ("rpm.1h", "rpm.1i", "licon")
    )


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    make_install(root, "sky130A", assets=())
    return root


@pytest.mark.parametrize(
    ("flavor", "checked_by"),
    [
        ("generic", {POLY_LICON_RULE}),  # no marker: only the npc cap is measured
        ("high", set(NEW_RULES)),  # rpm
        ("xhigh", {POLY_LICON_RULE}),  # urpm: outside every rpm.* operand
    ],
)
def test_generated_resistor_is_clean_under_the_new_rules(
    tmp_path, pdk_root, flavor, checked_by
):
    """`klt gen res_array` draws psdm 0.11um and npc 0.095um around the body
    and heads of a precision flavour, and caps every end contact of every
    flavour with npc 0.1um (issue #11397), so each cell is clean and checked
    by exactly the rules whose operand it enters."""
    output = tmp_path / f"res_{flavor}.gds"
    generate(
        {
            "generator": "res_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {"flavor": flavor, "num": 2, "dummy": 0},
            "options": {"output": str(output)},
        }
    )

    report = run_drc(str(output), "sky130")
    checked = set(report["coverage"]["rules_checked"])

    assert report["status"] == "clean", report["rule_counts"]
    assert {rule for rule in NEW_RULES if rule in checked} == checked_by
