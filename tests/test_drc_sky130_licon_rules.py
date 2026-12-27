"""sky130 ``licon.2b`` / ``licon.2c`` / ``licon.2d`` (issue #11358).

The precision-resistor slot spacing of ``sky130A.lydrc`` lines 364-366
(open_pdks ``f6eeac7d``), through ``run_drc``. Each fixture names the source
predicate it exercises.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.sky130_resistor_fixtures import (
    INAPPLICABLE,
    LICON,
    NPC,
    OTHER_LICON_RULE,
    POLY,
    POLY_RS,
    PSDM,
    RPM,
    SHORT_EDGE_RULE,
    SLOT_RULE,
    SLOT_RULES,
    URPM,
    outcomes,
    resistor,
    run_boxes,
    slot,
    square,
)
from klayout_tools.drc import list_deck_rules, run_drc

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# licon.2b: <resistor licon>.edges.with_length(0.19).space(0.35, euclidian)
# licon.2c: published, two slotted_licon 0.51 um except across two 0.19um edges
# licon.2d: <resistor licon>.separation(licon.not(<resistor licon>), 0.51), and
#           published, a slot 0.51 um from a square licon inside the body too


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (slot(0, 2345), 1),  # end to end, 5 nm short
        (slot(0, 2350), 0),  # end to end, exactly 0.35 um
        (slot(695, 0), 0),  # side by side: the long edges face, not 2b
    ],
    ids=["end_to_end_short", "end_to_end_at", "side_by_side"],
)
def test_slot_short_edges_keep_035um_apart(tmp_path, second, expected):
    boxes = resistor([slot(0, 0), second])

    assert outcomes(
        tmp_path, f"licon2b_{expected}_{second[1].bottom}", boxes, [SHORT_EDGE_RULE]
    ) == {SHORT_EDGE_RULE: ("checked", expected)}


def test_one_slot_gives_the_short_edge_rule_something_to_measure(tmp_path):
    boxes = resistor([slot(0, 0)])

    assert outcomes(tmp_path, "licon2b_one_slot", boxes, [SHORT_EDGE_RULE]) == {
        SHORT_EDGE_RULE: ("checked", 0)
    }


@pytest.mark.parametrize("slot_first", [True, False], ids=["first", "last"])
def test_a_190nm_edge_in_any_top_cell_keeps_licon_2b_checked(tmp_path, slot_first):
    layout = kdb.Layout()
    layout.dbu = 0.001
    cuts = [slot(0, 0), square(0, 0)]
    for name, cut in zip("AB", cuts if slot_first else cuts[::-1], strict=True):
        top = layout.create_cell(name)
        for layer, box in resistor([cut]):
            top.shapes(layout.layer(*layer)).insert(box)
    path = tmp_path / "two_tops.gds"
    layout.write(str(path))

    report = run_drc(str(path), "sky130", rules=[SHORT_EDGE_RULE])

    assert report["coverage"]["rules_checked"] == [SHORT_EDGE_RULE]


def test_whole_poly_polygon_selects_the_resistor_licon(tmp_path):
    """``poly.interacting(poly_rs)`` keeps the whole poly polygon: a slot at
    the far end of a body whose near half alone carries ``poly_rs`` is a
    resistor slot, so two such slots 0.345um apart fail licon.2b."""
    body = kdb.Box(0, 0, 6000, 6000)
    boxes = resistor(
        [slot(4000, 500), slot(4000, 2845)], poly_rs=kdb.Box(0, 0, 3000, 6000)
    )
    boxes[0] = (POLY, body)

    assert outcomes(tmp_path, "licon2b_partial_poly_rs", boxes, [SHORT_EDGE_RULE]) == {
        SHORT_EDGE_RULE: ("checked", 1)
    }


@pytest.mark.parametrize(
    ("slots", "expected"),
    [
        ([slot(0, 0), slot(695, 0)], 1),  # side by side: long edges, 5 nm short
        ([slot(0, 0), slot(700, 0)], 0),  # side by side, exactly 0.51 um
        (
            [slot(95, 0), slot(-190, 2501)],
            1,
        ),  # short and long pairs share a point marker
        ([slot(0, 0), slot(690, 1910)], 1),  # 500 nm gap, long sides overlap 90 nm
        ([slot(0, 0), slot(120, 2505)], 0),  # 505 nm gap, short ends overlap 70 nm
        ([slot(0, 0), slot(0, 2505)], 0),  # two short edges: licon.2b's 0.35um
        ([slot(0, 0, vertical=False), slot(2505, 0)], 1),  # short opposite long
        ([slot(0, 0, vertical=False), slot(2510, 0)], 0),  # exactly 0.51 um
    ],
    ids=[
        "long_edges_short",
        "long_edges_at",
        "shared_corner_marker",
        "staggered_long_edges",
        "staggered_short_edges",
        "short_edges",
        "corner_short",
        "corner_at",
    ],
)
def test_slots_keep_051um_apart_except_across_their_short_edges(
    tmp_path, slots, expected
):
    name = f"licon2c_{expected}_{slots[1][1].left}_{slots[1][1].bottom}"

    assert outcomes(tmp_path, name, resistor(slots), [SLOT_RULE])[SLOT_RULE] == (
        "checked",
        expected,
    )


@pytest.mark.parametrize("rpm_in_gap_only", ["none", "l_shape", "inside_gap"])
def test_slot_waiver_reaches_only_the_pair_drawn_by_the_waived_cell(
    tmp_path, rpm_in_gap_only
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    finger = layout.create_cell("FINGER")
    gap_only = layout.create_cell("GAP_ONLY")
    licon = layout.layer(*LICON)
    finger.shapes(licon).insert(slot(0, 0)[1])
    top.insert(
        kdb.CellInstArray(
            finger.cell_index(), kdb.Trans(), kdb.Vector(695, 0), kdb.Vector(), 2, 1
        )
    )
    top.insert(kdb.CellInstArray(gap_only.cell_index(), kdb.Trans()))

    for x in (0, 10_000):
        cuts = [slot(x, 0), slot(x + 695, 0)]
        context = resistor(cuts)[:3]
        poly = context[0][1]
        for layer, box in [
            *context,
            (NPC, poly.enlarged(200)),
            (PSDM, poly.enlarged(200)),
            *(((67, 20), cut.enlarged(80)) for _, cut in cuts),
        ]:
            top.shapes(layout.layer(*layer)).insert(box)
        if x:
            for _, cut in cuts:
                gap_only.shapes(licon).insert(cut)

    rpm = gap_only.shapes(layout.layer(*RPM))
    if rpm_in_gap_only == "l_shape":
        rpm.insert(
            kdb.Polygon(
                [
                    kdb.Point(x, y)
                    for x, y in [
                        (-150, -150),
                        (1030, -150),
                        (1030, -100),
                        (-100, -100),
                        (-100, 2150),
                        (-150, 2150),
                    ]
                ]
            )
        )
    elif rpm_in_gap_only == "inside_gap":
        rpm.insert(kdb.Box(300, 0, 400, 2000))
        rpm.insert(kdb.Box(0, -100, 900, -50))

    path = tmp_path / "slots.gds"
    layout.write(str(path))
    waiver_path = tmp_path / "waivers.json"
    waiver = {
        "cell": "GAP_ONLY",
        "rule": SLOT_RULE,
        "justification": "spacing of this cell's own slots",
    }
    waiver_path.write_text(json.dumps({"waivers": [waiver]}))

    unwaived = run_drc(str(path), "sky130")
    assert unwaived["rule_counts"] == {SLOT_RULE: 2}

    report = run_drc(str(path), "sky130", waivers_file=str(waiver_path))
    assert report["status"] == "violations"
    assert report["rule_counts"] == {SLOT_RULE: 1}
    (finding,) = report["violations"]
    assert finding["bbox"] == {"left": 190, "bottom": 0, "right": 695, "top": 2000}
    assert (finding["source_cell"], finding["source_path"]) == (None, None)
    assert report["waived_count"] == 1
    (waived,) = report["waived"]
    assert waived["bbox"]["left"] == 10_190
    assert (waived["source_cell"], waived["source_path"]) == ("GAP_ONLY", ["GAP_ONLY"])


@pytest.mark.parametrize("clip_in_module", [True, False], ids=["common_owner", "split"])
@pytest.mark.parametrize(
    ("rule", "first", "second", "marker"),
    [
        (
            SLOT_RULE,
            kdb.Box(0, 0, 240, 2000),
            slot(695, 0)[1],
            kdb.Box(-300, -300, 190, 2300),
        ),
        (
            SHORT_EDGE_RULE,
            kdb.Box(0, 0, 190, 2050),
            slot(0, 2345)[1],
            kdb.Box(-300, -300, 490, 2000),
        ),
        (
            OTHER_LICON_RULE,
            kdb.Box(0, 0, 240, 2000),
            square(695, 500)[1],
            kdb.Box(-300, -300, 190, 2300),
        ),
    ],
    ids=["slot_slot", "short_edges", "slot_cut_by_rpm"],
)
def test_spacing_attribution_includes_the_clip_boundary(
    tmp_path, clip_in_module, rule, first, second, marker
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    module = layout.create_cell("MODULE")
    cuts = layout.create_cell("CUTS")
    clip = layout.create_cell("CLIP")
    top.insert(kdb.CellInstArray(module.cell_index(), kdb.Trans()))
    module.insert(kdb.CellInstArray(cuts.cell_index(), kdb.Trans()))
    clip_parent = module if clip_in_module else top
    clip_parent.insert(kdb.CellInstArray(clip.cell_index(), kdb.Trans()))

    licon = cuts.shapes(layout.layer(*LICON))
    licon.insert(first)
    licon.insert(second)
    body = (first + second).enlarged(400)
    for layer in (POLY, POLY_RS):
        top.shapes(layout.layer(*layer)).insert(body)
    rpm_index = layout.layer(*RPM)
    clip.shapes(rpm_index).insert(marker)
    if rule != OTHER_LICON_RULE:
        rpm = top.shapes(rpm_index)
        rpm.insert(second.enlarged(100))
        # An internal boundary can coincide with the measured edge without
        # supplying any of it to the merged RPM layer.
        rpm.insert(second)

    path = tmp_path / "clipped.gds"
    layout.write(str(path))
    report = run_drc(str(path), "sky130", rules=[rule])

    (finding,) = report["violations"]
    if rule == OTHER_LICON_RULE:
        # The clip leaves a strip of the first cut outside the operand. The
        # clip draws both sides of that zero-gap marker, with opposite directions.
        assert finding["bbox"]["left"] == finding["bbox"]["right"] == 190
        expected_path = ["MODULE", "CLIP"] if clip_in_module else ["CLIP"]
    else:
        expected_path = ["MODULE"] if clip_in_module else None
    assert finding["source_path"] == expected_path
    assert finding["source_cell"] == (expected_path[-1] if expected_path else None)


@pytest.mark.parametrize("dbu", [0.001, 0.005], ids=["1nm", "5nm"])
@pytest.mark.parametrize(
    ("width", "gap", "expected"),
    [
        (185, 345, SLOT_RULE),
        (185, 400, SLOT_RULE),
        (190, 345, SHORT_EDGE_RULE),
        (190, 400, None),
        (195, 345, SLOT_RULE),
    ],
)
def test_only_exact_190nm_slot_ends_get_the_short_edge_rule(
    tmp_path, dbu, width, gap, expected
):
    # Every dimension is representable at both DBUs.
    cuts = [(LICON, kdb.Box(0, y, width, y + 2000)) for y in (0, 2000 + gap)]
    rules = [SHORT_EDGE_RULE, SLOT_RULE]
    report = run_boxes(tmp_path, "exact_length", resistor(cuts), dbu=dbu, rules=rules)

    # An off-width slot has no 0.19um edge, so licon.2b measures nothing.
    checked = set(rules) if width == 190 else {SLOT_RULE}
    assert set(report["coverage"]["rules_checked"]) == checked
    assert report["rule_counts"] == ({expected: 1} if expected else {})


@pytest.mark.parametrize("gap", [505, 510])
def test_slot_keeps_051um_from_an_ordinary_licon(tmp_path, gap):
    """A 0.17 um square licon on poly outside the resistor (beyond ``rpm``):
    0.505um from the slot fails licon.2d and 0.51um passes. The square is no
    slot, so licon.2c has nothing to say."""
    boxes = [
        (POLY, kdb.Box(-300, -300, 190 + 510 + 170 + 300, 2300)),
        (POLY_RS, kdb.Box(-300, -300, 490, 2300)),
        (RPM, kdb.Box(-500, -500, 690, 2500)),
        slot(0, 0),
        square(190 + gap, 500),
    ]
    rules = [OTHER_LICON_RULE, SLOT_RULE]

    assert outcomes(tmp_path, f"licon2d_{gap}", boxes, rules) == {
        OTHER_LICON_RULE: ("checked", 1 if gap == 505 else 0),
        SLOT_RULE: ("checked", 0),
    }


def test_squares_in_the_marked_body_are_no_slots(tmp_path):
    """Two 0.17 um licons 0.4um apart under ``rpm``: neither is a
    ``slotted_licon`` or has a 0.19um edge, so licon.2b and licon.2c measure
    nothing and licon.2d has no finding."""
    boxes = resistor([square(0, 0), square(570, 0)])

    assert outcomes(tmp_path, "licon2_squares", boxes, SLOT_RULES) == {
        SHORT_EDGE_RULE: INAPPLICABLE,
        SLOT_RULE: INAPPLICABLE,
        OTHER_LICON_RULE: ("checked", 0),
    }
    alone = run_boxes(tmp_path, "licon2b_squares", boxes, rules=[SHORT_EDGE_RULE])
    assert alone["status"] == "not_checked"
    assert {
        "id": SHORT_EDGE_RULE,
        "reason": "inapplicable_empty_checked_region",
    } in alone["coverage"]["inapplicable"]
    full_deck = run_boxes(tmp_path, "licon2_squares_all", boxes)["rule_counts"]
    assert not [rule for rule in full_deck if rule.startswith("licon.slot")]


@pytest.mark.parametrize("gap", [505, 510])
def test_slot_keeps_051um_from_a_square_licon_in_the_marked_body(tmp_path, gap):
    """The published slot-to-square rule inside the marker, where the square
    is itself a resistor licon: licon.2d, not the slot-to-slot licon.2c."""
    boxes = resistor([slot(0, 0), square(190 + gap, 500)])
    rules = [OTHER_LICON_RULE, SLOT_RULE]

    assert outcomes(tmp_path, f"licon2d_inside_{gap}", boxes, rules) == {
        OTHER_LICON_RULE: ("checked", 1 if gap == 505 else 0),
        SLOT_RULE: ("checked", 0),
    }


@pytest.mark.parametrize("gap", [480, 540])
@pytest.mark.parametrize("dbu", [0.001, 0.06], ids=["1nm", "60nm"])
def test_a_half_unit_limit_rounds_up(tmp_path, dbu, gap):
    """0.51um is 8.5 units of a 60 nm database unit: KLayout DRC measures 9,
    so a 480 nm (8 unit) gap still fails and 540 nm passes."""
    cuts = [(LICON, kdb.Box(x, 0, x + 180, 180)) for x in (0, 180 + gap)]
    boxes = [
        (POLY, kdb.Box(-300, -300, 1200, 480)),
        (POLY_RS, kdb.Box(-300, -300, 420, 480)),
        (RPM, kdb.Box(-480, -480, 420, 660)),  # the first licon only
        *cuts,
    ]
    report = run_boxes(
        tmp_path, "licon2d_dbu", boxes, dbu=dbu, rules=[OTHER_LICON_RULE]
    )

    assert report["coverage"]["rules_checked"] == [OTHER_LICON_RULE]
    assert report["rule_counts"] == ({OTHER_LICON_RULE: 1} if gap == 480 else {})


def test_list_rules_names_the_slot_length():
    by_id = {r["id"]: r.get("operand", {}) for r in list_deck_rules("sky130")["rules"]}

    assert by_id[SLOT_RULE]["slot_length_um"] == 2.0
    assert by_id[OTHER_LICON_RULE]["slot_length_um"] == 2.0
    assert "slot_length_um" not in by_id[SHORT_EDGE_RULE]


def test_a_second_slot_is_not_the_other_licon(tmp_path):
    """Both slots are the operand, so ``licon.not(<resistor licon>)`` is
    empty: licon.2d stays quiet and leaves the pair to licon.2c."""
    boxes = resistor([slot(0, 0), slot(695, 0)])
    rules = [OTHER_LICON_RULE, SLOT_RULE]

    assert outcomes(tmp_path, "licon2d_two_slots", boxes, rules) == {
        OTHER_LICON_RULE: ("checked", 0),
        SLOT_RULE: ("checked", 1),
    }


@pytest.mark.parametrize(
    "boxes",
    [
        # Two 0.17 um licons 0.1um apart on plain poly: no rpm.
        [square(0, 0), square(270, 0), (POLY, kdb.Box(-300, -300, 800, 500))],
        # An xhigh resistor under urpm alone.
        resistor([slot(0, 500), slot(0, 2845)], marker=URPM),
    ],
    ids=["ordinary_licon", "urpmresistor"],
)
def test_licon_without_rpm_is_outside_licon_2(tmp_path, boxes):
    """The legacy predicate is clipped by ``rpm``: licon on plain poly, and a
    slot under ``urpm`` alone, are outside licon.2b/.2c/.2d."""
    assert outcomes(tmp_path, "licon2_outside", boxes, SLOT_RULES) == dict.fromkeys(
        SLOT_RULES, INAPPLICABLE
    )


def test_licon_2c_follows_the_published_text_over_the_legacy_line(tmp_path):
    """The legacy ``licon.2c`` operand is ``licon.interacting(<2.0um edges>)``
    -- every slot, each touching its own long edges -- separated from the
    resistor licon with no exemption for the pair of 0.19um edges. The
    published rule is "except for rule licon.2b", which this deck enforces:
    two slots end to end 0.4um apart are clean here (licon.2b holds at
    0.35um) and side by side 0.505um apart are a finding."""
    end_to_end = [slot(0, 0), slot(0, 2400)]
    assert outcomes(
        tmp_path, "licon2c_end_to_end", resistor(end_to_end), [SLOT_RULE]
    ) == {SLOT_RULE: ("checked", 0)}
    side_by_side = resistor([slot(0, 0), slot(695, 0)])
    assert outcomes(tmp_path, "licon2c_side_by_side", side_by_side, [SLOT_RULE]) == {
        SLOT_RULE: ("checked", 1)
    }


@pytest.mark.parametrize(
    ("second", "rule", "unshielded"),
    [(slot(695, 0), SLOT_RULE, 2), (square(695, 500), OTHER_LICON_RULE, 1)],
    ids=["slot_slot", "slot_square"],
)
def test_the_legacy_licon_2c_separation_misses_these_pairs(
    tmp_path, second, rule, unshielded
):
    """Both cuts 0.505um apart inside the marked poly. The legacy separation's
    second operand holds the slot itself, so default edge shielding leaves no
    marker (unshielded it would), while this deck reports the pair."""
    cuts = [slot(0, 0), second]
    resistor_licon = kdb.Region([box for _, box in cuts]).merged()
    slots = resistor_licon.interacting(resistor_licon.edges().with_length(2000, False))

    assert slots.separation_check(resistor_licon, 510).count() == 0
    assert (
        slots.separation_check(resistor_licon, 510, shielded=False).count()
        == unshielded
    )
    assert outcomes(tmp_path, f"legacy_{rule}", resistor(cuts), [rule]) == {
        rule: ("checked", 1)
    }


def test_licon_2b_declares_that_it_spaces_any_190nm_edge(tmp_path):
    """Two 0.19 x 1.0um contacts are no published ``slotted_licon``, yet their
    ends are spaced as on the legacy line, and the report says so."""
    cuts = [(LICON, kdb.Box(0, y, 190, y + 1000)) for y in (0, 1345)]

    report = run_boxes(
        tmp_path, "licon2b_short_cuts", resistor(cuts), rules=[SHORT_EDGE_RULE]
    )

    assert report["rule_counts"] == {SHORT_EDGE_RULE: 1}
    (note,) = report["coverage"]["approximated_rules"]
    assert (note["rule"], note["class"]) == (SHORT_EDGE_RULE, "source_operand")
