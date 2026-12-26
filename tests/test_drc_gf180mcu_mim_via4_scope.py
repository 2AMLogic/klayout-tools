"""gf180mcu `mim.enclosing.via4.1` (DRM `MIMTM.2`) scoped the way the foundry
deck reads it (issue #11285).

``rule_decks/mim_b.rb`` derives a zone, ``mimtm_virtual = fusetop.sized(1.06.um)
.and(topmin1_metal.interacting(fusetop))``, checks only the ``Via4`` that
*overlap* it (``top_via.overlapping(mimtm_virtual)``), and measures their 0.4um
enclosure against raw ``Metal4`` (``enclosed(topmin1_metal, 0.4.um)``). The zone
selects; it encloses nothing itself. Until #11285 the zone was the enclosing
region, which flagged every bottom-plate via in it but one position.

The fixtures are the issue's: ``FuseTop`` (2, 2)-(12, 12) um, ``Metal4``
(1, 1)-(``m4_right``, 13) um, one 0.26 um ``Via4`` whose near edge sits ``gap``
um right of ``FuseTop``, under a ``Metal5`` pad. The zone ends at x = 13.06 um.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.decks import DerivedLayer, DrcRule
from klayout_tools.drc import DrcError, run_drc

RULE = "mim.enclosing.via4.1"


def _draw_stack(layout, name, gap_um, m4_right_um):
    top = layout.create_cell(name)
    for number, name in ((46, "Metal4"), (75, "FuseTop"), (41, "Via4"), (81, "Metal5")):
        layout.set_info(layout.layer(number, 0), kdb.LayerInfo(number, 0, name))
    top.shapes(layout.layer(46, 0)).insert(
        kdb.Box(1000, 1000, round(m4_right_um * 1000), 13000)
    )
    top.shapes(layout.layer(75, 0)).insert(kdb.Box(2000, 2000, 12000, 12000))
    x0 = round((12.0 + gap_um) * 1000)
    top.shapes(layout.layer(41, 0)).insert(kdb.Box(x0, 6870, x0 + 260, 7130))
    top.shapes(layout.layer(81, 0)).insert(kdb.Box(x0 - 100, 6770, x0 + 360, 7230))


def _report(tmp_path, gap_um, m4_right_um=18.0):
    layout = kdb.Layout()
    layout.dbu = 0.001
    _draw_stack(layout, "TOP", gap_um, m4_right_um)
    path = tmp_path / f"mim_via4_{gap_um:.2f}_{m4_right_um:.2f}.gds"
    layout.write(str(path))
    return run_drc(str(path), "gf180mcu", rules=[RULE])


@pytest.mark.parametrize("gap_um", [0.40, 0.53, 0.60, 0.80, 0.93])
def test_in_zone_via_enclosed_by_raw_plate_is_clean(tmp_path, gap_um):
    """A via inside the zone that raw ``Metal4`` encloses by far more than
    0.4um is clean, even where it sits under 0.4um from the zone's own edge
    (every gap above 0.40). The foundry deck reports no ``MIMTM.2`` for these."""
    report = _report(tmp_path, gap_um)

    assert report["coverage"]["rules_checked"] == [RULE]
    assert report["rule_counts"].get(RULE, 0) == 0


@pytest.mark.parametrize(("gap_um", "m4_right_um"), [(1.06, 13.37), (1.19, 13.50)])
def test_via_touching_or_beyond_zone_edge_is_not_checked(tmp_path, gap_um, m4_right_um):
    """A via whose left edge only touches the zone's edge (gap 1.06) or lies
    beyond it (gap 1.19) is not checked, although ``Metal4`` ends 0.05 um past
    it -- ``overlapping`` needs shared area, as in the foundry deck."""
    report = _report(tmp_path, gap_um, m4_right_um)

    assert report["status"] == "not_checked"
    assert report["coverage"]["nothing_checked"]
    assert report["coverage"]["inapplicable"] == [
        {"id": RULE, "reason": "inapplicable_empty_checked_region"}
    ]
    assert report["rule_counts"].get(RULE, 0) == 0


def test_applicability_follows_evaluated_tops(tmp_path, capsys):
    layout = kdb.Layout()
    layout.dbu = 0.001
    _draw_stack(layout, "TOUCH", 1.06, 13.37)
    _draw_stack(layout, "SHORT", 0.53, 12.99)
    _draw_stack(layout, "PARTLY_OFF", 0.53, 12.70)
    path = tmp_path / "mixed_tops.gds"
    layout.write(str(path))

    args = ["drc", str(path), "--deck", "gf180mcu", "--rules", RULE, "--format", "json"]
    assert main(args) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["coverage"]["rules_checked"] == [RULE]
    assert sorted(v["cell"] for v in report["violations"]) == ["PARTLY_OFF", "SHORT"]

    assert main([*args, "--top", "TOUCH"]) == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "not_checked"
    assert report["coverage"]["rules_checked"] == []


@pytest.mark.parametrize(
    ("m4_right_um", "expected"),
    [
        pytest.param(12.70, 1, id="partly-off-metal4"),
        pytest.param(12.99, 1, id="0.20um-past-via"),
        pytest.param(13.18, 1, id="0.39um-past-via"),
        pytest.param(13.19, 0, id="0.40um-past-via-at-threshold"),
    ],
)
def test_in_zone_via_under_enclosed_by_raw_plate_is_reported(
    tmp_path, m4_right_um, expected
):
    """A via in the zone (gap 0.53, x = 12.53-12.79 um) with less than 0.4um of
    raw ``Metal4`` past it is reported, including one that hangs off ``Metal4``;
    exactly 0.4um passes."""
    report = _report(tmp_path, 0.53, m4_right_um)

    assert report["rule_counts"].get(RULE, 0) == expected


def test_ordinary_routing_without_fusetop_is_clean(tmp_path):
    """``Metal4``/``Via4``/``Metal5`` routing at 0.05um enclosure with no
    ``FuseTop`` anywhere draws no zone, so the rule has nothing to check."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for number, name in ((46, "Metal4"), (41, "Via4"), (81, "Metal5")):
        layout.set_info(layout.layer(number, 0), kdb.LayerInfo(number, 0, name))
    top.shapes(layout.layer(46, 0)).insert(kdb.Box(0, 0, 360, 360))
    top.shapes(layout.layer(41, 0)).insert(kdb.Box(50, 50, 310, 310))
    top.shapes(layout.layer(81, 0)).insert(kdb.Box(0, 0, 360, 360))
    path = tmp_path / "routing_only.gds"
    layout.write(str(path))

    report = run_drc(str(path), "gf180mcu")

    assert report["rule_counts"].get(RULE, 0) == 0
    assert RULE in report["coverage"]["rules_skipped"]


def _patch_synthetic_deck(monkeypatch, rules):
    monkeypatch.setattr("klayout_tools.drc.get_deck", lambda name: rules)
    monkeypatch.setattr("klayout_tools.drc.get_nominal_dbu", lambda name: 0.001)
    monkeypatch.setattr("klayout_tools.drc.get_layer_names", lambda name: {})


def test_scoped_separation_checks_selected_polygon(tmp_path, monkeypatch):
    rule = DrcRule(
        id="metal.spacing.1",
        description="Space from the selected secondary metal",
        layer=(46, 0),
        other_layer=(41, 0),
        check="separation",
        threshold_dbu=400,
        derived_layer=DerivedLayer(
            base=(75, 0), sized_by_um=1.06, intersect_with=(41, 0), mode="scope_other"
        ),
    )
    _patch_synthetic_deck(monkeypatch, [rule])
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(46, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(layout.layer(41, 0)).insert(kdb.Box(1100, 0, 1360, 260))
    top.shapes(layout.layer(75, 0)).insert(kdb.Box(1000, 0, 1260, 260))
    path = tmp_path / "scoped_separation.gds"
    layout.write(str(path))

    report = run_drc(str(path), "synthetic")
    assert report["rule_counts"] == {rule.id: 1}


@pytest.mark.parametrize(
    ("check", "other_layer", "intersect_with", "error"),
    [
        ("enclosing", (41, 0), None, "requires intersect_with"),
        ("enclosing", None, (46, 0), "requires other_layer"),
        ("width", (41, 0), (46, 0), "requires a two-layer check"),
    ],
)
def test_scope_other_rejects_invalid_declaration(
    tmp_path, monkeypatch, check, other_layer, intersect_with, error
):
    rule = DrcRule(
        id=RULE,
        description="Invalid scope declaration",
        layer=(46, 0),
        other_layer=other_layer,
        check=check,
        threshold_dbu=400,
        derived_layer=DerivedLayer(
            base=(75, 0),
            sized_by_um=1.06,
            intersect_with=intersect_with,
            mode="scope_other",
        ),
    )
    _patch_synthetic_deck(monkeypatch, [rule])
    layout = kdb.Layout()
    layout.dbu = 0.001
    _draw_stack(layout, "TOP", 0.53, 13.18)
    path = tmp_path / "missing_operand.gds"
    layout.write(str(path))

    with pytest.raises(DrcError, match=rf"{RULE}.*scope_other.*{error}"):
        run_drc(str(path), "synthetic")


@pytest.mark.parametrize("absent", [(46, 0), (42, 0)], ids=["raw-layer", "zone-input"])
def test_scope_other_skips_when_declared_input_absent(tmp_path, monkeypatch, absent):
    """A declared but undrawn input makes the rule inapplicable."""
    _patch_synthetic_deck(
        monkeypatch,
        [
            DrcRule(
                id="metal.enclosing.via1.1",
                description="synthetic: scope_other with an undrawn input",
                layer=(46, 0),
                other_layer=(41, 0),
                check="enclosing",
                threshold_dbu=400,
                derived_layer=DerivedLayer(
                    base=(75, 0),
                    sized_by_um=1.06,
                    intersect_with=(42, 0),
                    mode="scope_other",
                ),
            )
        ],
    )
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, box in (
        ((75, 0), kdb.Box(50, 50, 150, 150)),
        ((42, 0), kdb.Box(0, 0, 200, 200)),
        ((46, 0), kdb.Box(0, 0, 200, 200)),
        ((41, 0), kdb.Box(100, 100, 126, 126)),
    ):
        if layer != absent:
            top.shapes(layout.layer(*layer)).insert(box)
    path = tmp_path / "scope_other_raw_absent.gds"
    layout.write(str(path))

    report = run_drc(str(path), "synthetic")

    assert "metal.enclosing.via1.1" in report["coverage"]["rules_skipped"]
    assert {
        "id": "metal.enclosing.via1.1",
        "reason": "no_applicable_geometry",
    } in report["coverage"]["inapplicable"]
