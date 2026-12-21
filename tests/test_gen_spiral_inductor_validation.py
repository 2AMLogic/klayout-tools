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
        _gen(tmp_path, pdk_root, turns=5.0)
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


def test_final_leg_must_fit_multiple_via_cuts(tmp_path, pdk_root):
    # A 6 um final leg fits one cut longitudinally, but cannot fit a 2x2 array.
    with pytest.raises(GenError, match="innermost leg.*2x2"):
        _gen(tmp_path, pdk_root, outer_diameter_um=61)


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
