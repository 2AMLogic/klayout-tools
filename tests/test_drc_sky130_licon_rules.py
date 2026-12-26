"""sky130 ``licon.2b`` / ``licon.2c`` / ``licon.2d`` / ``licon.15`` (issue #11358).

The precision-resistor slot spacing of ``sky130A.lydrc`` lines 364-366 and
the npc enclosure of a poly licon on line 392 (open_pdks ``f6eeac7d``),
through ``run_drc``. Each fixture names the source predicate it exercises.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.sky130_resistor_fixtures import (
    DIFF,
    INAPPLICABLE,
    NPC,
    OTHER_LICON_RULE,
    POLY,
    POLY_LICON_RULE,
    POLY_RS,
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

pytestmark = pytest.mark.usefixtures("pdk_isolation")

# licon.2b: <resistor licon>.edges.with_length(0.19).space(0.35, euclidian)
# licon.2c: published, two slotted_licon 0.51 um except across two 0.19um edges
# licon.2d: <resistor licon>.separation(licon.not(<resistor licon>), 0.51)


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
        ([slot(0, 0), slot(0, 2505)], 0),  # two short edges: licon.2b's 0.35um
        ([slot(0, 0, vertical=False), slot(2505, 0)], 1),  # short opposite long
        ([slot(0, 0, vertical=False), slot(2510, 0)], 0),  # exactly 0.51 um
    ],
    ids=[
        "long_edges_short",
        "long_edges_at",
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
    slots = (kdb.Region(end_to_end[0][1]) + kdb.Region(end_to_end[1][1])).merged()
    legacy_operand = slots.interacting(slots.edges().with_length(1998, 2003, False))

    assert legacy_operand.count() == slots.count() == 2
    assert outcomes(
        tmp_path, "licon2c_end_to_end", resistor(end_to_end), [SLOT_RULE]
    ) == {SLOT_RULE: ("checked", 0)}
    side_by_side = resistor([slot(0, 0), slot(695, 0)])
    assert outcomes(tmp_path, "licon2c_side_by_side", side_by_side, [SLOT_RULE]) == {
        SLOT_RULE: ("checked", 1)
    }


# licon.15: npc.enclosing(licon.and(poly), 0.1, euclidian)


@pytest.mark.parametrize(("by", "expected"), [(95, 4), (100, 0)])
def test_npc_encloses_a_poly_licon_by_01um(tmp_path, by, expected):
    boxes = [
        square(0, 0),
        (POLY, kdb.Box(-200, -200, 400, 400)),
        (NPC, kdb.Box(-by, -by, 170 + by, 170 + by)),
    ]

    assert outcomes(tmp_path, f"licon15_{by}", boxes, [POLY_LICON_RULE]) == {
        POLY_LICON_RULE: ("checked", expected)
    }


@pytest.mark.parametrize(
    "npc", [None, kdb.Box(5000, 5000, 6000, 6000)], ids=["layer_absent", "elsewhere"]
)
def test_a_poly_licon_without_npc_is_reported(tmp_path, npc):
    """A missing ``npc`` is the zero-margin ``licon.18`` ("Npc must enclose
    poly_licon") and is reported whole under licon.15, which asks 0.1um."""
    boxes = [square(0, 0), (POLY, kdb.Box(-200, -200, 400, 400))]
    if npc is not None:
        boxes.append((NPC, npc))
    report = run_boxes(tmp_path, f"licon15_none_{npc is not None}", boxes)
    findings = [v for v in report["violations"] if v["rule"] == POLY_LICON_RULE]

    assert POLY_LICON_RULE in report["coverage"]["rules_checked"]
    assert [v["polygon"] for v in findings] == [
        [[0, 0], [0, 170], [170, 170], [170, 0]]
    ]


def test_partially_covered_poly_licon_is_reported(tmp_path):
    boxes = [
        square(0, 0),
        (POLY, kdb.Box(-200, -200, 400, 400)),
        (NPC, kdb.Box(-100, -100, 85, 270)),  # the left half alone
    ]

    outcome = outcomes(tmp_path, "licon15_half", boxes, [POLY_LICON_RULE])

    assert outcome[POLY_LICON_RULE][0] == "checked"
    assert outcome[POLY_LICON_RULE][1] >= 1


def test_an_isolated_npc_and_a_diff_licon_are_not_poly_licon(tmp_path):
    """The operand is ``licon & poly``: an ``npc`` over poly with no licon
    (every transistor gate -- what the legacy ``licon.18`` line would report)
    and a licon on ``diff`` alone are both outside it."""
    isolated_npc = [
        (POLY, kdb.Box(-200, -200, 400, 400)),
        (NPC, kdb.Box(-100, -100, 270, 270)),
    ]
    diff_licon = [
        square(0, 0),
        (DIFF, kdb.Box(-200, -200, 400, 400)),
        (POLY, kdb.Box(5000, 0, 6000, 1000)),  # poly elsewhere, not under it
    ]
    assert outcomes(
        tmp_path, "licon15_isolated_npc", isolated_npc, [POLY_LICON_RULE]
    ) == {
        POLY_LICON_RULE: INAPPLICABLE  # no licon anywhere: nothing to enclose
    }
    assert outcomes(tmp_path, "licon15_diff_licon", diff_licon, [POLY_LICON_RULE]) == {
        POLY_LICON_RULE: ("checked", 0)
    }
