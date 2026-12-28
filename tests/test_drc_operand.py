"""The clipped-operand check kinds of ``klayout_tools.drc_operand`` (#11358).

A synthetic deck, so each kind is measured on its own: the sky130 rules built
on them are in ``tests/test_drc_sky130_resistor_operand.py``.
"""

from __future__ import annotations

import json
import typing
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools.decks import DerivedLayer, DrcRule
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.drc_operand import OperandSpec, required_layers
from klayout_tools.drc_poly_res import PolyResSpec

MARK, BODY, TAG, COVER, CUT = (10, 0), (10, 1), (10, 2), (10, 3), (10, 4)
LAYER_NAMES = {MARK: "mark", BODY: "body", TAG: "tag", COVER: "cover", CUT: "cut"}
NOMINAL = 0.001

ENCLOSED_RULE = DrcRule(
    id="body.enclosed.cover.1",
    description="cover encloses the marked body",
    layer=BODY,
    check="operand_enclosed",
    threshold_dbu=100,
    other_layer=COVER,
    region_spec=OperandSpec(clip=(BODY, MARK)),
)
STRADDLE_RULE = DrcRule(
    id="mark.straddle.body.1",
    description="body must not straddle mark",
    layer=MARK,
    check="edge_straddle",
    threshold_dbu=0,
    other_layer=BODY,
)
SLOT_SPACE_RULE = DrcRule(
    id="cut.slot_edge.space.1",
    description="slot short edges keep apart",
    layer=CUT,
    check="edge_length_space",
    threshold_dbu=350,
    region_spec=OperandSpec(clip=(CUT, TAG), edge_length_um=0.19),
)
SLOT_SEPARATION_RULE = DrcRule(
    id="cut.slot.separation.1",
    description="slots keep apart except across their short edges",
    layer=CUT,
    check="operand_separation",
    threshold_dbu=510,
    region_spec=OperandSpec(clip=(CUT, TAG), edge_length_um=0.19),
)
OTHER_SEPARATION_RULE = DrcRule(
    id="cut.slot.separation.cut.1",
    description="a slot keeps away from other cuts",
    layer=CUT,
    check="operand_separation",
    threshold_dbu=510,
    other_layer=CUT,
    region_spec=OperandSpec(clip=(CUT, TAG)),
)
RESPONSE_SCHEMA = (
    Path(__file__).parents[1] / "docs" / "schemas" / "drc-response.schema.json"
)


def _use_deck(monkeypatch, rules):
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: rules)
    monkeypatch.setattr("klayout_tools.drc.get_nominal_dbu", lambda name: NOMINAL)
    monkeypatch.setattr(
        "klayout_tools.drc.get_layer_names", lambda name: dict(LAYER_NAMES)
    )


def _write(tmp_path: Path, layers, dbu: float = NOMINAL, subcell: bool = False) -> str:
    """``TOP`` holding ``layers[(layer, datatype)]`` boxes, in a child cell
    when ``subcell`` is set."""
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    holder = layout.create_cell("CHILD") if subcell else top
    if subcell:
        top.insert(kdb.CellInstArray(holder.cell_index(), kdb.Trans()))
    for layer, shapes in layers.items():
        index = layout.layer(*layer)
        for shape in shapes:
            holder.shapes(index).insert(kdb.Box(*shape))
    path = tmp_path / "operand.gds"
    layout.write(str(path))
    return str(path)


def _run(monkeypatch, tmp_path, deck, layers, dbu: float = NOMINAL, subcell=False):
    _use_deck(monkeypatch, deck)
    path = _write(tmp_path, layers, dbu=dbu, subcell=subcell)
    return run_drc(path, "synthetic")


def _findings(report, rule_id):
    return [v for v in report["violations"] if v["rule"] == rule_id]


def _outcome(report, rule_id):
    """``"checked"`` with its count, else the coverage bucket it landed in."""
    coverage = report["coverage"]
    if rule_id in coverage["rules_checked"]:
        return ("checked", report["rule_counts"].get(rule_id, 0))
    buckets = {
        "skipped": coverage["skipped"],
        "inapplicable": coverage["inapplicable"],
    }
    for name, records in buckets.items():
        if any(r["id"] == rule_id for r in records):
            return (name, None)
    raise AssertionError(f"{rule_id} in no coverage bucket")


def _marked_body(enclosure):
    body = (0, 0, 1000, 1000)
    mark = (-200, -200, 1200, 1200)
    cover = (
        (-enclosure, -enclosure, 1000 + enclosure, 1000 + enclosure)
        if enclosure is not None
        else None
    )
    layers = {BODY: [body], MARK: [mark]}
    if cover is not None:
        layers[COVER] = [cover]
    return layers


def _slot(x, y, vertical=True):
    return (x, y, x + 190, y + 2000) if vertical else (x, y, x + 2000, y + 190)


# --- "operand_enclosed" ---------------------------------------------------


@pytest.mark.parametrize(("enclosure", "expected"), [(95, 4), (100, 0)])
def test_cover_encloses_the_operand_by_the_threshold(
    monkeypatch, tmp_path, enclosure, expected
):
    layers = _marked_body(enclosure)
    report = _run(monkeypatch, tmp_path, [ENCLOSED_RULE], layers)

    assert _outcome(report, ENCLOSED_RULE.id) == ("checked", expected)


def test_operand_is_the_clip_of_the_spec_layers(monkeypatch, tmp_path):
    """Only the part of ``body`` under ``mark`` is measured: a cover that
    encloses the marked part alone is enough, whatever lies beyond the mark."""
    layers = {
        BODY: [(0, 0, 2000, 1000)],
        MARK: [(-200, -200, 1200, 1200)],
        COVER: [(-100, -100, 1300, 1100)],  # 0.1um around the marked 0..1.2um
    }

    assert _outcome(
        _run(monkeypatch, tmp_path, [ENCLOSED_RULE], layers), ENCLOSED_RULE.id
    ) == ("checked", 0)


def test_an_absent_cover_reports_the_whole_operand(monkeypatch, tmp_path):
    """The defect: with no cover drawn the rule runs, and each operand
    polygon is one violation -- it is not skipped like an ``"enclosed"``
    rule whose other layer is missing."""
    report = _run(monkeypatch, tmp_path, [ENCLOSED_RULE], _marked_body(None))

    assert _outcome(report, ENCLOSED_RULE.id) == ("checked", 1)
    assert _findings(report, ENCLOSED_RULE.id)[0]["polygon"] == [
        [0, 0],
        [0, 1000],
        [1000, 1000],
        [1000, 0],
    ]


def test_a_partly_covered_operand_is_reported_once_per_edge_and_escape(
    monkeypatch, tmp_path
):
    layers = _marked_body(100)
    layers[COVER] = [(-100, -100, 500, 1100)]  # the right half has no cover

    report = _run(monkeypatch, tmp_path, [ENCLOSED_RULE], layers)

    findings = _findings(report, ENCLOSED_RULE.id)
    assert [f["polygon"] for f in findings] == [
        [[500, 0], [500, 1000], [1000, 1000], [1000, 0]]
    ]


def test_an_absent_operand_layer_is_inapplicable_not_a_hidden_finding(
    monkeypatch, tmp_path
):
    report = _run(monkeypatch, tmp_path, [ENCLOSED_RULE], {BODY: [(0, 0, 1, 1)]})

    assert _outcome(report, ENCLOSED_RULE.id) == ("inapplicable", None)
    assert report["coverage"]["inapplicable"] == [
        {"id": ENCLOSED_RULE.id, "reason": "no_applicable_geometry"}
    ]


def test_the_cover_is_not_a_vacuity_layer():
    """``drc._vacuity_layers`` hands the operand's layers back for these
    kinds, and for ``"operand_enclosed"`` leaves the cover out: run against
    an empty cover the rule reports, so a missing cover must never read as
    "could not have reported"."""
    from klayout_tools import drc

    assert drc._vacuity_layers(ENCLOSED_RULE) == {BODY, MARK}
    assert required_layers(ENCLOSED_RULE) == {BODY, MARK}
    assert required_layers(STRADDLE_RULE) == {MARK, BODY}
    assert required_layers(OTHER_SEPARATION_RULE) == {CUT, TAG}


def test_shapes_in_a_child_cell_are_checked(monkeypatch, tmp_path):
    report = _run(
        monkeypatch, tmp_path, [ENCLOSED_RULE], _marked_body(None), subcell=True
    )

    assert _outcome(report, ENCLOSED_RULE.id) == ("checked", 1)
    assert _findings(report, ENCLOSED_RULE.id)[0]["cell"] == "TOP"


# --- "edge_straddle" ------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ((2000, 1000, 4000, 2000), 1),  # crosses the mark's right edge
        ((500, 500, 3000, 2500), 0),  # flush with it
        ((500, 500, 2500, 2500), 0),  # inside it
        ((3200, 500, 4000, 2500), None),  # disjoint
    ],
)
def test_only_a_body_crossing_the_mark_boundary_is_a_straddle(
    monkeypatch, tmp_path, body, expected
):
    report = _run(
        monkeypatch,
        tmp_path,
        [STRADDLE_RULE],
        {MARK: [(0, 0, 3000, 3000)], BODY: [body]},
    )

    assert _outcome(report, STRADDLE_RULE.id) == (
        ("inapplicable", None) if expected is None else ("checked", expected)
    )


def test_a_straddle_finding_is_the_marker_edge_inside_the_body(monkeypatch, tmp_path):
    report = _run(
        monkeypatch,
        tmp_path,
        [STRADDLE_RULE],
        {MARK: [(0, 0, 3000, 3000)], BODY: [(2000, 1000, 4000, 2000)]},
    )

    (finding,) = _findings(report, STRADDLE_RULE.id)
    assert finding["bbox"] == {"left": 3000, "bottom": 1000, "right": 3000, "top": 2000}
    assert finding["polygon"] == [[3000, 1000], [3000, 2000]]


def test_straddle_needs_both_layers(monkeypatch, tmp_path):
    report = _run(monkeypatch, tmp_path, [STRADDLE_RULE], {MARK: [(0, 0, 3000, 3000)]})

    assert _outcome(report, STRADDLE_RULE.id) == ("inapplicable", None)


# --- "edge_length_space" / "operand_separation" ---------------------------


def _two_slots(first, second, tag=(0, 0, 4000, 5000)):
    return {CUT: [first, second], TAG: [tag]}


def test_short_edges_keep_the_spacing(monkeypatch, tmp_path):
    end_to_end = lambda gap: _two_slots(  # noqa: E731
        _slot(0, 0), _slot(0, 2000 + gap)
    )
    below = _run(monkeypatch, tmp_path, [SLOT_SPACE_RULE], end_to_end(345))
    at = _run(monkeypatch, tmp_path, [SLOT_SPACE_RULE], end_to_end(350))

    assert _outcome(below, SLOT_SPACE_RULE.id) == ("checked", 1)
    assert _outcome(at, SLOT_SPACE_RULE.id) == ("checked", 0)


def test_long_edges_are_not_the_edge_length_rules_business(monkeypatch, tmp_path):
    """Side by side, only the long edges face each other."""
    report = _run(
        monkeypatch, tmp_path, [SLOT_SPACE_RULE], _two_slots(_slot(0, 0), _slot(695, 0))
    )

    assert _outcome(report, SLOT_SPACE_RULE.id) == ("checked", 0)


def test_edge_length_is_rescaled_to_the_stream_dbu(monkeypatch, tmp_path):
    """The same two slots at a 0.5 nm database unit: the 0.19um selector and
    the 0.35um spacing both scale, with the same answer as at 1 nm."""
    _use_deck(monkeypatch, [SLOT_SPACE_RULE])

    def scaled(gap_nm):
        low = (0, 0, 380, 4000)
        high = (0, 4000 + 2 * gap_nm, 380, 8000 + 2 * gap_nm)
        return {CUT: [low, high], TAG: [(0, 0, 8000, 20000)]}

    below = run_drc(_write(tmp_path, scaled(345), dbu=0.0005), "synthetic")
    at = run_drc(_write(tmp_path, scaled(350), dbu=0.0005), "synthetic")

    assert _outcome(below, SLOT_SPACE_RULE.id) == ("checked", 1)
    assert _outcome(at, SLOT_SPACE_RULE.id) == ("checked", 0)


def test_slot_separation_skips_the_two_short_edges(monkeypatch, tmp_path):
    """End to end the pair is two 0.19um edges, which the spacing rule allows
    at 0.35um; side by side and around a corner it is not, and 0.51um holds."""
    cases = {
        "end_to_end_0.35": (_two_slots(_slot(0, 0), _slot(0, 2350)), 0),
        "side_by_side_0.505": (
            _two_slots(_slot(0, 0), _slot(190 + 505, 0)),
            1,
        ),
        "side_by_side_0.51": (_two_slots(_slot(0, 0), _slot(700, 0)), 0),
        "corner_0.505": (
            _two_slots(_slot(0, 0, vertical=False), _slot(2000 + 505, 0)),
            1,
        ),
        "corner_0.51": (
            _two_slots(_slot(0, 0, vertical=False), _slot(2510, 0)),
            0,
        ),
    }
    for name, (layers, expected) in cases.items():
        report = _run(monkeypatch, tmp_path, [SLOT_SEPARATION_RULE], layers)

        assert _outcome(report, SLOT_SEPARATION_RULE.id) == ("checked", expected), name


def test_slot_separation_reports_only_the_facing_parts_of_the_long_edges(
    monkeypatch, tmp_path
):
    layers = _two_slots(_slot(0, 0), _slot(690, 1910))
    report = _run(monkeypatch, tmp_path, [SLOT_SEPARATION_RULE], layers)
    (finding,) = _findings(report, SLOT_SEPARATION_RULE.id)

    assert finding["bbox"] == {"left": 190, "bottom": 1810, "right": 690, "top": 2100}


def test_separation_against_other_layer_excludes_the_operand(monkeypatch, tmp_path):
    """With ``other_layer`` set, the operand is measured against that layer
    minus itself: a plain cut 0.505um away is this rule's finding and one at
    0.51um is legal, while a second slot inside the operand is left to the
    rule that measures the operand against itself."""
    tag = (0, 0, 190, 2000)
    square_near = (190 + 505, 500, 190 + 505 + 170, 670)
    square_at = (190 + 510, 500, 190 + 510 + 170, 670)
    cases = {
        "near": ({CUT: [_slot(0, 0), square_near], TAG: [tag]}, (1, 0)),
        "at": ({CUT: [_slot(0, 0), square_at], TAG: [tag]}, (0, 0)),
        "second_slot": (
            {CUT: [_slot(0, 0), _slot(695, 0)], TAG: [(0, 0, 885, 2000)]},
            (0, 1),
        ),
    }
    deck = [OTHER_SEPARATION_RULE, SLOT_SEPARATION_RULE]
    for name, (layers, expected) in cases.items():
        report = _run(monkeypatch, tmp_path, deck, layers, subcell=True)
        assert all(v["source_path"] == ["CHILD"] for v in report["violations"])

        assert (
            _outcome(report, OTHER_SEPARATION_RULE.id),
            _outcome(report, SLOT_SEPARATION_RULE.id),
        ) == (("checked", expected[0]), ("checked", expected[1])), name


def test_select_keeps_whole_tagged_polygons_of_a_layer(monkeypatch, tmp_path):
    """``select`` clips to the whole polygons of one layer that touch another:
    the cut at the far end of a body whose near half alone is tagged is in
    the operand."""
    rule = DrcRule(
        id="cut.slot.separation.1",
        description="slots keep apart",
        layer=CUT,
        check="operand_separation",
        threshold_dbu=510,
        region_spec=OperandSpec(clip=(CUT, BODY, TAG), select=(BODY, MARK)),
    )
    layers = {
        BODY: [(0, 0, 6000, 2600)],
        MARK: [(0, 0, 3000, 2600)],  # the near half only
        TAG: [(-200, -200, 6200, 2800)],
        CUT: [_slot(4000, 300), _slot(4000 + 190 + 505, 300)],
    }

    assert _outcome(_run(monkeypatch, tmp_path, [rule], layers), rule.id) == (
        "checked",
        1,
    )


# --- declaration ----------------------------------------------------------

_CLIP = OperandSpec(clip=(CUT,))
_BAD_RULES = {
    "no_spec": dict(check="operand_enclosed", other_layer=TAG),
    "no_edge_length": dict(check="edge_length_space", region_spec=_CLIP),
    "straddle_no_other": dict(check="edge_straddle"),
    "straddle_with_spec": dict(
        check="edge_straddle", other_layer=TAG, region_spec=_CLIP
    ),
    "enclosed_no_other": dict(check="operand_enclosed", region_spec=_CLIP),
    "spec_on_other_check": dict(check="space", region_spec=_CLIP),
    "slot_length_on_other_kind": dict(
        check="operand_enclosed",
        other_layer=TAG,
        region_spec=OperandSpec(clip=(CUT,), slot_length_um=2.0),
    ),
    "derived_layer": dict(
        check="operand_enclosed",
        other_layer=TAG,
        derived_layer=DerivedLayer(base=CUT, sized_by_um=0.0),
        region_spec=_CLIP,
    ),
}


@pytest.mark.parametrize("fields", _BAD_RULES.values(), ids=sorted(_BAD_RULES))
def test_malformed_rules_fail_loudly_with_the_rule_id(monkeypatch, tmp_path, fields):
    rule = DrcRule(id="bad", description="bad", layer=CUT, threshold_dbu=1, **fields)

    with pytest.raises(DrcError, match="rule 'bad'"):
        _run(monkeypatch, tmp_path, [rule], {CUT: [(0, 0, 100, 100)]})


def test_invalid_spec_values_are_rejected():
    with pytest.raises(ValueError, match="clip"):
        OperandSpec(clip=())
    with pytest.raises(ValueError, match="edge_length_um"):
        OperandSpec(clip=(CUT,), edge_length_um=0)
    with pytest.raises(ValueError, match="slot_length_um"):
        OperandSpec(clip=(CUT,), slot_length_um=0)


def test_violations_match_the_response_schema(monkeypatch, tmp_path):
    layers = _two_slots(_slot(0, 0), _slot(695, 0))
    deck = [
        ENCLOSED_RULE,
        STRADDLE_RULE,
        SLOT_SPACE_RULE,
        SLOT_SEPARATION_RULE,
        OTHER_SEPARATION_RULE,
    ]
    report = _run(monkeypatch, tmp_path, deck, layers)
    schema = json.loads(RESPONSE_SCHEMA.read_text())
    validator = jsonschema.Draft202012Validator(
        {"$ref": "#/$defs/violation", "$defs": schema["$defs"]}
    )

    assert set(report["rule_counts"]) == {SLOT_SEPARATION_RULE.id}
    for violation in report["violations"]:
        validator.validate(violation)


def test_spec_layers_are_part_of_the_deck_coverage(monkeypatch, tmp_path):
    report = _run(monkeypatch, tmp_path, [ENCLOSED_RULE], _marked_body(None))

    assert {"10/0", "10/1", "10/3"} <= set(report["coverage"]["deck_layers"])
    assert {"10/0", "10/1"} <= set(report["coverage"]["layers_checked"])


def test_list_rules_names_the_operand_and_nulls_a_non_distance_threshold(
    monkeypatch,
):
    _use_deck(monkeypatch, [ENCLOSED_RULE, SLOT_SPACE_RULE, STRADDLE_RULE])
    listing = list_deck_rules("synthetic")
    by_id = {r["id"]: r for r in listing["rules"]}

    assert by_id[ENCLOSED_RULE.id]["operand"] == {"clip": [[10, 1], [10, 0]]}
    assert by_id[SLOT_SPACE_RULE.id]["operand"] == {
        "clip": [[10, 4], [10, 2]],
        "edge_length_um": 0.19,
    }
    assert by_id[SLOT_SPACE_RULE.id]["threshold_um"] == 0.35
    assert "operand" not in by_id[STRADDLE_RULE.id]
    assert by_id[STRADDLE_RULE.id]["threshold_um"] is None


def test_drc_rule_annotations_resolve_at_runtime():
    hints = typing.get_type_hints(DrcRule)

    assert {OperandSpec, PolyResSpec} <= set(typing.get_args(hints["region_spec"]))
