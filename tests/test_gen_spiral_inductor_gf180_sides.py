"""GF180 spiral landing geometry against the native conditional side-overlap rules."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.gen_spiral_inductor import SHAPES, via_array_extent
from klayout_tools.gen_spiral_inductor_rules import check_request
from test_gen_spiral_inductor import _FAMILIES, _gen, _layout, _region
from test_gen_spiral_inductor import pdk_root as pdk_root
from test_gen_spiral_inductor_symmetric import _family, _symmetric

pytestmark = pytest.mark.usefixtures("pdk_isolation")


#: GF180MCU DRM ``Vn.3d``/``Vn.4c`` (native ``rule_decks/via.rb``): a lower- or
#: upper-metal side overlapping a via cut by under 0.04 um needs 0.06 um on
#: both adjacent sides. The curated deck transcribes neither, so a landing is
#: measured against them here in database units.
_GF180_NARROW_SIDE_DB = 40
_GF180_ADJACENT_SIDE_DB = 60
_ADJACENT_SIDES = (
    ("left", "bottom"),
    ("bottom", "right"),
    ("right", "top"),
    ("top", "left"),
)


def _side_overlaps(cut, metal, probe_um=2.0):
    """Overlap (DBU) of ``metal`` beyond each side of the cut box ``cut``: the
    run of metal outward from that side across its whole length, which is the
    margin the native projection-metric check reads on a landing's
    axis-aligned edges and never more. A side with no metal edge within
    ``probe_um`` reports the probe."""
    probe = round(probe_um * 1000)
    x0, y0, x1, y1 = cut.left, cut.bottom, cut.right, cut.top
    strips = {
        "left": kdb.Box(x0 - probe, y0, x0, y1),
        "bottom": kdb.Box(x0, y0 - probe, x1, y0),
        "right": kdb.Box(x1, y0, x1 + probe, y1),
        "top": kdb.Box(x0, y1, x1, y1 + probe),
    }
    overlaps = {}
    for side, strip in strips.items():
        gap = (kdb.Region(strip) - metal).bbox()
        if gap.empty():
            overlaps[side] = probe
        elif side == "left":
            overlaps[side] = x0 - gap.right
        elif side == "right":
            overlaps[side] = gap.left - x1
        elif side == "bottom":
            overlaps[side] = y0 - gap.top
        else:
            overlaps[side] = gap.bottom - y1
    return overlaps


def _assert_conditional_side_overlap(cuts, metal, where):
    """``Vn.3d``/``Vn.4c`` on ``metal``: no cut in ``cuts`` has a side
    overlapping by under 0.04 um beside a side overlapping by under 0.06 um;
    equality at either boundary is legal."""
    for polygon in cuts.each():
        overlaps = _side_overlaps(polygon.bbox(), metal)
        for a, b in _ADJACENT_SIDES:
            for side, other in ((a, b), (b, a)):
                if overlaps[side] < _GF180_NARROW_SIDE_DB:
                    assert overlaps[other] >= _GF180_ADJACENT_SIDE_DB, (
                        f"{where}: {side} overlap {overlaps[side]} nm beside "
                        f"{other} overlap {overlaps[other]} nm at {polygon.bbox()}"
                    )


#: gf180mcuD widths at the array-count boundaries the 0.04 um side overlap
#: sets (0.86: the first 2x2, 1.38: the first 3x3, 1.90: the first single-ended
#: 4x4), the reported 1.4 and 2.2, and the default.
_GF180_WIDTHS = (0.86, 1.37, 1.38, 1.4, 1.89, 1.9, 2.2, 5.0)


@pytest.mark.parametrize("turns", (1.25, 3.75))
@pytest.mark.parametrize("width", _GF180_WIDTHS)
@pytest.mark.parametrize("shape", SHAPES)
def test_gf180_via_landing_sides_meet_the_conditional_overlap_rule(
    tmp_path, pdk_root, shape, width, turns
):
    # The underpass used to stop 0.015 um beyond the array's far end beside a
    # side margin under 0.06 um (V4.3d), and a narrow trace gave the winding
    # under 0.04 um on three sides of each end cut (V5.4c).
    _, _, top, below, via = next(f for f in _FAMILIES if f[0] == "gf180mcuD")
    report, gds = _gen(
        tmp_path, pdk_root, "gf180mcuD", shape=shape, width_um=width, turns=turns
    )
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    n = report["inductor"]["via_cuts_per_side"]
    assert n >= 2 and cuts.count() == n * n
    assert (cuts - winding).is_empty() and (cuts - underpass).is_empty()
    for metal, name in ((winding, "winding"), (underpass, "underpass")):
        _assert_conditional_side_overlap(cuts, metal, f"width_um {width} {name}")


#: gf180mcuD widths at the array-count boundaries the 0.04 um side overlap
#: sets (0.86: the first 2x2, 1.38: the first 3x3, 2.20: the first 4x4, spaced
#: by the large-array rule), the reported 1.4, 1.9 and 2.2, and the default,
#: each with the cuts a side it draws.
_GF180_LANDINGS = ((0.86, 2), (1.38, 3), (1.4, 3), (1.9, 3), (2.2, 4), (5.0, 8))


@pytest.mark.parametrize("turns", (1.25, 1.5))
@pytest.mark.parametrize(("width", "n"), _GF180_LANDINGS)
@pytest.mark.parametrize("shape", SHAPES)
def test_symmetric_gf180_landings_meet_the_conditional_overlap_rule(
    tmp_path, pdk_root, shape, width, n, turns
):
    # The leads stopped 0.015 um beyond their arrays' far ends beside a side
    # margin under 0.06 um, and a narrow trace gave the half-windings, the
    # bridge and the tap lead under 0.04 um on three sides of their end cuts.
    _, _, top, below, via = _family("gf180mcuD")
    report, gds = _symmetric(
        tmp_path, pdk_root, "gf180mcuD", shape=shape, width_um=width, turns=turns
    )
    layout = _layout(gds)
    winding, underpass, cuts = (
        _region(layout, top),
        _region(layout, below),
        _region(layout, via),
    )
    assert report["inductor"]["via_cuts_per_side"] == n
    rules, _, _ = check_request(
        "gf180mcuD",
        {
            "topology": "symmetric_ct",
            "width_um": width,
            "spacing_um": 5.0,
            "outer_diameter_um": 100.0,
            "winding_metal": 0,
            "underpass_metal": 0,
        },
    )
    half = round(via_array_extent(n, rules) / layout.dbu) + 1
    landings = report["inductor"]["landings"]
    assert sorted(landings) == ["ct", "inner_minus", "inner_plus", "minus", "plus"]
    for name, (x, y) in landings.items():
        cx, cy = round(x / layout.dbu), round(y / layout.dbu)
        landing = cuts.interacting(
            kdb.Region(kdb.Box(cx - half, cy - half, cx + half, cy + half))
        )
        assert landing.count() == n * n, name
        assert (landing - winding).is_empty()
        assert (landing - underpass).is_empty()
        for metal, label in ((winding, "winding"), (underpass, "underpass")):
            _assert_conditional_side_overlap(landing, metal, f"{name} {label}")
