"""gf180mcu `mim.no_overlap.via3.1` (DRM `MIMTM.10`) against the MiM virtual
bottom plate (issue #11665).

"(a) There cannot be any Vian-2 touching MIM bottom plate Metaln-1 (b) MIM
bottom plate Metaln-1 can only be connected through the higher Via (Vian-1)".
The plate is the virtual bottom plate the sibling rules derive: `FuseTop`
sized by 1.06 um, clipped to the `Metal4` that touches `FuseTop`. The foundry
deck's `rule_decks/mim_b.rb` reads `topmin1_via.and(topmin1_metal.and(fusetop))`,
the area under `FuseTop` only, so a `Via3` in the 0.6 um plate ring passed it.

The issue's layout: `Metal4` (0, 0)-(12, 12) um, `FuseTop` (1, 1)-(11, 11) um,
0.26 um `Via3` cuts at y = 6 um. The zone covers (0, 0)-(12, 12) um there.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import DerivedLayer, DrcRule, get_deck, get_unmodeled_rules
from klayout_tools.decks.gf180mcu import UNMODELED_RULES
from klayout_tools.drc import DrcError, run_drc

RULE = "mim.no_overlap.via3.1"
METAL4 = (46, 0)
VIA3 = (40, 0)
VIA4 = (41, 0)
METAL5 = (81, 0)
FUSETOP = (75, 0)
CUT = 260  # the fixed Via3 size


def _layout(metal4, fusetop):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, name in ((METAL4, "Metal4"), (FUSETOP, "FuseTop")):
        layout.set_info(layout.layer(*layer), kdb.LayerInfo(*layer, name))
    if metal4 is not None:
        top.shapes(layout.layer(*METAL4)).insert(kdb.Box(*metal4))
    if fusetop is not None:
        top.shapes(layout.layer(*FUSETOP)).insert(kdb.Box(*fusetop))
    return layout, top


def _via(cell, layout, x, y):
    cell.shapes(layout.layer(*VIA3)).insert(
        kdb.Box(x - CUT // 2, y - CUT // 2, x + CUT // 2, y + CUT // 2)
    )


def _write(layout, tmp_path, name):
    path = tmp_path / name
    layout.write(str(path))
    return str(path)


def _run(layout, tmp_path, name="mim_via3.gds"):
    return run_drc(_write(layout, tmp_path, name), "gf180mcu")


def _hits(report):
    return [v for v in report["violations"] if v["rule"] == RULE]


def _issue_layout(centres, metal4=(0, 0, 12000, 12000)):
    """The issue's stack with one ``Via3`` per ``(x, y)`` centre."""
    layout, top = _layout(metal4, (1000, 1000, 11000, 11000))
    layout.set_info(layout.layer(*VIA3), kdb.LayerInfo(*VIA3, "Via3"))
    for x, y in centres:
        _via(top, layout, x, y)
    return layout, top


@pytest.mark.parametrize("centre_x", [600, 1400], ids=["ring", "under-fusetop"])
def test_issue_table_rows_are_reported(tmp_path, centre_x):
    """Both rows of the issue's table: a ring ``Via3`` 0.4 um left of
    ``FuseTop`` and one under ``FuseTop`` were clean before #11665 (the
    foundry deck reports only the second). Each is one whole-cut marker."""
    layout, _ = _issue_layout([(centre_x, 6000)])

    report = _run(layout, tmp_path)

    assert report["rule_counts"][RULE] == 1
    (violation,) = _hits(report)
    assert violation["check"] == "no_overlap"
    assert violation["layer"] == "Via3"
    assert violation["cell"] == "TOP"
    assert violation["bbox"] == {
        "left": centre_x - 130,
        "bottom": 5870,
        "right": centre_x + 130,
        "top": 6130,
    }
    assert sorted(map(tuple, violation["polygon"])) == [
        (centre_x - 130, 5870),
        (centre_x - 130, 6130),
        (centre_x + 130, 5870),
        (centre_x + 130, 6130),
    ]


def test_ring_via_on_every_side_of_fusetop_is_reported(tmp_path):
    layout, _ = _issue_layout([(600, 6000), (11400, 6000), (6000, 600), (6000, 11400)])

    report = _run(layout, tmp_path)

    assert report["rule_counts"][RULE] == 4
    assert sorted(v["bbox"]["left"] for v in _hits(report)) == [470, 5870, 5870, 11270]


def test_via3_in_a_child_cell_is_reported_with_its_source(tmp_path):
    """A plate whose ``Via3`` cuts sit in a placed child cell: each cut is
    reported and attributed to that instance."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    unit = layout.create_cell("CAPUNIT")
    top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans()))
    for layer, name in ((METAL4, "Metal4"), (FUSETOP, "FuseTop"), (VIA3, "Via3")):
        layout.set_info(layout.layer(*layer), kdb.LayerInfo(*layer, name))
    unit.shapes(layout.layer(*METAL4)).insert(kdb.Box(0, 0, 12000, 12000))
    unit.shapes(layout.layer(*FUSETOP)).insert(kdb.Box(1000, 1000, 11000, 11000))
    _via(unit, layout, 600, 6000)
    top.shapes(layout.layer(*VIA3)).insert(
        kdb.Box(11000 - 130, 11270, 11000 + 130, 11530)
    )

    report = _run(layout, tmp_path)

    assert report["rule_counts"][RULE] == 2
    # The cut in the child, and the top-level cut over the child's plate, are
    # both the child's: its Metal4 is the plate either cut sits on.
    assert [(v["cell"], v["source_cell"], v["source_path"]) for v in _hits(report)] == [
        ("TOP", "CAPUNIT", ["CAPUNIT"]),
        ("TOP", "CAPUNIT", ["CAPUNIT"]),
    ]


def test_placed_via3_cut_over_a_top_level_plate_is_the_cut_cell(tmp_path):
    """The other hierarchy: the plate is drawn in the top cell and the
    ``Via3`` cut is a placed child of its own."""
    layout, top = _layout((0, 0, 12000, 12000), (1000, 1000, 11000, 11000))
    layout.set_info(layout.layer(*VIA3), kdb.LayerInfo(*VIA3, "Via3"))
    cut = layout.create_cell("VIA3_CUT")
    _via(cut, layout, 0, 0)
    top.insert(kdb.CellInstArray(cut.cell_index(), kdb.Trans(600, 6000)))
    _via(top, layout, 11400, 6000)

    report = _run(layout, tmp_path)

    assert report["rule_counts"][RULE] == 2
    by_left = {v["bbox"]["left"]: v for v in _hits(report)}
    assert (by_left[470]["source_cell"], by_left[470]["source_path"]) == (
        "VIA3_CUT",
        ["VIA3_CUT"],
    )
    assert (by_left[11270]["source_cell"], by_left[11270]["source_path"]) == (
        None,
        None,
    )


def test_via3_on_metal4_that_does_not_touch_fusetop_is_clean(tmp_path):
    """A ``Via3`` on routing ``Metal4`` is not on the plate. The plate is
    clipped to the ``Metal4`` polygons that touch ``FuseTop``, so routing that
    only runs beside the plate -- here 0.05 um off it, within reach of the
    1.06 um zone -- contributes nothing to the plate, and its cut is not
    reported while a cut on the plate polygon beside it is."""
    layout, top = _layout((400, 400, 11600, 11600), (1000, 1000, 11000, 11000))
    layout.set_info(layout.layer(*VIA3), kdb.LayerInfo(*VIA3, "Via3"))
    top.shapes(layout.layer(*METAL4)).insert(kdb.Box(11650, 1000, 12050, 11000))
    top.shapes(layout.layer(*METAL4)).insert(kdb.Box(20000, 0, 22000, 2000))
    _via(top, layout, 11400, 6000)  # on the plate, 0.2 um inside its edge
    _via(top, layout, 11850, 6000)  # on the routing strip beside it
    _via(top, layout, 21000, 1000)  # on routing far from any plate

    report = _run(layout, tmp_path)

    assert RULE in report["coverage"]["rules_checked"]
    assert [v["bbox"]["left"] for v in _hits(report)] == [11270]


def test_bottom_plate_contacted_only_by_via4_is_clean(tmp_path):
    layout, top = _layout((0, 0, 12000, 12000), (1000, 1000, 11000, 11000))
    for layer, name in ((VIA3, "Via3"), (VIA4, "Via4"), (METAL5, "Metal5")):
        layout.set_info(layout.layer(*layer), kdb.LayerInfo(*layer, name))
    top.shapes(layout.layer(*METAL5)).insert(kdb.Box(0, 0, 12000, 12000))
    for x in (1600, 10400):
        top.shapes(layout.layer(*VIA4)).insert(
            kdb.Box(x - 130, 1600 - 130, x + 130, 1600 + 130)
        )

    report = _run(layout, tmp_path)

    assert report["status"] == "clean"
    assert report["rule_counts"].get(RULE, 0) == 0


def test_layout_without_fusetop_is_clean(tmp_path):
    """Ordinary ``Metal4``/``Via3`` routing with no ``FuseTop`` anywhere draws
    no plate, so the rule has nothing to check."""
    layout, top = _layout((0, 0, 2000, 2000), None)
    layout.set_info(layout.layer(*VIA3), kdb.LayerInfo(*VIA3, "Via3"))
    _via(top, layout, 1000, 1000)

    report = _run(layout, tmp_path)

    assert report["rule_counts"].get(RULE, 0) == 0
    assert RULE in report["coverage"]["rules_skipped"]
    assert not _hits(report)


@pytest.mark.parametrize(
    "centre_x",
    [11900, 14000, 16000],
    ids=["inside-zone", "1.9um-past-zone", "3.9um-past-zone"],
)
def test_via3_beyond_the_zone_on_the_same_plate_polygon(tmp_path, centre_x):
    """Decided scope (#11665): the plate is the 1.06 um virtual bottom plate,
    not the whole ``Metal4`` polygon. A cut past the zone on a lead of the
    same polygon is left to the foundry deck; one inside it is reported."""
    layout, _ = _issue_layout([(centre_x, 6000)], metal4=(0, 0, 20000, 12000))

    report = _run(layout, tmp_path)

    assert report["rule_counts"].get(RULE, 0) == (1 if centre_x == 11900 else 0)
    assert RULE in report["coverage"]["rules_checked"]


@pytest.mark.parametrize(
    "centre_x",
    [12190, 12200],
    ids=["edge-on-zone-boundary", "one-dbu-past-it"],
)
def test_via3_only_touching_the_zone_is_not_reported(tmp_path, centre_x):
    """The zone ends at x = 12.06 um. A cut whose edge meets it exactly shares
    no area with the plate, as in the foundry deck's ``.and``."""
    layout, _ = _issue_layout([(centre_x, 6000)], metal4=(0, 0, 20000, 12000))

    report = _run(layout, tmp_path)

    assert report["rule_counts"].get(RULE, 0) == 0
    assert not _hits(report)


def test_rule_is_registered_with_provenance():
    rule = {r.id: r for r in get_deck("gf180mcu")}[RULE]

    assert rule.check == "no_overlap"
    assert rule.layer == VIA3 and rule.other_layer == VIA3
    assert rule.derived_layer == DerivedLayer(
        base=FUSETOP, sized_by_um=1.06, intersect_with=METAL4
    )
    assert rule.derived_layer.mode == "sized_intersection"
    assert rule.scope == "10.4.2 MIM Option B"
    assert rule.provenance is not None
    assert rule.provenance.rule_id == "MIMTM.10"
    assert rule.provenance.source_repo == "google/gf180mcu-pdk"
    assert rule.provenance.source_path.endswith("35_MIM2_88.csv")
    assert "MIMTM.10" not in UNMODELED_RULES
    assert "MIMTM.10" not in get_unmodeled_rules("gf180mcu")
    assert "MIMTM.9" in UNMODELED_RULES  # the rest of `mim_b.rb` stays disclosed


def test_list_rules_reports_the_rule_without_a_threshold(capsys):
    capsys.readouterr()
    assert main(["drc", "--deck", "gf180mcu", "--list-rules", "--format", "json"]) == 0
    listing = json.loads(capsys.readouterr().out)

    (entry,) = [r for r in listing["rules"] if r["id"] == RULE]
    assert entry["check"] == "no_overlap"
    assert entry["layer_name"] == "Via3"
    assert entry["other_layer_name"] == "Via3"
    assert entry["threshold_um"] is None and entry["threshold_max_um"] is None
    assert entry["derived_layer"] == {
        "mode": "sized_intersection",
        "base": "75/0",
        "intersect_with": "46/0",
        "sized_by_um": 1.06,
    }


def test_drm_rule_id_coverage_lists_mimtm10(tmp_path):
    layout, _ = _issue_layout([(600, 6000)])

    report = _run(layout, tmp_path)

    assert "MIMTM.10" in report["coverage"]["drm_rule_ids"].values()
    assert "MIMTM.10" not in report["coverage"]["unmodeled_rules"]


# --------------------------------------------------------------------------- #
# The `"no_overlap"` check kind on its own, on a synthetic deck
# --------------------------------------------------------------------------- #


def _patch_deck(monkeypatch, rules):
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: rules)
    monkeypatch.setattr("klayout_tools.drc.get_nominal_dbu", lambda name: 0.001)
    monkeypatch.setattr("klayout_tools.drc.get_layer_names", lambda name: {})


def _plain_rule(**overrides):
    fields = dict(
        id="b.on.a.1",
        description="B must not sit on A",
        layer=(1, 0),
        other_layer=(2, 0),
        check="no_overlap",
        threshold_dbu=0,
    )
    fields.update(overrides)
    return DrcRule(**fields)


def _boxes(tmp_path, boxes):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, items in boxes.items():
        for box in items:
            top.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    return _write(layout, tmp_path, "plain.gds")


def test_no_overlap_reports_whole_polygons_sharing_area(tmp_path, monkeypatch):
    """Plain drawn layers need no ``DerivedLayer``: each whole ``other_layer``
    polygon with area inside the checked region is one marker, drawn whole
    even where it leaves the region; one touching only, or clear of it, is
    not reported."""
    _patch_deck(monkeypatch, [_plain_rule()])
    path = _boxes(
        tmp_path,
        {
            (1, 0): [(0, 0, 1000, 1000)],
            (2, 0): [
                (200, 200, 400, 400),  # inside
                (900, 300, 1500, 600),  # straddling the right edge
                (1000, 700, 1260, 960),  # left edge on the boundary: touch only
                (2000, 0, 2260, 260),  # clear of it
            ],
        },
    )

    report = run_drc(path, "synthetic")

    assert report["rule_counts"] == {"b.on.a.1": 2}
    assert report["coverage"]["rules_checked"] == ["b.on.a.1"]
    assert sorted(
        (v["bbox"]["left"], v["bbox"]["right"]) for v in report["violations"]
    ) == [(200, 400), (900, 1500)]


def test_no_overlap_marker_geometry(tmp_path, monkeypatch):
    _patch_deck(monkeypatch, [_plain_rule()])
    path = _boxes(
        tmp_path,
        {
            (1, 0): [(0, 0, 1000, 1000)],
            (2, 0): [(900, 300, 1500, 600)],
        },
    )

    report = run_drc(path, "synthetic")

    (violation,) = report["violations"]
    assert violation["check"] == "no_overlap"
    assert violation["bbox"] == {"left": 900, "bottom": 300, "right": 1500, "top": 600}
    assert sorted(map(tuple, violation["polygon"])) == [
        (900, 300),
        (900, 600),
        (1500, 300),
        (1500, 600),
    ]


def test_no_overlap_requires_other_layer(tmp_path, monkeypatch):
    _patch_deck(monkeypatch, [_plain_rule(other_layer=None)])
    path = _boxes(tmp_path, {(1, 0): [(0, 0, 1000, 1000)]})

    with pytest.raises(DrcError, match="b.on.a.1.*no_overlap.*requires other_layer"):
        run_drc(path, "synthetic")


def test_no_overlap_with_an_absent_other_layer_is_inapplicable(tmp_path, monkeypatch):
    """With nothing on the forbidden layer the rule constrains no drawn pair
    and is graded inapplicable, like any other rule whose input is absent."""
    _patch_deck(monkeypatch, [_plain_rule()])
    path = _boxes(tmp_path, {(1, 0): [(0, 0, 1000, 1000)]})

    report = run_drc(path, "synthetic")

    assert report["status"] == "not_checked"
    assert report["coverage"]["rules_checked"] == []
    assert report["coverage"]["rules_skipped"] == ["b.on.a.1"]
