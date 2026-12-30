"""SG13G2 NWell checks on explicit and implicit N+ Activ (#12205)."""

import json
from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools.decks import DerivedLayer, get_deck
from klayout_tools.drc import DrcError, list_deck_rules, run_drc
from klayout_tools.drc_attribution import _source_layers
from klayout_tools.drc_layer_selection import derived_layer_dependencies

_ACTIV, _NSD, _BLOCK, _PSD = (1, 0), (7, 0), (7, 21), (14, 0)
_WELL, _OXIDE, _DIGITAL = (31, 0), (44, 0), (16, 0)
_RULES = [
    ("nwell.enclosing.nactiv.1", 240, ()),
    ("nwell.space.nactiv.1", 310, ()),
    ("nwell.enclosing.nactiv.hv.1", 620, (_OXIDE,)),
    ("nwell.space.nactiv.hv.1", 620, (_OXIDE,)),
    ("nwell.enclosing.nactiv.dig.1", 240, (_OXIDE, _DIGITAL)),
    ("nwell.space.nactiv.dig.1", 310, (_OXIDE, _DIGITAL)),
]


def _check(tmp_path, shapes):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(*_WELL)).insert(kdb.Box(0, 0, 4000, 4000))
    for layer, box in shapes:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    path = tmp_path / "nactiv.gds"
    layout.write(str(path))
    return run_drc(str(path), "sg13g2")


@pytest.mark.parametrize(("rule_id", "threshold", "markers"), _RULES)
def test_implicit_nactiv_threshold(tmp_path, rule_id, threshold, markers):
    for distance in (threshold - 1, threshold):
        if ".enclosing." in rule_id:
            active = (distance, distance, 4000 - distance, 4000 - distance)
        else:
            active = (4000 + distance, 1000, 6000, 3000)
        report = _check(
            tmp_path,
            [
                (_ACTIV, active),
                *((marker, (-1000, -1000, 7000, 5000)) for marker in markers),
            ],
        )
        assert rule_id in report["coverage"]["rules_checked"]
        if distance < threshold:
            assert set(report["rule_counts"]) == {rule_id}
        else:
            assert report["status"] == "clean", report["rule_counts"]


_ACTIVE_BOX = (4300, 1000, 5300, 2000)  # 300 nm gap, below NW.d's 310 nm
_NEAR_HALF = (4300, 1000, 4800, 2000)
_FAR_HALF = (4800, 1000, 5300, 2000)
_SPACE = "nwell.space.nactiv.1"


@pytest.mark.parametrize("nested", [False, True], ids=["top-owned", "macro-owned"])
@pytest.mark.parametrize(("mask_layer", "explicit"), [(_BLOCK, True), (_PSD, False)])
def test_mask_child_waiver_keeps_nwell_spacing_violation(
    tmp_path, nested, mask_layer, explicit
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    owner = top
    if nested:
        owner = layout.create_cell("MACRO")
        top.insert(kdb.CellInstArray(owner.cell_index(), kdb.Trans()))
    owner.shapes(layout.layer(*_WELL)).insert(kdb.Box(0, 0, 4000, 4000))
    owner.shapes(layout.layer(*_ACTIV)).insert(kdb.Box(*_ACTIVE_BOX))
    if explicit:
        owner.shapes(layout.layer(*_NSD)).insert(kdb.Box(*_ACTIVE_BOX))

    # MASK spans the entire 300 nm gap and touches Activ without clipping it.
    mask = layout.create_cell("MASK")
    mask.shapes(layout.layer(*mask_layer)).insert(kdb.Box(4000, 0, 4300, 4000))
    owner.insert(kdb.CellInstArray(mask.cell_index(), kdb.Trans()))
    path = tmp_path / "hierarchy.gds"
    layout.write(str(path))
    waivers = tmp_path / "waivers.json"
    waiver = {"cell": "MASK", "rule": _SPACE, "justification": "mask cell only"}
    waivers.write_text(json.dumps({"waivers": [waiver]}))

    report = run_drc(str(path), "sg13g2", waivers_file=str(waivers))
    assert report["status"] == "violations"
    assert report["waived_count"] == 0
    [hit] = [v for v in report["violations"] if v["rule"] == _SPACE]
    assert hit["source_cell"] == ("MACRO" if nested else None)
    assert hit["source_path"] == (["MACRO"] if nested else None)


def test_derived_layer_keeps_positional_outside_layers():
    outside = ((108, 5),)
    derived = DerivedLayer(
        (30, 0),
        0.0,
        (22, 0),
        "sized_intersection",
        (),
        0.0,
        None,
        (),
        0.0,
        None,
        (),
        outside,
    )
    assert derived == DerivedLayer((30, 0), 0.0, (22, 0), outside_layers=outside)


@pytest.mark.parametrize("mask", [_PSD, _BLOCK])
@pytest.mark.parametrize(
    ("masked", "checked", "violates"),
    [(_ACTIVE_BOX, False, False), (_NEAR_HALF, True, False), (_FAR_HALF, True, True)],
)
def test_implicit_nactiv_exclusion_clips_area(
    tmp_path, mask, masked, checked, violates
):
    report = _check(tmp_path, [(_ACTIV, _ACTIVE_BOX), (mask, masked)])
    assert (_SPACE in report["rule_counts"]) == violates
    coverage = report["coverage"]
    assert (_SPACE in coverage["rules_checked"]) == checked
    if not checked:
        assert {
            "id": _SPACE,
            "reason": "inapplicable_empty_checked_region",
        } in coverage["inapplicable"]


def test_nsd_overrides_only_its_overlap_and_preserves_separate_implicit_activ(tmp_path):
    # Jointly the two exclusions cover the first Activ. Restore only its far
    # half with nSD: the separate implicit Activ is now the only violation.
    implicit = (4300, 2500, 5300, 3500)
    shapes = [
        (_ACTIV, _ACTIVE_BOX),
        (_PSD, _NEAR_HALF),
        (_BLOCK, _FAR_HALF),
        (_NSD, _FAR_HALF),
        (_ACTIV, implicit),
    ]
    [hit] = [v for v in _check(tmp_path, shapes)["violations"] if v["rule"] == _SPACE]
    assert hit["bbox"]["bottom"] > _ACTIVE_BOX[3]
    # Explicit nSD over both exclusions restores the near edge too.
    assert _check(tmp_path, [*shapes, (_NSD, _ACTIVE_BOX)])["rule_counts"][_SPACE] == 2


def test_oxide_partition_uses_the_clipped_nactiv_polygons(tmp_path):
    # Both halves are 400 nm from NWell. The blocked stripe separates them,
    # so only the half under ThickGateOx owes the 620 nm analog HV spacing.
    report = _check(
        tmp_path,
        [
            (_ACTIV, (4400, 0, 5400, 4000)),
            (_BLOCK, (4400, 1500, 5400, 2500)),
            (_OXIDE, (4000, 2400, 6000, 4500)),
        ],
    )
    assert _SPACE in report["coverage"]["rules_checked"]
    assert report["rule_counts"] == {"nwell.space.nactiv.hv.1": 1}


def test_list_rules_describes_nactiv_inputs():
    listed = {r["id"]: r for r in list_deck_rules("sg13g2")["rules"]}
    for rule_id, _, _ in _RULES:
        assert "explicit or implicit" in listed[rule_id]["description"]
        derived = listed[rule_id]["derived_layer"]
        assert derived["mode"] == "implicit_implant"
        assert derived["base"] == "1/0"
        assert derived["intersect_with"] == "7/0"
        assert set(derived["implicit_exclude"]) == {"14/0", "7/21"}


@pytest.mark.parametrize("mask", [_PSD, _BLOCK])
def test_explicit_nsd_overrides_exclusion(tmp_path, mask):
    report = _check(
        tmp_path, [(_ACTIV, _ACTIVE_BOX), (mask, _ACTIVE_BOX), (_NSD, _NEAR_HALF)]
    )
    assert report["rule_counts"][_SPACE] == 1


def test_no_activ_with_drawn_nsd_is_inapplicable(tmp_path):
    report = _check(tmp_path, [(_NSD, _ACTIVE_BOX)])
    assert {"id": _SPACE, "reason": "no_applicable_geometry"} in report["coverage"][
        "inapplicable"
    ]


def test_nactiv_and_well_must_coexist_in_an_evaluated_top(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("WELL").shapes(layout.layer(*_WELL)).insert(
        kdb.Box(0, 0, 4000, 4000)
    )
    layout.create_cell("ACTIVE").shapes(layout.layer(*_ACTIV)).insert(
        kdb.Box(*_ACTIVE_BOX)
    )
    path = tmp_path / "separate-tops.gds"
    layout.write(str(path))
    report = run_drc(str(path), "sg13g2", rules=[_SPACE])
    assert {"id": _SPACE, "reason": "inapplicable_empty_checked_region"} in report[
        "coverage"
    ]["inapplicable"]


def test_nactiv_dependencies_distinguish_clipping_masks_and_domain_selectors():
    rule = next(r for r in get_deck("sg13g2") if r.id == "nwell.space.nactiv.dig.1")
    operands = {_ACTIV, _NSD, _BLOCK, _PSD}
    assert derived_layer_dependencies(rule.derived_layer) == operands | {
        _OXIDE,
        _DIGITAL,
    }
    assert set(_source_layers(rule)) == operands | {_WELL}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"mode": "sized_intersection"}, "implicit_exclude must be set together"),
        ({"implicit_exclude": ()}, "implicit_exclude must be set together"),
        ({"intersect_with": None}, "requires intersect_with"),
        ({"sized_by_um": 0.1}, "requires sized_by_um=0"),
    ],
)
def test_invalid_implicit_implant_rejected_before_applicability(
    tmp_path, monkeypatch, overrides, message
):
    valid = next(r for r in get_deck("sg13g2") if r.id == _SPACE)
    rule = replace(valid, derived_layer=replace(valid.derived_layer, **overrides))
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: [rule])
    with pytest.raises(DrcError, match=message):
        _check(tmp_path, [])


def test_single_layer_nactiv_selects_only_unblocked_area(tmp_path, monkeypatch):
    space = next(r for r in get_deck("sg13g2") if r.id == _SPACE)
    width = replace(space, id="nactiv.width", check="width", other_layer=None)
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: [width])
    narrow = (4500, 1000, 4700, 2000)
    assert _check(tmp_path, [(_ACTIV, narrow)])["rule_counts"] == {width.id: 1}
    excluded = _check(tmp_path, [(_ACTIV, narrow), (_BLOCK, narrow)])
    assert {"id": width.id, "reason": "inapplicable_empty_checked_region"} in excluded[
        "coverage"
    ]["inapplicable"]


def test_empty_nactiv_does_not_hide_missing_spacing_operand(tmp_path, monkeypatch):
    space = next(r for r in get_deck("sg13g2") if r.id == _SPACE)
    malformed = replace(space, other_layer=None)
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: [malformed])
    with pytest.raises(DrcError, match="requires other_layer"):
        _check(tmp_path, [(_ACTIV, _ACTIVE_BOX), (_BLOCK, _ACTIVE_BOX)])
