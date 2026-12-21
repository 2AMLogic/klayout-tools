"""Patterned ground shield geometry as written to GDS, and its reported port."""

from __future__ import annotations

from itertools import pairwise

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_extraction_deck
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError
from klayout_tools.gen_layer_params import mfg_grid_um
from klayout_tools.gen_spiral_inductor import SHAPES
from klayout_tools.gen_spiral_inductor_rules import shield_pattern
from klayout_tools.gen_spiral_inductor_shield import ShieldPattern
from test_gen_spiral_inductor import _FAMILIES, _gen, _layout, _region
from test_gen_spiral_inductor import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize(("variant", "family"), [(v, f) for v, f, *_ in _FAMILIES])
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("topology", ["single", "symmetric_ct"])
def test_shield_is_one_isolated_slotted_conductor(
    tmp_path, pdk_root, variant, family, shape, topology
):
    params = {"shape": shape, "topology": topology, "turns": 1.5}
    plain, plain_gds = _gen(
        tmp_path, pdk_root, variant, "plain", shield=False, **params
    )
    result, gds = _gen(tmp_path, pdk_root, variant, shield=True, **params)
    assert_transcribed_rules_pass(run_drc(plain_gds, family))
    assert_transcribed_rules_pass(run_drc(gds, family))

    before, after = _layout(plain_gds), _layout(gds)
    deck = get_extraction_deck(family)
    layer = deck.metals[0]
    shield = _region(after, layer)
    assert _region(before, layer).is_empty()
    assert shield.count() == 1
    polygon = next(shield.each())
    assert polygon.holes() == 0
    # Both pinned IHP runsets also require a 5 nm Metal1 grid.
    grid = round((mfg_grid_um(family, layer) or 0.005) / after.dbu)
    assert all(p.x % grid == p.y % grid == 0 for p in polygon.each_point_hull())

    # Fingers reach each side with gaps that open to the outside. A solid
    # plate or a perimeter strap would each give a single interval here.
    box = before.top_cell().bbox()
    for edge in (
        kdb.Box(0, 0, box.right, grid),
        kdb.Box(0, box.top - grid, box.right, box.top),
        kdb.Box(0, 0, grid, box.top),
        kdb.Box(box.right - grid, 0, box.right, box.top),
    ):
        assert (shield & kdb.Region(edge)).count() >= 3
    assert after.top_cell().bbox() == box
    assert result["bbox_um"] == plain["bbox_um"]
    assert result["inductor"] == plain["inductor"]
    assert result["ports"][:-1] == plain["ports"]
    port = result["ports"][-1]
    assert port["name"] == "SHIELD"
    assert (port["layer"]["layer"], port["layer"]["datatype"]) == layer
    assert polygon.inside(
        kdb.Point(*(round(port[key] / after.dbu) for key in ("x_um", "y_um")))
    )

    assert _region(after, deck.vias[0]).is_empty()
    for other in (*deck.metals[1:], *deck.vias):
        assert (_region(after, other) ^ _region(before, other)).is_empty()


def test_shield_needs_a_separate_level(tmp_path, pdk_root):
    with pytest.raises(GenError, match="shield.*underpass"):
        _gen(tmp_path, pdk_root, winding_metal=2, shield=True)
    assert not (tmp_path / "spiral.gds").exists()


@pytest.mark.parametrize(
    ("variant", "family", "width_um", "gap_um"),
    [
        ("sky130A", "sky130", 0.17, 0.17),
        ("gf180mcuD", "gf180mcu", 0.23, 0.23),
        ("ihp-sg13g2", "sg13g2", 0.16, 0.18),
        ("ihp-sg13cmos5l", "sg13cmos5l", 0.16, 0.18),
    ],
)
def test_small_coil_uses_deck_minima_at_lowest_allowed_levels(
    tmp_path, pdk_root, variant, family, width_um, gap_um
):
    report, gds = _gen(
        tmp_path,
        pdk_root,
        variant,
        shield=True,
        winding_metal=3,
        underpass_metal=2,
        turns=1,
        outer_diameter_um=8,
        width_um=1,
        spacing_um=0.4,
    )
    layout = _layout(gds)
    deck = get_extraction_deck(family)
    assert _region(layout, deck.vias[0]).is_empty()
    assert_transcribed_rules_pass(run_drc(gds, family))
    shield = _region(layout, deck.metals[0])
    edge = shield & kdb.Region(kdb.Box(0, 0, shield.bbox().right, 1))
    fingers = sorted((p.bbox() for p in edge.each()), key=lambda b: b.left)
    assert len(fingers) >= 3
    width, gap = round(width_um / layout.dbu), round(gap_um / layout.dbu)
    assert all(finger.width() == width for finger in fingers)
    assert all(b.left - a.right == gap for a, b in pairwise(fingers))
    assert report["ports"][-1]["width_um"] == pytest.approx(width_um)
    assert report["drc_hints"]["min_spacing_um"] == pytest.approx(gap_um)


@pytest.mark.parametrize(
    ("explicit", "enabled"), [({}, False), ({"shield": True}, True)]
)
def test_default_and_enabled_layouts_are_reproducible(
    tmp_path, pdk_root, explicit, enabled
):
    # Odd grid-step diameter exercises the bottom finger's snapped centre.
    first, a = _gen(tmp_path, pdk_root, name="a", outer_diameter_um=100.005, **explicit)
    second, b = _gen(
        tmp_path, pdk_root, name="b", outer_diameter_um=100.005, shield=enabled
    )
    del first["gds_path"], second["gds_path"]
    assert first == second
    assert kdb.LayoutDiff().compare(_layout(a).top_cell(), _layout(b).top_cell())
    if enabled:
        assert first["ports"][-1]["x_um"] == 50.0


@pytest.mark.parametrize(("turns", "diameter"), [(1, 25), (16, 360)])
def test_shield_at_winding_limits(tmp_path, pdk_root, turns, diameter):
    _, gds = _gen(
        tmp_path, pdk_root, shield=True, turns=turns, outer_diameter_um=diameter
    )
    assert_transcribed_rules_pass(run_drc(gds, "sky130"))
    if turns == 1:
        # One grid step smaller already fails the winding's final-leg spacing.
        with pytest.raises(GenError, match="inner opening or final leg"):
            _gen(tmp_path, pdk_root, turns=turns, outer_diameter_um=diameter - 0.005)


def test_shield_refuses_unbuildable_pattern():
    with pytest.raises(GenError, match="too small for the shield"):
        ShieldPattern.sized(0.5, 0.005, 0.17, 0.17)


@pytest.mark.parametrize("variant", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_shield_fits_inside_a_winding_on_a_finer_grid(tmp_path, pdk_root, variant):
    _, gds = _gen(tmp_path, pdk_root, variant, shield=True, outer_diameter_um=100.004)
    layout = _layout(gds)
    assert _region(layout, (8, 0)).bbox() == kdb.Box(0, 0, 100000, 100000)
    assert layout.top_cell().bbox() == kdb.Box(0, 0, 100004, 100004)


def test_missing_shield_rule_is_reported(monkeypatch):
    import klayout_tools.gen_spiral_inductor_rules as rules

    monkeypatch.setattr(rules, "deck_rule", lambda *_: None)
    with pytest.raises(GenError, match="width and space rules"):
        shield_pattern("sky130", 100)


@pytest.mark.parametrize(
    ("topology", "device"), [("single", "inductor"), ("symmetric_ct", "inductor3")]
)
def test_shield_and_recognised_terminals_extract_separately(
    tmp_path, pdk_root, topology, device
):
    report, gds = _gen(
        tmp_path,
        pdk_root,
        "ihp-sg13g2",
        topology=topology,
        turns=1.5,
        recognition_marker=True,
        shield=True,
    )
    layout = _layout(gds)
    assert_transcribed_rules_pass(run_drc(gds, "sg13g2"))
    # Carry each port outside the recognition marker and name its metal there,
    # including the shield, so extraction can independently identify each net.
    for port in report["ports"]:
        metal = port["layer"]["layer"]
        x = round(port["x_um"] / layout.dbu)
        half = round(port["width_um"] / (2 * layout.dbu))
        route = kdb.Box(x - half, -4 * half, x + half, 0)
        top = layout.top_cell()
        top.shapes(layout.layer(metal, 0)).insert(route)
        top.shapes(layout.layer(metal, 25)).insert(
            kdb.Text(port["name"], kdb.Trans(route.center()))
        )
    layout.write(gds)
    result = run_extract(gds, "sg13g2", output=str(tmp_path / "shielded.spice"))
    assert result["device_counts"] == {device: 1}
    nets = {"a": "PLUS", "b": "MINUS", "sub": "vsubs"}
    if topology == "symmetric_ct":
        nets["c"] = "CT"
    assert result["devices"][0]["nets"] == nets
    shield_nets = [n for n in result["nets"] if n["name"] == "SHIELD"]
    assert len(shield_nets) == 1 and shield_nets[0]["device_count"] == 0
