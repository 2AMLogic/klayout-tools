"""Regression coverage for routed recognition pins and spiral geometry limits."""

from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError
from klayout_tools.gen_spiral_inductor import SHAPES
from test_gen_spiral_inductor import _gen, _layout, _region
from test_gen_spiral_inductor import pdk_root as pdk_root

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("turns", [1.25, 3.0])
def test_recognised_spiral_connects_both_external_routes(
    tmp_path, pdk_root, shape, turns
):
    report, gds = _gen(
        tmp_path,
        pdk_root,
        "ihp-sg13g2",
        shape=shape,
        turns=turns,
        recognition_marker=True,
    )
    layout = _layout(gds)
    assert_transcribed_rules_pass(run_drc(gds, "sg13g2"))
    for port, metal in zip(report["ports"], (134, 126), strict=True):
        assert (port["layer"]["layer"], port["layer"]["datatype"]) == (metal, 0)
        x = round(port["x_um"] / layout.dbu)
        y = round(port["y_um"] / layout.dbu)
        half = round(port["width_um"] / (2 * layout.dbu))
        route = kdb.Box(x - half, y - 4 * half, x + half, y)
        top = layout.top_cell()
        top.shapes(layout.layer(metal, 0)).insert(route)
        top.shapes(layout.layer(metal, 25)).insert(
            kdb.Text(port["name"] + "_EXT", kdb.Trans(route.center()))
        )
    layout.write(gds)
    extracted = run_extract(gds, "sg13g2", output=str(tmp_path / "routed.spice"))
    assert extracted["device_counts"] == {"inductor": 1}
    assert extracted["devices"][0]["nets"] == {
        "a": "PLUS_EXT",
        "b": "MINUS_EXT",
        "sub": "vsubs",
    }


@pytest.mark.parametrize("level", range(2, 7))
def test_recognition_rejects_unsupported_winding_levels(tmp_path, pdk_root, level):
    with pytest.raises(GenError, match="recognition_marker requires"):
        _gen(
            tmp_path,
            pdk_root,
            "ihp-sg13g2",
            winding_metal=level,
            recognition_marker=True,
        )


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("turns", [5.25, 5.5, 7.0])
def test_overfilled_winding_is_rejected(tmp_path, pdk_root, shape, turns):
    with pytest.raises(GenError, match="fewer turns"):
        _gen(tmp_path, pdk_root, shape=shape, turns=turns)
    assert not (tmp_path / "spiral.gds").exists()


def test_invalid_geometry_preserves_previous_gds(tmp_path, pdk_root):
    _, gds = _gen(tmp_path, pdk_root)
    previous = Path(gds).read_bytes()
    with pytest.raises(GenError, match="underpass via"):
        _gen(tmp_path, pdk_root, turns=4.75)
    assert Path(gds).read_bytes() == previous


@pytest.mark.parametrize(
    ("variant", "width"),
    [
        ("sky130A", 1.6),
        ("gf180mcuD", 0.3),
        ("ihp-sg13g2", 2.0),
        ("ihp-sg13cmos5l", 1.65),
    ],
)
def test_width_must_fit_multiple_via_cuts(tmp_path, pdk_root, variant, width):
    with pytest.raises(GenError, match="width_um.*2x2"):
        _gen(tmp_path, pdk_root, variant, width_um=width)


@pytest.mark.parametrize("shape", SHAPES)
def test_gf180_top_metal_spacing_below_mt2a_is_rejected(tmp_path, pdk_root, shape):
    # 0.40 clears the curated metal5.space rule but not the native MT.2a.
    for spacing in (0.40, 0.455):  # Reproducer and last grid step below MT.2a.
        with pytest.raises(GenError, match=r"spacing_um.*MT\.2a.*0\.46"):
            _gen(tmp_path, pdk_root, "gf180mcuD", shape=shape, spacing_um=spacing)
        assert not (tmp_path / "spiral.gds").exists()
    _, gds = _gen(tmp_path, pdk_root, "gf180mcuD", shape=shape, spacing_um=0.46)
    layout = _layout(gds)
    assert _region(layout, (81, 0)).space_check(round(0.46 / layout.dbu)).is_empty()
    # Metal4 is not the top metal: the same variant accepts 0.40 there.
    _, gds = _gen(
        tmp_path, pdk_root, "gf180mcuD", shape=shape, spacing_um=0.40, winding_metal=4
    )
    assert not _region(_layout(gds), (46, 0)).is_empty()


def test_final_leg_must_fit_multiple_via_cuts(tmp_path, pdk_root):
    # A 5 um final leg fits one cut longitudinally, but cannot fit a 2x2 array.
    with pytest.raises(GenError, match="innermost leg 5 um.*2x2"):
        _gen(tmp_path, pdk_root, outer_diameter_um=70, turns=3.25)


@pytest.mark.parametrize(
    ("variant", "level"), [("ihp-sg13g2", 6), ("ihp-sg13cmos5l", 5)]
)
def test_topmetal1_spacing_limit_in_database_units(tmp_path, pdk_root, variant, level):
    _, gds = _gen(tmp_path, pdk_root, variant, winding_metal=level, spacing_um=1.64)
    assert not _region(_layout(gds), (126, 0)).is_empty()
    # The exact width clears the metal rule and reaches the separate via-fit check.
    with pytest.raises(GenError, match="width_um 1.64 cannot enclose a 2x2"):
        _gen(tmp_path, pdk_root, variant, winding_metal=level, width_um=1.64)
    for key, value in (("spacing_um", 1.639), ("width_um", 1.639)):
        with pytest.raises(GenError, match=f"{key}.*below the .* minimum"):
            _gen(tmp_path, pdk_root, variant, winding_metal=level, **{key: value})


#: (winding level, width the adjacent-edge rules make too narrow, width that
#: drew a 3x3 array on the plain rule alone, the binding rule) per sky130 pair.
_ADJACENT_PAIRS = [
    (3, 0.63, 0.92, "met2.enclosing_adjacent.via.1"),
    (4, 0.74, 1.14, "met2.enclosing_adjacent.via2.1"),
    (5, 0.74, 1.14, "met3.enclosing_adjacent.via3.1"),
]


@pytest.mark.parametrize(("level", "narrow", "_", "rule"), _ADJACENT_PAIRS)
def test_landing_too_narrow_for_adjacent_edge_enclosure_is_rejected(
    tmp_path, pdk_root, level, narrow, _, rule
):
    with pytest.raises(GenError, match=f"width_um {narrow:g} cannot enclose.*{rule}"):
        _gen(tmp_path, pdk_root, winding_metal=level, width_um=narrow)
    assert not (tmp_path / "spiral.gds").exists()


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize(("level", "_", "width", "rule"), _ADJACENT_PAIRS)
def test_via_landing_meets_adjacent_edge_enclosure(
    tmp_path, pdk_root, shape, level, _, width, rule
):
    report, gds = _gen(
        tmp_path, pdk_root, shape=shape, winding_metal=level, width_um=width
    )
    verdict = run_drc(gds, "sky130")
    assert not [v["rule"] for v in verdict["violations"] if "enclosing" in v["rule"]]
    assert_transcribed_rules_pass(verdict)
    assert report["inductor"]["via_cuts_per_side"] == 2


@pytest.mark.parametrize("shape", SHAPES)
def test_innermost_leg_keeps_spacing_across_the_opening(tmp_path, pdk_root, shape):
    params = {"width_um": 6.93, "spacing_um": 2.412, "turns": 1.0}
    with pytest.raises(GenError, match="across the opening"):
        _gen(tmp_path, pdk_root, "ihp-sg13cmos5l", outer_diameter_um=24.635, **params)
    _, gds = _gen(
        tmp_path, pdk_root, "ihp-sg13cmos5l", outer_diameter_um=25.614, **params
    )
    assert_transcribed_rules_pass(run_drc(gds, "sg13cmos5l"))


def test_octagonal_innermost_end_never_touches_an_enclosing_corner(tmp_path, pdk_root):
    # The innermost end met an enclosing 45-degree leg edge-on, a zero gap the
    # trim search skipped, so the winding touched itself (met1.space.1 and
    # met1.width.1); the end is now trimmed until it keeps spacing_um.
    _, gds = _gen(
        tmp_path,
        pdk_root,
        shape="octagonal",
        winding_metal=2,
        width_um=0.62,
        spacing_um=0.295,
        outer_diameter_um=67.905,
        turns=9.75,
    )
    assert_transcribed_rules_pass(run_drc(gds, "sky130"))
