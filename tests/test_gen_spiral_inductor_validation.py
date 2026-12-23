"""Regression coverage for routed recognition pins and spiral geometry limits."""

from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.drc_verdicts import assert_transcribed_rules_pass
from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.decks import get_extraction_deck
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import GenError
from klayout_tools.gen_layer_params import pdk_family
from klayout_tools.gen_spiral_inductor import SHAPES, spiral_inductor_layout
from klayout_tools.gen_spiral_inductor_model import lef_metal_names
from klayout_tools.gen_spiral_inductor_rules import (
    check_request,
    spiral_rules,
    stack_metals,
)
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
    (2, 0.64, 0.96, "met1.enclosing_adjacent.mcon.1"),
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


@pytest.mark.parametrize("level", [None, 2])
@pytest.mark.parametrize("width", [0.82, 0.84])
def test_gf180_width_too_narrow_for_the_conditional_side_overlap_is_rejected(
    tmp_path, pdk_root, level, width
):
    # A 2x2 in an 0.82 or 0.84 um trace leaves 0.02 or 0.03 um on three sides
    # of each winding end cut: under 0.04 um beside an adjacent side under
    # 0.06 um, which the native Vn.4c refuses and the curated deck cannot.
    via_level = 4 if level is None else level
    with pytest.raises(
        GenError,
        match=f"width_um {width:g} cannot enclose a 2x2 underpass via on both "
        f"metals.*V{via_level}.3d/V{via_level}.4c",
    ):
        _gen(
            tmp_path,
            pdk_root,
            "gf180mcuD",
            width_um=width,
            **(
                {}
                if level is None
                else {"winding_metal": level + 1, "underpass_metal": level}
            ),
        )
    assert not (tmp_path / "spiral.gds").exists()


@pytest.mark.parametrize("topology", ("single", "symmetric_ct"))
@pytest.mark.parametrize(
    ("width", "cuts"),
    [(0.85, None), (0.86, 2), (1.37, 2), (1.38, 3), (2.19, 3), (2.2, 4)],
)
def test_gf180_arrays_start_at_the_conditional_side_overlap_boundaries(
    topology, width, cuts
):
    # Every landing side gets at least the 0.04 um of Vn.3d/Vn.4c, so a 2x2,
    # a 3x3 and a 4x4 at the 0.36 um large-array spacing need 0.86, 1.38 and
    # 2.20 um; the boundary itself is legal.
    params = {
        "topology": topology,
        "shape": "square",
        "width_um": width,
        "spacing_um": 5.0,
        "outer_diameter_um": 100.0,
        "turns": 1.5,
        "winding_metal": 0,
        "underpass_metal": 0,
    }
    if cuts is None:
        with pytest.raises(GenError, match=f"width_um {width:g} cannot enclose"):
            check_request("gf180mcuD", params)
        return
    rules, _, _ = check_request("gf180mcuD", params)
    assert rules.via_enclosure_um == 0.04
    assert spiral_inductor_layout(params, rules)["via_cuts_per_side"] == cuts


@pytest.mark.parametrize(
    ("family", "winding", "enclosure"),
    [
        ("sky130", 2, 0.065),
        ("sg13g2", 2, 0.011),
        ("sg13g2", 3, 0.006),
        ("sg13g2", 4, 0.006),
        ("sg13g2", 5, 0.006),
        ("sg13cmos5l", 2, 0.011),
        ("sg13cmos5l", 3, 0.006),
        ("sg13cmos5l", 4, 0.006),
    ],
)
def test_non_gf180_landing_keeps_deck_enclosure(family, winding, enclosure):
    # Each landing uses its deck enclosure plus one grid step. On sky130,
    # m1.5 requires 0.060 um around mcon. The IHP cases stay below 0.040 um.
    rules = spiral_rules(family, winding, winding - 1)
    assert rules.via_enclosure_um == pytest.approx(enclosure)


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
    # met1.width.1); the end is now trimmed until it keeps spacing_um. The
    # width is the narrowest met1 landing m1.5 allows (issue #10366).
    _, gds = _gen(
        tmp_path,
        pdk_root,
        shape="octagonal",
        winding_metal=2,
        width_um=0.66,
        spacing_um=0.295,
        outer_diameter_um=69.37,
        turns=9.75,
    )
    assert_transcribed_rules_pass(run_drc(gds, "sky130"))


@pytest.fixture()
def gf180ab_root(tmp_path):
    """Fabricated ``gf180mcuA`` (3LM, thick 30K top) and ``gf180mcuB`` (4LM)
    installs: the GF180 stacks that stop below the family deck's Metal5."""
    root = tmp_path / "pdk_install"
    for variant in ("gf180mcuA", "gf180mcuB"):
        make_install(root, variant, assets=("libs_ref",))
    return root


#: A winding that resolves to A's Metal3 names the variant, the plane and
#: the native rules the curated deck does not model.
_THICK_TOP = (
    r"metal level 3 \(42/0\), gf180mcuA's thick 30K MetalTop.*MT30\.1a.*MT30\.2"
    r".*winding_metal 2 and underpass_metal 1"
)


@pytest.mark.parametrize(
    ("variant", "params", "message"),
    [
        # A's 3-metal and B's 4-metal stacks stop below the family deck's
        # Metal5, so an explicit winding there names a level they lack.
        (
            "gf180mcuA",
            {"winding_metal": 4},
            r"gf180mcuA's 3-metal stack \(Metal1\.\.Metal3.*winding 4, underpass 3$",
        ),
        (
            "gf180mcuB",
            {"winding_metal": 5},
            r"gf180mcuB's 4-metal stack \(Metal1\.\.Metal4.*winding 5, underpass 4$",
        ),
        ("gf180mcuA", {}, _THICK_TOP),
        # Width below MT30.1a and spacing below MT30.2: each used to be
        # accepted against the ordinary metal3 rules and to write a GDS.
        (
            "gf180mcuA",
            {"winding_metal": 3, "width_um": 1.79, "spacing_um": 1.8},
            _THICK_TOP,
        ),
        (
            "gf180mcuA",
            {"winding_metal": 3, "width_um": 5, "spacing_um": 0.28},
            _THICK_TOP,
        ),
    ],
)
def test_request_outside_the_variants_stack_is_refused(
    tmp_path, gf180ab_root, variant, params, message
):
    with pytest.raises(GenError, match=message):
        _gen(tmp_path, gf180ab_root, variant, **params)
    assert not (tmp_path / "spiral.gds").exists()


@pytest.mark.parametrize("shape", SHAPES)
def test_default_winding_is_the_top_of_the_variants_own_stack(
    tmp_path, gf180ab_root, shape
):
    # gf180mcuB's stack ends at Metal4, not at the family deck's Metal5.
    report, gds = _gen(tmp_path, gf180ab_root, "gf180mcuB", shape=shape)
    inductor = report["inductor"]
    assert (inductor["winding_metal_level"], inductor["underpass_metal_level"]) == (
        4,
        3,
    )
    assert _layers(inductor, "winding_layer", "underpass_layer", "via_layer") == [
        46,
        42,
        40,
    ]
    assert [port["layer"]["layer"] for port in report["ports"]] == [46, 42]
    layout = _layout(gds)
    assert not _region(layout, (46, 0)).is_empty()
    assert _region(layout, (81, 0)).is_empty() and _region(layout, (41, 0)).is_empty()
    assert_transcribed_rules_pass(run_drc(gds, "gf180mcu"))


@pytest.mark.parametrize("shape", SHAPES)
def test_gf180mcua_winds_on_the_metals_below_its_thick_top(
    tmp_path, gf180ab_root, shape
):
    # The pair the thick-top refusal names draws a clean winding.
    report, gds = _gen(
        tmp_path, gf180ab_root, "gf180mcuA", shape=shape, winding_metal=2
    )
    inductor = report["inductor"]
    assert (inductor["winding_metal_level"], inductor["underpass_metal_level"]) == (
        2,
        1,
    )
    assert _layers(inductor, "winding_layer", "underpass_layer", "via_layer") == [
        36,
        34,
        35,
    ]
    layout = _layout(gds)
    assert not _region(layout, (36, 0)).is_empty()
    assert _region(layout, (42, 0)).is_empty() and _region(layout, (38, 0)).is_empty()
    assert_transcribed_rules_pass(run_drc(gds, "gf180mcu"))


@pytest.mark.parametrize(
    ("variant", "count"),
    [
        ("sky130A", 6),
        ("gf180mcuA", 3),
        ("gf180mcuB", 4),
        ("gf180mcuC", 5),
        ("gf180mcuD", 5),
        ("gf180mcu", 5),
        ("ihp-sg13g2", 7),
        ("ihp-sg13cmos5l", 5),
    ],
)
def test_stack_metals_are_the_leading_run_of_the_family_ladder(variant, count):
    # The winding's LEF name indexes both tables, so a variant's conductors
    # must be the first ``count`` of the family's ladder, never a rearrangement.
    family = pdk_family(variant)
    metals, names = stack_metals(variant, family)
    assert names == lef_metal_names(family)[:count]
    assert metals == tuple(get_extraction_deck(family).metals[:count])


def _layers(inductor, *keys):
    return [inductor[key]["layer"] for key in keys]
