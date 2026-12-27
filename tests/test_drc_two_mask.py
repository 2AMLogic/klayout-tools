"""Two-mask (double-patterning) DRC checks (issue #10984).

An invented process, no PDK: a metal that is either drawn unsplit on ``10/0``
or already split into mask A (``10/1``) and mask B (``10/2``). Two shapes on
one mask need 80 nm; two shapes on different masks need 40 nm.
"""

from __future__ import annotations

import itertools
import json
import random
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools.decks import DerivedLayer, DrcRule
from klayout_tools.drc import DrcError, list_deck_rules, run_drc

UNSPLIT = (10, 0)
MASK_A = (10, 1)
MASK_B = (10, 2)
SAME = 80
DIFF = 40

SPLIT_RULE = DrcRule(
    id="m1.split.1",
    description="M1 must split into two masks",
    layer=UNSPLIT,
    check="mask_split",
    threshold_dbu=SAME,
)
SAME_RULE = DrcRule(
    id="m1.same.1",
    description="Same-mask M1 spacing",
    layer=MASK_A,
    other_layer=MASK_B,
    check="same_mask_space",
    threshold_dbu=SAME,
)
DIFF_RULE = DrcRule(
    id="m1.diff.1",
    description="Different-mask M1 spacing",
    layer=MASK_A,
    other_layer=MASK_B,
    check="diff_mask_space",
    threshold_dbu=DIFF,
)
LAYER_NAMES = {UNSPLIT: "M1", MASK_A: "M1.A", MASK_B: "M1.B"}
RESPONSE_SCHEMA = (
    Path(__file__).parents[1] / "docs" / "schemas" / "drc-response.schema.json"
)


def _use_deck(monkeypatch, rules):
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: rules)
    monkeypatch.setattr("klayout_tools.drc.get_nominal_dbu", lambda name: 0.001)
    monkeypatch.setattr("klayout_tools.drc.get_layer_names", lambda name: LAYER_NAMES)


def _write(tmp_path: Path, layers, dbu: float = 0.001) -> str:
    """One top cell ``TOP`` with ``layers[(layer, datatype)]`` boxes/polygons."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    for layer, shapes in layers.items():
        index = layout.layer(*layer)
        for shape in shapes:
            top.shapes(index).insert(shape)
    path = tmp_path / "two_mask.gds"
    layout.write(str(path))
    return str(path)


def _run(monkeypatch, tmp_path, deck, layers, **kwargs):
    _use_deck(monkeypatch, deck)
    return run_drc(_write(tmp_path, layers), "synthetic", **kwargs)


def _box_of(record) -> tuple[int, int, int, int]:
    bbox = record["bbox"]
    return bbox["left"], bbox["bottom"], bbox["right"], bbox["top"]


def _square(x: int, y: int, size: int = 100) -> kdb.Box:
    return kdb.Box(x, y, x + size, y + size)


def _cycle_boxes(violation) -> list[tuple[int, int, int, int]]:
    return sorted(_box_of(shape) for shape in violation["cycle_shapes"])


# Two squares 50 nm apart and a third centred above the gap: every pair is
# closer than the 80 nm same-mask spacing.
TRIANGLE = [_square(0, 0), _square(150, 0), _square(75, 150)]
# A 2x2 block, sides 60 nm apart and diagonals 84.9 nm: a four-cycle only.
FOUR_CYCLE = [_square(x, y) for x in (0, 160) for y in (0, 160)]


# --- Layout already split into two masks ---------------------------------


def test_split_layout_reports_each_threshold_separately(monkeypatch, tmp_path):
    layers = {
        MASK_A: [
            kdb.Box(0, 0, 100, 100),
            kdb.Box(160, 0, 260, 100),  # 60 from the first: same-mask fault
            kdb.Box(1000, 0, 1100, 100),
            kdb.Box(2000, 0, 2100, 100),
        ],
        MASK_B: [
            kdb.Box(1160, 0, 1260, 100),  # 60 from an A shape: legal
            kdb.Box(2130, 0, 2230, 100),  # 30 from an A shape: different-mask
            kdb.Box(3000, 0, 3100, 100),
            kdb.Box(3160, 0, 3260, 100),  # 60 between two B shapes
        ],
    }
    report = _run(monkeypatch, tmp_path, [SAME_RULE, DIFF_RULE], layers)

    assert report["rule_counts"] == {"m1.same.1": 2, "m1.diff.1": 1}
    found = {(v["rule"], v["layer"], _box_of(v)[0]) for v in report["violations"]}
    assert found == {
        ("m1.same.1", "M1.A", 100),
        ("m1.same.1", "M1.B", 3100),
        ("m1.diff.1", "M1.A", 2100),
    }
    assert report["coverage"]["rules_checked"] == ["m1.diff.1", "m1.same.1"]


@pytest.mark.parametrize(
    "rule, layers, gap",
    [
        (SAME_RULE, (MASK_A, MASK_A), SAME),
        (DIFF_RULE, (MASK_A, MASK_B), DIFF),
    ],
)
def test_split_spacing_at_the_threshold_is_legal(
    monkeypatch, tmp_path, rule, layers, gap
):
    for offset, expected in ((gap, 0), (gap - 1, 1)):
        drawn: dict = {MASK_A: [], MASK_B: []}
        drawn[layers[0]].append(_square(0, 0))
        drawn[layers[1]].append(_square(100 + offset, 0))
        report = _run(monkeypatch, tmp_path, [rule], drawn)
        assert report["violation_count"] == expected


@pytest.mark.parametrize(
    "second, overlap",
    [
        (kdb.Box(50, 0, 150, 100), (50, 0, 100, 100)),  # partly over
        (kdb.Box(20, 20, 80, 80), (20, 20, 80, 80)),  # wholly inside
        (kdb.Box(0, 0, 100, 100), (0, 0, 100, 100)),  # coincident
    ],
)
def test_overlapping_masks_are_a_different_mask_violation(
    monkeypatch, tmp_path, second, overlap
):
    layers = {MASK_A: [_square(0, 0)], MASK_B: [second]}
    report = _run(monkeypatch, tmp_path, [DIFF_RULE], layers)

    assert overlap in [_box_of(v) for v in report["violations"]]
    assert report["status"] == "violations"


def test_one_drawn_mask_is_still_checked_against_itself(monkeypatch, tmp_path):
    for mask, label in ((MASK_A, "M1.A"), (MASK_B, "M1.B")):
        layers = {mask: [_square(0, 0), _square(160, 0)]}
        report = _run(monkeypatch, tmp_path, [SAME_RULE, DIFF_RULE], layers)

        assert [v["layer"] for v in report["violations"]] == [label]
        assert report["coverage"]["rules_checked"] == ["m1.same.1"]
        # With one mask drawn there is no different-mask pair to measure.
        assert [r["id"] for r in report["coverage"]["inapplicable"]] == ["m1.diff.1"]
        assert report["coverage"]["skipped"] == []


def test_rules_are_inapplicable_when_nothing_is_drawn(monkeypatch, tmp_path):
    layers = {(99, 0): [_square(0, 0)]}
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE, SAME_RULE, DIFF_RULE], layers)

    assert report["status"] == "not_checked"
    assert report["coverage"]["rules_checked"] == []
    assert [r["id"] for r in report["coverage"]["inapplicable"]] == [
        "m1.diff.1",
        "m1.same.1",
        "m1.split.1",
    ]


# --- Layout not yet split -------------------------------------------------


def test_row_of_lines_splits_cleanly(monkeypatch, tmp_path):
    # 40 nm lines 50 nm apart: neighbours conflict, second neighbours (140 nm)
    # do not, so the masks simply alternate.
    lines = [kdb.Box(x, 0, x + 40, 2000) for x in range(0, 9 * 90, 90)]
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: lines})

    assert report["violations"] == []
    assert report["status"] == "clean"
    assert report["coverage"]["rules_checked"] == ["m1.split.1"]


def test_triangle_reports_all_three_shapes(monkeypatch, tmp_path):
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: TRIANGLE})

    (violation,) = report["violations"]
    assert violation["check"] == "mask_split"
    assert violation["layer"] == "M1"
    assert violation["polygon"] is None
    assert _box_of(violation) == (0, 0, 250, 250)
    assert _cycle_boxes(violation) == [
        (0, 0, 100, 100),
        (75, 150, 175, 250),
        (150, 0, 250, 100),
    ]
    assert all(len(shape["polygon"]) == 4 for shape in violation["cycle_shapes"])


def test_even_cycle_is_clean(monkeypatch, tmp_path):
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: FOUR_CYCLE})

    assert report["violations"] == []


def test_one_violation_per_unsplittable_group(monkeypatch, tmp_path):
    # Two far-apart groups that cannot split, plus a clean four-cycle. The
    # first group is two triangles sharing an edge: one group, one report.
    shared = [*TRIANGLE, _square(225, 150)]
    other = [box.moved(5000, 0) for box in TRIANGLE]
    clean = [box.moved(10000, 0) for box in FOUR_CYCLE]
    report = _run(
        monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: shared + other + clean}
    )

    assert [_box_of(v)[0] for v in report["violations"]] == [0, 5000]
    assert [len(v["cycle_shapes"]) for v in report["violations"]] == [3, 3]


def test_long_odd_cycle_lists_shapes_in_cycle_order(monkeypatch, tmp_path):
    # A pentagon of squares: each conflicts with its two neighbours only.
    centres = [(0, 0), (170, 0), (225, 160), (85, 270), (-55, 160)]
    pentagon = [_square(x, y) for x, y in centres]
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: pentagon})

    (violation,) = report["violations"]
    cycle = [_box_of(shape)[:2] for shape in violation["cycle_shapes"]]
    assert sorted(cycle) == sorted(centres)
    positions = [centres.index(corner) for corner in cycle]
    for here, after in zip(positions, positions[1:] + positions[:1], strict=True):
        assert (after - here) % 5 in (1, 4)


def test_third_shape_between_does_not_hide_a_conflict(monkeypatch, tmp_path):
    # Three 20 nm bars 20 nm apart: the outer two are 60 nm apart, closer than
    # the same-mask spacing although the middle bar lies between them.
    bars = [kdb.Box(x, 0, x + 20, 500) for x in (0, 40, 80)]
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: bars})

    (violation,) = report["violations"]
    assert len(violation["cycle_shapes"]) == 3


def test_shape_inside_a_ring_conflicts_with_it(monkeypatch, tmp_path):
    ring = kdb.Region(_square(0, 0, 400)) - kdb.Region(_square(100, 100, 200))
    inner = _square(150, 150, 100)  # 50 nm from the ring all round
    outer = kdb.Box(440, 150, 540, 250)  # 40 nm outside it
    link = kdb.Box(0, 450, 400, 550)  # 50 nm above, clear of the other two
    drawn = [*ring.merged().each(), inner, outer, link]
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: drawn})

    # A star around the ring: no odd cycle, and nothing to report.
    assert report["violations"] == []

    both = kdb.Box(440, 260, 540, 500)  # closes ring - outer - both - ring
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: [*drawn, both]})
    (violation,) = report["violations"]
    assert len(violation["cycle_shapes"]) == 3


def test_narrow_notch_in_one_polygon_cannot_split(monkeypatch, tmp_path):
    u_shape = kdb.Polygon(
        [
            kdb.Point(x, y)
            for x, y in [
                (0, 0),
                (250, 0),
                (250, 400),
                (150, 400),
                (150, 100),
                (100, 100),
                (100, 400),
                (0, 400),
            ]
        ]
    )
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: [u_shape]})

    (violation,) = report["violations"]
    assert _box_of(violation) == (100, 100, 150, 400)
    assert violation["polygon"]
    assert _cycle_boxes(violation) == [(0, 0, 250, 400)]


def test_wide_notch_and_corner_are_legal(monkeypatch, tmp_path):
    wide_u = [
        kdb.Box(0, 0, 100, 400),
        kdb.Box(0, 0, 400, 100),
        kdb.Box(200, 0, 300, 400),
    ]
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: wide_u})

    assert report["violations"] == []


def test_touching_drawn_shapes_are_one_shape(monkeypatch, tmp_path):
    # The triangle's lower two squares bridged into one bar: two shapes left.
    joined = [*TRIANGLE, kdb.Box(100, 0, 150, 100)]
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: joined})

    assert report["violations"] == []


def test_conflicts_across_hierarchy_are_found(monkeypatch, tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    index = layout.layer(*UNSPLIT)
    leaf = layout.create_cell("LEAF")
    leaf.shapes(index).insert(_square(0, 0))
    top = layout.create_cell("TOP")
    for box in TRIANGLE:
        top.insert(
            kdb.CellInstArray(leaf.cell_index(), kdb.Trans(box.left, box.bottom))
        )
    path = tmp_path / "hier.gds"
    layout.write(str(path))
    _use_deck(monkeypatch, [SPLIT_RULE])

    (violation,) = run_drc(str(path), "synthetic")["violations"]

    assert violation["cell"] == "TOP"
    assert len(violation["cycle_shapes"]) == 3


def test_thresholds_are_rescaled_to_the_stream_dbu(monkeypatch, tmp_path):
    # The same triangle written at a 5 nm database unit.
    _use_deck(monkeypatch, [SPLIT_RULE])
    scaled = [
        kdb.Box(b.left // 5, b.bottom // 5, b.right // 5, b.top // 5) for b in TRIANGLE
    ]
    path = _write(tmp_path, {UNSPLIT: scaled}, dbu=0.005)

    assert run_drc(path, "synthetic")["violation_count"] == 1


def test_split_verdict_matches_exhaustive_colouring(monkeypatch, tmp_path):
    """Random disjoint squares: the engine reports a group exactly where no
    assignment of two masks keeps every close pair apart."""
    rng = random.Random(10984)
    verdicts = set()
    for _ in range(40):
        cells = rng.sample([(c, r) for c in range(4) for r in range(4)], 6)
        boxes = [
            _square(c * 170 + rng.randrange(0, 60), r * 170 + rng.randrange(0, 60))
            for c, r in cells
        ]

        def close(a, b):
            dx = max(a.left - b.right, b.left - a.right, 0)
            dy = max(a.bottom - b.top, b.bottom - a.top, 0)
            return dx * dx + dy * dy < SAME * SAME

        pairs = [
            (i, j)
            for i, j in itertools.combinations(range(len(boxes)), 2)
            if close(boxes[i], boxes[j])
        ]
        if any(boxes[i].touches(boxes[j]) for i, j in pairs):
            continue  # merged into one polygon: a different shape set
        splittable = any(
            all(masks[i] != masks[j] for i, j in pairs)
            for masks in itertools.product((0, 1), repeat=len(boxes))
        )
        report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: boxes})

        assert (report["violations"] == []) == splittable, boxes
        verdicts.add(splittable)
    assert verdicts == {True, False}


# --- --tile ---------------------------------------------------------------


@pytest.mark.parametrize("tile", ["3x1", "1x3"])
def test_split_rule_refuses_tile(monkeypatch, tmp_path, tile):
    with pytest.raises(DrcError, match=r"'m1\.split\.1'.*cannot run with --tile"):
        _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: TRIANGLE}, tile=tile)


def test_split_rule_accepts_the_untiled_tile(monkeypatch, tmp_path):
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE], {UNSPLIT: TRIANGLE}, tile="1x1")

    assert report["violation_count"] == 1


def test_tile_runs_when_the_split_rule_is_not_selected(monkeypatch, tmp_path):
    layers = {UNSPLIT: TRIANGLE, MASK_A: [_square(0, 0), _square(160, 0)]}
    report = _run(
        monkeypatch,
        tmp_path,
        [SPLIT_RULE, SAME_RULE],
        layers,
        tile="3x1",
        rules=["m1.same.1"],
    )

    # The split-layout rules are local spacing checks and tile like any other:
    # only markers on the centre instance stay.
    assert report["rule_counts"]["m1.same.1"] >= 1
    assert {v["cell"] for v in report["violations"]} == {"TOP"}
    assert report["rule_selection"]["omitted"] == ["m1.split.1"]


# --- Deck authoring and listing -------------------------------------------


@pytest.mark.parametrize(
    "rule, message",
    [
        (
            DrcRule("x", "x", UNSPLIT, "mask_split", SAME, other_layer=MASK_A),
            "not other_layer",
        ),
        (DrcRule("x", "x", MASK_A, "same_mask_space", SAME), "requires other_layer"),
        (
            DrcRule("x", "x", MASK_A, "diff_mask_space", DIFF, other_layer=MASK_A),
            "requires other_layer",
        ),
        (
            DrcRule(
                "x",
                "x",
                UNSPLIT,
                "mask_split",
                SAME,
                derived_layer=DerivedLayer(UNSPLIT, MASK_A, 0.0),
            ),
            "rejects derived_layer",
        ),
    ],
)
def test_malformed_mask_rules_are_rejected(monkeypatch, tmp_path, rule, message):
    with pytest.raises(DrcError, match=message):
        _run(monkeypatch, tmp_path, [rule], {(99, 0): [_square(0, 0)]})


def test_violations_match_the_response_schema(monkeypatch, tmp_path):
    layers = {
        UNSPLIT: TRIANGLE,
        MASK_A: [_square(0, 0), _square(160, 0)],
        MASK_B: [_square(50, 0)],
    }
    report = _run(monkeypatch, tmp_path, [SPLIT_RULE, SAME_RULE, DIFF_RULE], layers)
    schema = json.loads(RESPONSE_SCHEMA.read_text())
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/violation", "$defs": schema["$defs"]}
    )

    assert set(report["rule_counts"]) == {"m1.split.1", "m1.same.1", "m1.diff.1"}
    for violation in report["violations"]:
        validator.validate(violation)


def test_list_rules_reports_the_thresholds(monkeypatch):
    _use_deck(monkeypatch, [SPLIT_RULE, SAME_RULE, DIFF_RULE])

    listing = list_deck_rules("synthetic")

    assert [(r["check"], r["threshold_um"]) for r in listing["rules"]] == [
        ("mask_split", 0.08),
        ("same_mask_space", 0.08),
        ("diff_mask_space", 0.04),
    ]
