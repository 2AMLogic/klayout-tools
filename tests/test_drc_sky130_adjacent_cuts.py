"""sky130 `li.5` / `licon.7` / `m1.5`: the contact-level two-adjacent-edges
enclosures (issue #10366).

Before it the deck held `li.5` and `licon.7` at a zero-margin floor and had no
`m1.5` rule, so a cut short on two sides that meet at a corner reported clean
while Magic and the PDK's KLayout runsets flag it. The fixtures below were run
through both runsets (open_pdks `f6eeac7d`, KLayout 0.30.12):
`sky130A_mr.drc` reports `li.5` / `m1.5` on the violating layouts and nothing
on the passing ones, and `sky130A.lydrc` (its `FEOL` group switched on) does
the same for `licon.7`.

`licon.7` is checked on its published scope -- isolated tap, outside
`areaid:ce` -- which is narrower than `sky130A.lydrc`'s expression: that one
measures every tap and reports the PDK's own SRAM macros and RF FETs, all in
taps butted against diffusion.

A separate file rather than more of `tests/test_drc.py`, which sits at its
file-size ceiling.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.decks import get_deck
from klayout_tools.decks.sky130 import UNMODELED_RULES
from klayout_tools.drc import (
    INAPPLICABLE_REASON_EMPTY_CHECKED_REGION,
    DrcError,
    run_drc,
)
from klayout_tools.drc_via_side_overlap import validate_via_side_overlap

REPO_ROOT = Path(__file__).resolve().parent.parent

LICON, LI1, MCON, MET1, TAP = (66, 44), (67, 20), (67, 44), (68, 20), (65, 44)
DIFF = (65, 20)
AREAID_CE = (81, 2)
CUT = 170  # licon.1 / ct.1 fixed cut size, dbu

LI5 = "li1.enclosing_adjacent.licon1.1"
LICON7 = "tap.enclosing_adjacent.licon.1"
M15 = "met1.enclosing_adjacent.mcon.1"

# (rule id, conductor, cut, threshold dbu, official id, source file)
_RULES = [
    (LI5, LI1, LICON, 80, "li.5", "checks/tech-files/sky130A_mr.drc"),
    (LICON7, TAP, LICON, 120, "licon.7", "sky130/klayout/sky130.lydrc"),
    (M15, MET1, MCON, 60, "m1.5", "checks/tech-files/sky130A_mr.drc"),
]
_RULE_IDS = [row[0] for row in _RULES]


def _write(path: Path, shapes: dict) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for pair, items in shapes.items():
        index = layout.layer(*pair)
        for item in items:
            top.shapes(index).insert(item)
    layout.write(str(path))
    return str(path)


def _cut_in(conductor, cut, margins) -> dict:
    """One cut at the origin; ``margins`` = (left, bottom, right, top)."""
    left, bottom, right, top = margins
    return {
        cut: [kdb.Box(0, 0, CUT, CUT)],
        conductor: [kdb.Box(-left, -bottom, CUT + right, CUT + top)],
    }


@pytest.mark.parametrize(
    ("rule_id", "conductor", "cut", "thr"), [row[:4] for row in _RULES], ids=_RULE_IDS
)
@pytest.mark.parametrize(
    ("label", "margins", "violations"),
    [
        ("two adjacent sides short", ("L", "L", "S", "S"), 1),
        ("two adjacent sides flush", ("L", "L", "0", "0"), 1),
        ("two opposite sides short", ("L", "S", "L", "S"), 0),
        ("two opposite sides flush", ("0", "L", "0", "L"), 0),
        ("one side short", ("L", "L", "L", "S"), 0),
        ("all sides short", ("S", "S", "S", "S"), 1),
        ("three sides short", ("L", "S", "S", "S"), 1),
        ("all sides at the margin", ("L", "L", "L", "L"), 0),
    ],
)
def test_adjacent_cut_rule(
    tmp_path, rule_id, conductor, cut, thr, label, margins, violations
):
    """A cut is a finding when two sides meeting at a corner are both enclosed
    by less than the margin -- a flush edge included -- and legal with one
    short side or two opposite short sides. One finding per cut."""
    values = {"L": thr, "S": thr - 5, "0": 0}
    shapes = _cut_in(conductor, cut, tuple(values[m] for m in margins))
    path = _write(tmp_path / "cut.gds", shapes)

    report = run_drc(path, "sky130", rules=[rule_id])

    assert report["violation_count"] == violations, label
    assert report["rule_counts"] == ({rule_id: 1} if violations else {})


# The issue's three reproducer classes: a 0.17 um cut in a strip narrow enough
# that both of its sides are short (li 0.20 um -> 0.015, met1 0.26 um ->
# 0.045, tap 0.34 um -> 0.085). Mid-strip that is two opposite short sides,
# which is legal; at the strip's end a third, adjacent side is short too.
_STRIPS = [
    (LI5, {LI1: 15}),
    (M15, {MET1: 45}),
    (LICON7, {TAP: 85, LI1: 200}),  # li1 lands the licon (li1.enclosing.licon1.1)
]
_CUT_OF = {LI5: LICON, M15: MCON, LICON7: LICON}


def _strip(rule_id: str, sides: dict, bottom: int, right_extra: int = 0) -> dict:
    """The cut in vertical strips: each side margin per layer, ``bottom`` the
    end enclosure of the checked conductor (other layers get 0.2 um more)."""
    checked = next(iter(sides))
    shapes: dict = {_CUT_OF[rule_id]: [kdb.Box(0, 0, CUT, CUT)]}
    for layer, side in sides.items():
        end = bottom if layer == checked else bottom + 200
        shapes[layer] = [kdb.Box(-side, -end, CUT + side + right_extra, 1000)]
    return shapes


@pytest.mark.parametrize(("rule_id", "sides"), _STRIPS, ids=[s[0] for s in _STRIPS])
def test_issue_reproducers_under_the_full_deck(tmp_path, rule_id, sides):
    """Run with every rule on, so "passes" means the whole deck is clean and
    "fails" means the new rule alone reports the cut."""
    side = next(iter(sides.values()))

    at_end = run_drc(
        _write(tmp_path / "end.gds", _strip(rule_id, sides, bottom=side)), "sky130"
    )
    assert at_end["rule_counts"] == {rule_id: 1}
    (violation,) = at_end["violations"]
    assert violation["check"] == "enclosing_adjacent"

    mid_strip = run_drc(
        _write(tmp_path / "mid.gds", _strip(rule_id, sides, bottom=500)), "sky130"
    )
    assert mid_strip["status"] == "clean", "two opposite short sides are legal"
    assert rule_id in mid_strip["coverage"]["rules_checked"]

    one_side = run_drc(
        _write(tmp_path / "one.gds", _strip(rule_id, sides, 500, right_extra=800)),
        "sky130",
    )
    assert one_side["status"] == "clean", "one short side is legal"


@pytest.mark.parametrize(
    ("rule_id", "conductor", "cut", "thr"), [row[:4] for row in _RULES], ids=_RULE_IDS
)
def test_core_cuts_are_outside_the_rules(tmp_path, rule_id, conductor, cut, thr):
    """All three are periphery rules (flag P). `sky130A_mr.drc` reads
    `licon.not(areaid_ce)` / `mcon.not(areaid_ce)` for `li.5` and `m1.5`, and
    `licon.7` gets the same operand, so a cut inside `areaid:ce` is exempt."""
    shapes = _cut_in(conductor, cut, (thr, thr, 0, 0))
    periphery = _write(tmp_path / "periphery.gds", shapes)
    shapes[AREAID_CE] = [kdb.Box(-1000, -1000, 1000, 1000)]
    core = _write(tmp_path / "core.gds", shapes)

    assert run_drc(periphery, "sky130", rules=[rule_id])["rule_counts"] == {rule_id: 1}
    assert run_drc(core, "sky130", rules=[rule_id])["rule_counts"] == {}
    rule = next(r for r in get_deck("sky130") if r.id == rule_id)
    assert rule.other_layer_subtract == (AREAID_CE,)


def _tap_with_end_cut(x: int) -> dict:
    """A 0.34 um tap strip at ``x`` with a cut 0.085 um from its end and from
    both of its sides: two adjacent short sides."""
    return {
        LICON: [kdb.Box(x, 0, x + CUT, CUT)],
        TAP: [kdb.Box(x - 85, -85, x + CUT + 85, 1000)],
    }


def test_licon7_is_checked_on_isolated_tap_only(tmp_path):
    """`licon.7` is published for isolated tap. A tap butted against diffusion
    is outside it: the end cut that is a finding in a tap standing alone is
    not one when diff abuts that tap, and a layout whose taps are all butted
    grades the rule inapplicable rather than checked."""
    isolated, butted = _tap_with_end_cut(0), _tap_with_end_cut(5000)
    diff = kdb.Box(5000 + CUT + 85, -85, 5000 + CUT + 800, 1000)  # shares an edge

    alone = run_drc(_write(tmp_path / "alone.gds", butted), "sky130", rules=[LICON7])
    assert alone["rule_counts"] == {LICON7: 1}

    butted[DIFF] = [diff]
    only_butted = run_drc(
        _write(tmp_path / "butted.gds", butted), "sky130", rules=[LICON7]
    )
    assert only_butted["rule_counts"] == {}
    assert only_butted["coverage"]["inapplicable"] == [
        {"id": LICON7, "reason": INAPPLICABLE_REASON_EMPTY_CHECKED_REGION}
    ]

    both = {layer: isolated.get(layer, []) + butted.get(layer, []) for layer in butted}
    mixed = run_drc(_write(tmp_path / "mixed.gds", both), "sky130", rules=[LICON7])
    assert mixed["rule_counts"] == {LICON7: 1}
    (violation,) = mixed["violations"]
    assert violation["bbox"]["right"] == CUT, (
        "the isolated tap's cut, not the butted one"
    )
    assert LICON7 in mixed["coverage"]["rules_checked"]
    (note,) = mixed["coverage"]["approximated_rules"]
    assert (note["rule"], note["class"]) == (LICON7, "whole_polygon_selection")
    assert "approximated_rules" not in only_butted["coverage"]


# Taps that step along every side of the cut, 90 nm from part of each. No two
# of the four short segments of A touch, yet neither pair of opposite edges has
# a 120 nm span in common; in B two short segments meet at a corner, yet the
# rest of both pairs still does.
_STEPPED_A = (
    "(-90,-350;-90,90;-350,90;-350,260;90,260;90,520;"
    "260,520;260,80;520,80;520,-90;80,-90;80,-350)"
)
_STEPPED_B = "(-300,-300;-300,500;100,500;100,200;200,200;200,100;500,100;500,-300)"


@pytest.mark.parametrize(
    ("outline", "violations"), [(_STEPPED_A, 1), (_STEPPED_B, 0)], ids=["A", "B"]
)
def test_licon7_stepped_tap_follows_the_opposite_edge_form(
    tmp_path, outline, violations
):
    """`sky130.lydrc` passes a cut when one pair of opposite edges is clear of
    the margin along a common span. These are the verdicts it gives; "two
    short sides meeting at a corner" gives the reverse on both."""
    points = [p.split(",") for p in outline.strip("()").split(";")]
    shapes = {
        LICON: [kdb.Box(0, 0, CUT, CUT)],
        LI1: [kdb.Box(-200, -200, 370, 370)],
        TAP: [kdb.Polygon([kdb.Point(int(x), int(y)) for x, y in points])],
    }

    report = run_drc(_write(tmp_path / "stepped.gds", shapes), "sky130")

    assert report["rule_counts"].get(LICON7, 0) == violations
    assert LICON7 in report["coverage"]["rules_checked"]


@pytest.mark.parametrize(("left", "violations"), [(200, 0), (100, 1)])
def test_licon7_on_an_off_size_cut(tmp_path, left, violations):
    """The source pairs only edges 0.17 um apart, so it reports every wider cut.
    With no short edge that is `licon1.width.1`'s finding, not an enclosure one,
    and the deck drops it; with one short side the source's verdict stands."""
    wide = CUT + 20
    shapes = {
        LICON: [kdb.Box(0, 0, wide, wide)],
        TAP: [kdb.Box(-left, -200, wide + 200, wide + 200)],
    }

    report = run_drc(_write(tmp_path / "wide.gds", shapes), "sky130", rules=[LICON7])

    assert report["violation_count"] == violations


@pytest.mark.parametrize(
    "change", [{"check": "enclosing"}, {"opposite_pair_cut_dbu": 0}], ids=str
)
def test_unusable_opposite_pair_cut_is_rejected(change):
    rule = next(r for r in get_deck("sky130") if r.id == LICON7)

    with pytest.raises(DrcError, match=f"{LICON7}.*opposite_pair_cut_dbu"):
        validate_via_side_overlap(replace(rule, **change))


@pytest.mark.parametrize(
    ("top", "right", "corner"), [(200, 200, False), (30, 30, True)]
)
def test_partly_escaping_cut(tmp_path, top, right, corner):
    """Containment always flags the escape on the left. Two short edges
    meeting at the top right also trigger li.5."""
    shapes = _cut_in(LI1, LICON, (-20, 200, right, top))
    report = run_drc(_write(tmp_path / "escape.gds", shapes), "sky130")

    expected = {"li1.enclosing.licon1.1": 1}
    if corner:
        expected[LI5] = 1
    assert report["rule_counts"] == expected
    assert LI5 in report["coverage"]["rules_checked"]


@pytest.mark.parametrize(
    ("rule_id", "conductor", "cut", "thr", "official", "source"),
    _RULES,
    ids=_RULE_IDS,
)
def test_rules_cite_their_source_and_leave_the_unmodeled_list(
    rule_id, conductor, cut, thr, official, source
):
    rule = next(r for r in get_deck("sky130") if r.id == rule_id)

    assert (rule.check, rule.layer, rule.other_layer) == (
        "enclosing_adjacent",
        conductor,
        cut,
    )
    assert rule.threshold_dbu == thr
    assert rule.provenance is not None
    assert (rule.provenance.rule_id, rule.provenance.source_path) == (official, source)
    assert official not in UNMODELED_RULES


_P_AND_R = REPO_ROOT / "tests" / "corpus" / "place_and_route"
_CORPUS = [
    *sorted((REPO_ROOT / "tests" / "corpus" / "sky130").glob("*.gds")),
    _P_AND_R / "gcd.gds.gz",
    _P_AND_R / "gcd-pdn.gds.gz",  # the one corpus layout that draws tap
]


@pytest.mark.parametrize("layout_path", _CORPUS, ids=[p.name for p in _CORPUS])
def test_corpus_has_no_adjacent_cut_or_diff_tap_angle_findings(layout_path: Path):
    """The foundry standard cells and the OpenROAD-routed GCD macros are legal
    layout: none of the rules #10366 added or tightened may fire on them, and
    the enclosure rules must have run rather than been skipped."""
    rules = [*_RULE_IDS, "diff.angle.1", "diff.angle.2", "tap.angle.1", "tap.angle.2"]

    report = run_drc(str(layout_path), "sky130", rules=rules)

    assert report["rule_counts"] == {}
    checked = set(report["coverage"]["rules_checked"])
    assert {LI5, M15} <= checked
    assert (LICON7 in checked) == (layout_path.name == "gcd-pdn.gds.gz")
