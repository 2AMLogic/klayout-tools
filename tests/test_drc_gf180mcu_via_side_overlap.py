"""gf180mcu's conditional via side overlap, ``Vn.3d``/``Vn.4c`` (issue #10348).

``rule_decks/via.rb``: "If metalN overlap viaN by < 0.04um on one side,
adjacent metalN edges overlap. : 0.06µm" -- no metal-width condition. The
curated deck lists neither id as unmodeled any more; eight
``check="via_side_overlap"`` rules transcribe them for Via1-Via4 on both
metals of each cut.

The margin fixture is the issue's, run at every via level: one 0.26 um
square via, each metal drawn as a box with margins ordered left, bottom,
right, top, and the other metal at 0.2 um on every side where the row names
one metal. The expected markers are what the unmodified runset reports
(the last test re-runs it where a ``klayout`` binary and a gf180mcuD
install are available).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import klayout.db as kdb
import klayout.rdb as rdb
import pytest

from klayout_tools.decks import DrcRule
from klayout_tools.decks.gf180mcu import DECK, UNMODELED_RULES
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.drc_via_side_overlap import (
    ViaSideOverlapSpec,
    validate_via_side_overlap,
)

#: via level -> (Via layer, metal below, its layer, metal above, its layer).
_STACK = {
    1: ((35, 0), "metal1", (34, 0), "metal2", (36, 0)),
    2: ((38, 0), "metal2", (36, 0), "metal3", (42, 0)),
    3: ((40, 0), "metal3", (42, 0), "metal4", (46, 0)),
    4: ((41, 0), "metal4", (46, 0), "metal5", (81, 0)),
}
_WIDE = (0.2, 0.2, 0.2, 0.2)
#: (margins of the metal under test, the other metal's margins, markers per
#: side, what the row pins). Margins are in um, left/bottom/right/top.
_ROWS = [
    ((0.015, 0.05, 0.2, 0.2), _WIDE, {"below": 1}, "adjacent side under 0.06"),
    (_WIDE, (0.015, 0.05, 0.2, 0.2), {"above": 1}, "adjacent side under 0.06"),
    (
        (0.015, 0.035, 0.2, 0.2),
        (0.015, 0.035, 0.2, 0.2),
        {"below": 1, "above": 1},
        "corner: two adjacent triggering sides",
    ),
    ((0.015, 0.2, 0.035, 0.2), (0.015, 0.2, 0.035, 0.2), {}, "opposite sides"),
    ((0.015, 0.06, 0.2, 0.2), (0.015, 0.06, 0.2, 0.2), {}, "adjacent side at 0.06"),
    ((0.04, 0.05, 0.2, 0.2), (0.04, 0.05, 0.2, 0.2), {}, "trigger at 0.04"),
    (
        (0.015, 0.01, 0.1, 0.055),
        _WIDE,
        {"below": 2},
        "triggering corner with a short adjacent side: the cut and the strip",
    ),
    (
        (0.0, 0.04, 0.04, 0.039),
        (0.061, 0.061, 0.045, 0.039),
        {"below": 1, "above": 1},
        "triggering corner with both adjacent sides short: the OR joins all three",
    ),
]
_CUT_BBOX = {"left": 0, "bottom": 0, "right": 260, "top": 260}
_LEVELS = pytest.mark.parametrize("level", sorted(_STACK))
_DBUS = pytest.mark.parametrize("dbu", [0.001, 0.0005, 0.005])


def _rule_id(level: int, side: str) -> str:
    metal = _STACK[level][1 if side == "below" else 3]
    return f"{metal}.via_side_overlap.via{level}.1"


def _expected(level: int, markers: dict[str, int]) -> dict[str, int]:
    return {_rule_id(level, side): count for side, count in markers.items()}


def _gds(level: int, below, above, path: Path, dbu: float = 0.001) -> str:
    via, _, lower_layer, _, upper_layer = _STACK[level]
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    side = round(0.26 / dbu)
    top.shapes(layout.layer(*via)).insert(kdb.Box(0, 0, side, side))
    for layer, margins in ((lower_layer, below), (upper_layer, above)):
        left, bottom, right, top_margin = (round(margin / dbu) for margin in margins)
        top.shapes(layout.layer(*layer)).insert(
            kdb.Box(-left, -bottom, side + right, side + top_margin)
        )
    layout.write(str(path))
    return str(path)


def _side_overlap(path: str) -> dict[str, int]:
    return run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])["rule_counts"]


def test_deck_transcribes_both_ids_on_every_via_level_and_metal():
    vias = {stack[0] for stack in _STACK.values()}
    rules = {
        rule.id: rule
        for rule in DECK
        if rule.check == "via_side_overlap" and rule.other_layer in vias
    }
    assert sorted(rules) == sorted(
        _rule_id(level, side) for level in _STACK for side in ("below", "above")
    )
    for level, (via, _, lower_layer, _, upper_layer) in _STACK.items():
        for side, metal_layer, suffix in (
            ("below", lower_layer, "3d"),
            ("above", upper_layer, "4c"),
        ):
            rule = rules[_rule_id(level, side)]
            assert (rule.layer, rule.other_layer) == (metal_layer, via)
            assert rule.threshold_dbu == 60  # 0.06 um on the adjacent sides
            assert rule.via_side_overlap_spec == ViaSideOverlapSpec(trigger_dbu=40)
            assert rule.provenance is not None
            assert rule.provenance.rule_id == f"V{level}.{suffix}"
            assert rule.provenance.source_path.endswith("rule_decks/via.rb")
    assert not {f"V{level}.{s}" for level in _STACK for s in ("3d", "4c")} & set(
        UNMODELED_RULES
    )
    # The narrow-line end-of-line companions stay untranscribed.
    assert {f"V{level}.{s}" for level in _STACK for s in ("3c", "4b")} <= set(
        UNMODELED_RULES
    )


@_LEVELS
@pytest.mark.parametrize(("below", "above", "markers", "case"), _ROWS)
def test_margin_fixture_matches_the_runset(
    tmp_path, level, below, above, markers, case
):
    path = _gds(level, below, above, tmp_path / "via.gds")
    report = run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])
    expected = _expected(level, markers)
    assert report["rule_counts"] == expected, case
    assert report["status"] == ("violations" if expected else "clean_partial")
    for violation in report["violations"]:
        assert violation["check"] == "via_side_overlap"
        assert violation["rule"] in expected
        assert violation["polygon"]


def test_marker_is_the_adjacent_side_shortfall_then_the_whole_cut(tmp_path):
    path = _gds(4, (0.015, 0.05, 0.2, 0.2), _WIDE, tmp_path / "via.gds")
    (violation,) = run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])[
        "violations"
    ]
    assert violation["rule"] == "metal4.via_side_overlap.via4.1"
    assert violation["layer"] == "Metal4"
    # The runset's `l1`: the strip between the cut's bottom side and the
    # Metal4 edge 0.05 um below it.
    assert violation["bbox"] == {"left": 0, "bottom": -50, "right": 260, "top": 0}
    assert {tuple(point) for point in violation["polygon"]} == {
        (0, -50),
        (0, 0),
        (260, 0),
        (260, -50),
    }

    path = _gds(
        4, (0.015, 0.035, 0.2, 0.2), (0.015, 0.035, 0.2, 0.2), tmp_path / "corner.gds"
    )
    report = run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])
    # The runset's `l2`: two adjacent triggering sides mark the whole cut,
    # once per metal.
    assert [(v["rule"], v["bbox"]) for v in report["violations"]] == [
        ("metal4.via_side_overlap.via4.1", _CUT_BBOX),
        ("metal5.via_side_overlap.via4.1", _CUT_BBOX),
    ]


def test_a_triggering_corner_and_a_short_adjacent_side_are_two_markers(tmp_path):
    # Left (0.015) and bottom (0.01) trigger and meet, so `l2` is the whole
    # cut; the top side is adjacent to the left one and 0.055 um falls short
    # of 0.06, so `l1` is the strip above the cut. The runset's `l1.or(l2)`
    # leaves the two apart where they share the cut's top side, and reports
    # one marker per polygon.
    path = _gds(4, (0.015, 0.01, 0.1, 0.055), _WIDE, tmp_path / "via.gds")
    report = run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])
    assert [(v["rule"], v["bbox"]) for v in report["violations"]] == [
        ("metal4.via_side_overlap.via4.1", _CUT_BBOX),
        (
            "metal4.via_side_overlap.via4.1",
            {"left": 0, "bottom": 260, "right": 260, "top": 315},
        ),
    ]


def test_a_triggering_corner_and_two_short_adjacent_sides_are_one_marker(tmp_path):
    # Left (0.015) and top (0.015) trigger and meet, so `l2` is the whole
    # cut; the bottom and right sides are each adjacent to one of them and
    # 0.05 um falls short of 0.06, so `l1` is the strip below the cut and the
    # strip right of it. The two strips' bounding box overlaps the cut's, so
    # the runset's `l1.or(l2)` is a boolean OR that joins all three into one
    # L-shaped polygon: one marker. Appending the two terms instead (`+`)
    # reports three, the over-count this case is here to catch.
    path = _gds(1, (0.015, 0.05, 0.05, 0.015), _WIDE, tmp_path / "via.gds")
    (violation,) = run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])[
        "violations"
    ]
    assert violation["rule"] == "metal1.via_side_overlap.via1.1"
    assert violation["bbox"] == {"left": 0, "bottom": -50, "right": 310, "top": 260}
    assert {tuple(point) for point in violation["polygon"]} == {
        (0, -50),
        (260, -50),
        (260, 0),
        (310, 0),
        (310, 260),
        (0, 260),
    }


@_LEVELS
@_DBUS
def test_thresholds_follow_the_database_unit(tmp_path, level, dbu):
    path = _gds(level, (0.015, 0.05, 0.2, 0.2), _WIDE, tmp_path / "via.gds", dbu)
    assert _side_overlap(path) == _expected(level, {"below": 1})
    for margins in ((0.015, 0.06, 0.2, 0.2), (0.04, 0.05, 0.2, 0.2)):
        path = _gds(level, margins, margins, tmp_path / "pass.gds", dbu)
        assert _side_overlap(path) == {}


@_DBUS
def test_two_triggering_sides_meet_at_every_representable_database_unit(tmp_path, dbu):
    path = _gds(
        4,
        (0.015, 0.035, 0.2, 0.2),
        (0.015, 0.035, 0.2, 0.2),
        tmp_path / "corner.gds",
        dbu,
    )
    assert _side_overlap(path) == _expected(4, {"below": 1, "above": 1})


def test_cut_edge_with_no_facing_metal_edge_is_the_enclosing_rules_to_report(
    tmp_path,
):
    via, _, lower_layer, _, upper_layer = _STACK[4]
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*via)).insert(kdb.Box(0, 0, 260, 260))
    # Metal4 starts 0.06 um into the cut: its left side faces nothing, its
    # other three sides sit at 0.2 um.
    top.shapes(layout.layer(*lower_layer)).insert(kdb.Box(60, -200, 460, 460))
    top.shapes(layout.layer(*upper_layer)).insert(kdb.Box(-200, -200, 460, 460))
    path = str(tmp_path / "escape.gds")
    layout.write(path)
    assert _side_overlap(path) == {}
    report = run_drc(path, "gf180mcu")
    assert report["rule_counts"]["metal4.enclosing.via4.1"] == 1


@pytest.mark.parametrize(("below", "above", "markers", "case"), _ROWS)
def test_reduced_operands_report_the_same_markers(
    tmp_path, monkeypatch, below, above, markers, case
):
    from klayout_tools import drc_via_side_overlap

    monkeypatch.setattr(drc_via_side_overlap, "reduction_pays", lambda *args: True)
    path = _gds(4, below, above, tmp_path / "via.gds")
    report = run_drc(path, "gf180mcu", rules=["*.via_side_overlap.*"])
    assert report["rule_counts"] == _expected(4, markers), case


def test_list_rules_names_the_trigger_beside_the_threshold():
    listing = list_deck_rules("gf180mcu")
    # Eight via rules, plus the contact's CO.6b (issue #11309), which is the
    # same statement on a cut.
    assert listing["groups"]["check"]["via_side_overlap"] == 9
    rows = {row["id"]: row for row in listing["rules"]}
    for level in _STACK:
        for side in ("below", "above"):
            row = rows[_rule_id(level, side)]
            assert row["check"] == "via_side_overlap"
            assert row["threshold_um"] == 0.06
            assert row["via_side_overlap"] == {"trigger_um": 0.04}
    for rule_id, row in rows.items():
        if "via_side_overlap" not in rule_id:
            assert "via_side_overlap" not in row


def test_spec_rejects_a_non_positive_trigger():
    with pytest.raises(ValueError, match="trigger_dbu must be positive"):
        ViaSideOverlapSpec(trigger_dbu=0)


def test_validation_passes_a_well_formed_rule():
    by_id = {rule.id: rule for rule in DECK}
    validate_via_side_overlap(by_id[_rule_id(1, "below")])
    validate_via_side_overlap(by_id["metal1.enclosing.via1.1"])


_MALFORMED = [
    (
        DrcRule(
            id="x.enclosing.via.1",
            description="spec on another check kind",
            layer=(34, 0),
            other_layer=(35, 0),
            check="enclosing",
            threshold_dbu=60,
            via_side_overlap_spec=ViaSideOverlapSpec(trigger_dbu=40),
        ),
        "only valid on 'via_side_overlap' checks, not 'enclosing'",
    ),
    (
        DrcRule(
            id="x.via_side_overlap.via.1",
            description="check kind without a spec",
            layer=(34, 0),
            other_layer=(35, 0),
            check="via_side_overlap",
            threshold_dbu=60,
        ),
        "requires via_side_overlap_spec",
    ),
    (
        DrcRule(
            id="x.via_side_overlap.via.1",
            description="no cut layer",
            layer=(34, 0),
            check="via_side_overlap",
            threshold_dbu=60,
            via_side_overlap_spec=ViaSideOverlapSpec(trigger_dbu=40),
        ),
        "requires other_layer",
    ),
    (
        DrcRule(
            id="x.via_side_overlap.via.1",
            description="trigger at the adjacent minimum",
            layer=(34, 0),
            other_layer=(35, 0),
            check="via_side_overlap",
            threshold_dbu=60,
            via_side_overlap_spec=ViaSideOverlapSpec(trigger_dbu=60),
        ),
        "trigger_dbu must be below threshold_dbu",
    ),
]


@pytest.mark.parametrize(
    ("rule", "message"), _MALFORMED, ids=[rule.id for rule, _ in _MALFORMED]
)
def test_run_drc_rejects_a_malformed_declaration(
    tmp_path, monkeypatch, rule: DrcRule, message: str
):
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: [rule])
    monkeypatch.setattr("klayout_tools.drc.get_nominal_dbu", lambda name: 0.001)
    monkeypatch.setattr("klayout_tools.drc.get_layer_names", lambda name: {})
    with pytest.raises(DrcError, match=message) as excinfo:
        run_drc(_gds(1, _WIDE, _WIDE, tmp_path / "via.gds"), "synthetic")
    assert f"rule '{rule.id}'" in str(excinfo.value)


_NATIVE_MAIN = Path.home() / ".ciel/gf180mcuD/libs.tech/klayout/tech/drc/gf180mcu.drc"


def _native_markers(gds: Path, level: int, report: Path) -> dict[str, int]:
    subprocess.run(
        [
            "klayout",
            "-b",
            "-r",
            str(_NATIVE_MAIN),
            "-rd",
            f"input={gds}",
            "-rd",
            f"report={report}",
            "-rd",
            "variant=D",
            "-rd",
            f"decks=V{level}.3d,V{level}.4c",
            "-rd",
            "threads=1",
            "-rd",
            "workers=1",
            "-rd",
            "run_mode=flat",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    database = rdb.ReportDatabase("drc")
    database.load(str(report))
    return {
        category.name(): sum(
            1 for _ in database.each_item_per_category(category.rdb_id())
        )
        for category in database.each_category()
    }


@pytest.mark.skipif(
    shutil.which("klayout") is None or not _NATIVE_MAIN.is_file(),
    reason="needs the klayout binary and a gf180mcuD install under ~/.ciel",
)
@pytest.mark.parametrize(
    ("below", "above"), [(below, above) for below, above, _, _ in _ROWS]
)
def test_agrees_with_the_unmodified_runset(tmp_path, below, above):
    gds = Path(_gds(4, below, above, tmp_path / "via.gds"))
    native = _native_markers(gds, 4, tmp_path / "native.lyrdb")
    counts = _side_overlap(str(gds))
    assert native == {
        "V4.3d": counts.get(_rule_id(4, "below"), 0),
        "V4.4c": counts.get(_rule_id(4, "above"), 0),
    }
