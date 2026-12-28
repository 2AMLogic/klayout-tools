"""The symmetric centre-tapped winding's estimates, sg13g2 ``inductor3``
recognition and rejections (issue #10069); the geometry, DRC and continuity
tests are in ``test_gen_spiral_inductor_symmetric.py``.
"""

from __future__ import annotations

import math

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_nominal_dbu
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError
from klayout_tools.gen_spiral_inductor import SHAPES
from klayout_tools.gen_spiral_inductor_model import WHEELER_COEFFICIENTS
from test_gen_spiral_inductor import _gen, _layout, _region, _texts, _write_tech_lef
from test_gen_spiral_inductor import pdk_root as pdk_root
from test_gen_spiral_inductor_symmetric import _symmetric

pytestmark = pytest.mark.usefixtures("pdk_isolation")


# --------------------------------------------------------------------------- #
# Estimates
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_report_estimates_are_labelled_by_terminal_pair(
    tmp_path, pdk_root, shape
):
    report, gds = _symmetric(tmp_path, pdk_root, "ihp-sg13g2", shape=shape)
    inductor = report["inductor"]
    estimate = inductor["inductance"]
    k1, k2 = WHEELER_COEFFICIENTS[shape]
    layout = _layout(gds)
    plus = min(_region(layout, (134, 0)).each(), key=lambda p: p.bbox().left).bbox()
    lead = min(_region(layout, (126, 0)).each(), key=lambda p: p.bbox().left).bbox()
    assert plus.bottom > lead.bottom
    outer = (plus.width() + plus.top - lead.bottom) * layout.dbu / 2
    # Each nominal side shrinks by the build on both sides at 1.5 turns.
    inner = outer - 2 * (5.0 + 0.5 * (5.0 + 5.0))
    assert estimate["half_outer_diameter_um"] == pytest.approx(outer)
    assert estimate["half_inner_diameter_um"] == pytest.approx(inner)
    average = (outer + inner) / 2 * 1e-6
    fill = (outer - inner) / (outer + inner)
    half = k1 * 4e-7 * math.pi * 1.5**2 * average / (1 + k2 * fill) * 1e9
    assert estimate["method"] == "modified_wheeler"
    assert estimate["turns_per_half"] == 1.5
    assert estimate["half_value_nh"] == pytest.approx(half, rel=1e-12)
    assert estimate["value_nh"] == pytest.approx(2 * half, rel=1e-12)
    assert (estimate["k1"], estimate["k2"]) == (k1, k2)
    assert "Mohan" in estimate["reference"] and "1999" in estimate["reference"]
    assert inductor["inner_diameter_um"] == inner
    assert estimate["describes"].startswith("series")
    assumptions = " ".join(estimate["assumptions"])
    assert "mutual coupling" in assumptions
    assert "aiding" not in assumptions and "lower bound" not in assumptions
    assert "nominal" in assumptions and "terminal" in assumptions


def test_symmetric_series_resistance_counts_each_metal_once(tmp_path, pdk_root):
    _write_tech_lef(
        pdk_root,
        "sky130A/libs.ref/sky130_fd_sc_hd/techlef/a__nom.tlef",
        [("met5", 0.0285), ("met4", 0.031)],
    )
    report, _ = _symmetric(tmp_path, pdk_root, turns=1.5)
    inductor = report["inductor"]
    series, segments = inductor["series_resistance"], inductor["segments"]
    assert series["winding_ohm"] == pytest.approx(
        0.0285 * 2 * segments["half_winding_um"] / 5.0
    )
    assert series["underpass_ohm"] == pytest.approx(
        0.031 * (2 * segments["outer_lead_um"] + 2 * segments["bridge_um"]) / 5.0
    )
    assert series["tap_lead_ohm"] == pytest.approx(
        0.0285 * segments["tap_lead_um"] / 5.0
    )
    assert series["total_ohm"] == pytest.approx(
        series["winding_ohm"] + series["underpass_ohm"]
    )
    assert series["half_ohm"] == pytest.approx(
        series["total_ohm"] / 2 + series["tap_lead_ohm"]
    )
    assert series["describes"]["total_ohm"].startswith("PLUS")
    assert series["describes"]["half_ohm"].startswith("PLUS")
    assert any("via" in text for text in series["assumptions"])


# --------------------------------------------------------------------------- #
# sg13g2 inductor3 recognition
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("shape", SHAPES)
def test_sg13g2_symmetric_recognition_extracts_an_inductor3(tmp_path, pdk_root, shape):
    report, gds = _symmetric(
        tmp_path, pdk_root, "ihp-sg13g2", shape=shape, recognition_marker=True
    )
    layout = _layout(gds)
    assert _region(layout, (27, 0)).bbox().width() == 100000
    pins = sorted(_region(layout, (27, 2)).each(), key=lambda p: p.bbox().left)
    assert len(pins) == 3
    # Left to right: LA on TopMetal1, LC on TopMetal2, LB on TopMetal1.
    assert [p.bbox().center().x for p in pins] == [2500, 50000, 97500]
    for pin, metal in zip(pins, ((126, 0), (134, 0), (126, 0)), strict=True):
        assert not (kdb.Region(pin) & _region(layout, metal)).is_empty()
    labels = {t.string: t.x for t in _texts(layout, (27, 25)).each()}
    assert set(labels) == {"LA", "LB", "LC"}
    assert labels["LA"] < labels["LC"] < labels["LB"]
    assert {t.string for t in _texts(layout, (63, 0)).each()} == {"inductor3"}
    assert_transcribed_rules_pass(run_drc(gds, "sg13g2"))
    extracted = run_extract(gds, "sg13g2", output=str(tmp_path / "tapped.spice"))
    assert extracted["device_counts"] == {"inductor3": 1}
    assert not [
        w
        for w in extracted["warnings"]
        if "carries an inductor label" in w or "extracts as plain wire" in w
    ]
    assert [(p["layer"]["layer"], p["layer"]["datatype"]) for p in report["ports"]] == [
        (126, 0),
        (126, 0),
        (134, 0),
    ]


@pytest.mark.parametrize("shape", SHAPES)
def test_recognised_symmetric_winding_connects_all_three_external_routes(
    tmp_path, pdk_root, shape
):
    report, gds = _symmetric(
        tmp_path, pdk_root, "ihp-sg13g2", shape=shape, recognition_marker=True
    )
    layout = _layout(gds)
    assert_transcribed_rules_pass(run_drc(gds, "sg13g2"))
    for port in report["ports"]:
        x, y = round(port["x_um"] / layout.dbu), round(port["y_um"] / layout.dbu)
        half = round(port["width_um"] / (2 * layout.dbu))
        metal = port["layer"]["layer"]
        route = kdb.Box(x - half, y - 4 * half, x + half, y)
        top = layout.top_cell()
        top.shapes(layout.layer(metal, 0)).insert(route)
        top.shapes(layout.layer(metal, 25)).insert(
            kdb.Text(port["name"] + "_EXT", kdb.Trans(route.center()))
        )
    layout.write(gds)
    extracted = run_extract(gds, "sg13g2", output=str(tmp_path / "routed.spice"))
    assert extracted["device_counts"] == {"inductor3": 1}
    assert extracted["devices"][0]["nets"] == {
        "a": "PLUS_EXT",
        "b": "MINUS_EXT",
        "c": "CT_EXT",
        "sub": "vsubs",
    }


def test_symmetric_without_the_marker_recognises_nothing_and_other_pairs_refuse(
    tmp_path, pdk_root
):
    _, gds = _symmetric(tmp_path, pdk_root, "ihp-sg13g2")
    layout = _layout(gds)
    assert _region(layout, (27, 0)).is_empty() and _texts(layout, (63, 0)).is_empty()
    assert (
        run_extract(gds, "sg13g2", output=str(tmp_path / "plain.spice"))[
            "device_counts"
        ]
        == {}
    )
    with pytest.raises(GenError, match="requires the met5 winding and met4 underpass"):
        _symmetric(tmp_path, pdk_root, winding_metal=5, recognition_marker=True)
    with pytest.raises(GenError, match="recognition_marker requires"):
        _symmetric(
            tmp_path, pdk_root, "ihp-sg13g2", winding_metal=6, recognition_marker=True
        )


@pytest.mark.parametrize("level", range(2, 7))
def test_symmetric_recognition_rejects_unsupported_winding_levels(
    tmp_path, pdk_root, level
):
    with pytest.raises(GenError, match="recognition_marker requires"):
        _symmetric(
            tmp_path,
            pdk_root,
            "ihp-sg13g2",
            winding_metal=level,
            recognition_marker=True,
        )


# --------------------------------------------------------------------------- #
# Rejections
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"topology": "centred"}, "params.topology must be one of"),
        ({"turns": 2.3}, "multiple of 0.25"),
        ({"turns": 0.75}, "params.turns must be between"),
        ({"outer_diameter_um": 100.005}, "even multiple of the .* grid"),
        ({"turns": 2.25}, "leaves no room"),
        ({"turns": 3.0}, "leaves no room"),
        ({"turns": 2.5}, "leaves no room"),
        ({"width_um": 1.6}, "width_um 1.6 cannot enclose a 2x2"),
    ],
)
def test_invalid_symmetric_requests_are_rejected_with_actionable_errors(
    tmp_path, pdk_root, params, message
):
    with pytest.raises(GenError, match=message):
        _gen(tmp_path, pdk_root, **{"topology": "symmetric_ct", **params})
    assert not (tmp_path / "spiral.gds").exists()


def test_symmetric_octagonal_corners_can_cost_the_innermost_leg_its_landing(
    tmp_path, pdk_root
):
    """The same request draws square: the octagonal corner cut and trim leave
    the innermost leg too short for a multi-cut landing."""
    with pytest.raises(
        GenError,
        match="too short for the underpass via",
    ):
        _symmetric(tmp_path, pdk_root, shape="octagonal", turns=2.0)
    assert not (tmp_path / "symmetric.gds").exists()
    _, gds = _symmetric(tmp_path, pdk_root, shape="square", turns=2.0)
    assert not _region(_layout(gds), (72, 20)).is_empty()


def test_symmetric_underpass_spacing_rule_is_enforced(tmp_path, pdk_root, monkeypatch):
    import klayout_tools.gen_spiral_inductor_rules as rules_module

    original = rules_module.deck_rule
    strict = round(7.0 / get_nominal_dbu("sky130"))

    def strict_underpass(family, check, layer, other=None):
        found = original(family, check, layer, other)
        if check == "space" and layer == (71, 20):
            return ("met4.space.strict", strict)
        return found

    monkeypatch.setattr(rules_module, "deck_rule", strict_underpass)
    with pytest.raises(
        GenError, match="spacing_um 5 um is below the sky130 minimum.*met4.space.strict"
    ):
        _symmetric(tmp_path, pdk_root)
    # The single-ended underpass is one shape: its own spacing rule never binds.
    _, gds = _gen(tmp_path, pdk_root, name="single")
    assert not _region(_layout(gds), (71, 20)).is_empty()


@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_gf180_top_metal_spacing_boundary(tmp_path, pdk_root, shape):
    for spacing in (0.40, 0.455):  # Reproducer and last grid step below MT.2a.
        with pytest.raises(GenError, match=r"spacing_um.*MT\.2a.*0\.46"):
            _symmetric(tmp_path, pdk_root, "gf180mcuD", shape=shape, spacing_um=spacing)
        assert not (tmp_path / "symmetric.gds").exists()
    _, gds = _symmetric(tmp_path, pdk_root, "gf180mcuD", shape=shape, spacing_um=0.46)
    layout = _layout(gds)
    metal = _region(layout, (81, 0))
    assert metal.count() == 3 and metal.space_check(round(0.46 / layout.dbu)).is_empty()
    # The same variant permits the narrower spacing on Metal4.
    _, gds = _symmetric(
        tmp_path, pdk_root, "gf180mcuD", shape=shape, spacing_um=0.4, winding_metal=4
    )
    assert _region(_layout(gds), (46, 0)).count() == 3
