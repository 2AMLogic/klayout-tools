"""`klt gen bjt_array`'s shared base well clears sky130's `difftap.10` (#9050).

Each unit's base-tie pad is a `tap` shape under `nsdm` sitting flush with the
top and bottom of the units' bounding box, so the shared Nwell's margin around
that box is the whole of its enclosure of the pad. sky130's `difftap.10` asks
0.18um there; the generic `WELL_ENCLOSURE_MARGIN_UM` (0.15um) fell short on
every sky130 `bjt_array`. The well now takes the n-tap ring's own sky130
margin (`_ring_well_margin_um`, 0.2um, issue #3115) through a hidden
`well_margin_um` PCell param, threaded like `unit_implant_margin_um`.
"""

from __future__ import annotations

import math
from functools import partial

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from klayout_tools.gen_hbt import bjt_array_layer_params
from klayout_tools.gen_layer_params import (
    _bjt_unit_implant_margin_um,
    _ring_well_margin_um,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_make_install = partial(make_install, assets=())

_SKY130_VARIANT = "sky130A"
_GF180MCU_VARIANT = "gf180mcuD"
_SG13G2_VARIANT = "ihp-sg13g2"

# sky130 `difftap.10`: `nwell.enclosing(tap.not(uhvi).and(nsdm), 0.18, euclidian)`
# in the PDK's `sky130A.lydrc` (open-pdks `f6eeac7dad`), a line of the deck's
# `if FEOL ... end` block, which ships `FEOL = false`. The curated deck carries
# it as `tap.enclosed.nwell.1` once #9037 lands; the threshold is read from that
# rule when it exists and from this constant until then.
_SKY130_DIFFTAP_10_RULE_ID = "tap.enclosed.nwell.1"
_SKY130_DIFFTAP_10_UM = 0.18

_SKY130_NWELL = (64, 20)
_SKY130_DIFF = (65, 20)
_SKY130_TAP = (65, 44)
_SKY130_NSDM = (93, 44)
_SKY130_PSDM = (94, 20)
_SKY130_UHVI = (74, 22)

_GF180MCU_NWELL = (21, 0)
_GF180MCU_COMP = (22, 0)

#: sky130A `bjt_array` requests spanning the issue's evidence table plus the
#: ring-gap and off-grid shapes the wider well also has to stay clean on.
_SKY130_CASES = {
    "defaults": {},
    "single_unit_without_ring": {
        "rows": 1,
        "cols": 1,
        "add_collector_ring": False,
    },
    "common_centroid_2x3": {
        "rows": 2,
        "cols": 3,
        "topology": "common_centroid",
        "dummy": 1,
    },
    "plain_array_without_ring": {
        "rows": 3,
        "cols": 3,
        "topology": "array",
        "dummy": 0,
        "add_collector_ring": False,
    },
    "ring_gap": {"ring_gap_side": "N", "ring_gap_um": 1.0, "ring_gap_offset_um": -0.2},
    "off_grid_emitter": {"emitter_um": 0.61, "rows": 1, "cols": 2, "dummy": 0},
}


@pytest.fixture()
def both_pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, _SKY130_VARIANT)
    _make_install(root, _GF180MCU_VARIANT)
    return root


def _difftap_10_um() -> float:
    """`difftap.10`'s threshold in um: the curated deck's once #9037 carries
    the rule, the named constant above until then."""
    from klayout_tools.decks import get_deck

    rules = [r for r in get_deck("sky130") if r.id == _SKY130_DIFFTAP_10_RULE_ID]
    return rules[0].threshold_dbu / 1000 if rules else _SKY130_DIFFTAP_10_UM


def _generate_bjt_array(tmp_path, root, variant, params):
    output = tmp_path / "bjt.gds"
    report = generate(
        {
            "generator": "bjt_array",
            "pdk": {"variant": variant, "root": str(root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    return output, report


def _read_top(gds_path):
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds_path))
    return layout, layout.top_cell()


def _region(layout, top, pair):
    import klayout.db as kdb

    return kdb.Region(top.begin_shapes_rec(layout.layer(*pair))).merged()


def _um(dbu, box):
    """`(left, bottom, right, top)` of a dbu `Box`, in um."""
    return tuple(v * dbu for v in (box.left, box.bottom, box.right, box.top))


def test_sky130_bjt_array_well_margin_clears_difftap_10():
    """`bjt_array` resolves a sky130 well margin above the `difftap.10`
    threshold -- the value the n-tap ring already clears it with (issue
    #3115) -- and lifts no other family's."""
    resolved = bjt_array_layer_params({"variant": _SKY130_VARIANT}, {})
    assert resolved["well_margin_um"] == _ring_well_margin_um("sky130")
    assert resolved["well_margin_um"] > _difftap_10_um()
    # gf180mcu declares no ring well margin: its well keeps the generic one.
    resolved_gf = bjt_array_layer_params({"variant": _GF180MCU_VARIANT}, {})
    assert resolved_gf["well_margin_um"] == gen.WELL_ENCLOSURE_MARGIN_UM
    # sg13g2 places the PDK's HBT cell and resolves no base-layer params.
    assert bjt_array_layer_params({"variant": _SG13G2_VARIANT}, {}) == {}


@pytest.mark.parametrize("params", _SKY130_CASES.values(), ids=_SKY130_CASES)
def test_sky130_bjt_array_nwell_encloses_base_tie_taps(tmp_path, both_pdk_root, params):
    """The rule's own expression on the drawn sky130A layout is empty, the
    well's margin around the units is the resolved one, and `klt drc --deck
    sky130` stays clean."""
    output, _ = _generate_bjt_array(tmp_path, both_pdk_root, _SKY130_VARIANT, params)
    layout, top = _read_top(output)
    dbu = layout.dbu
    nwell = _region(layout, top, _SKY130_NWELL)
    diff = _region(layout, top, _SKY130_DIFF)
    tap = _region(layout, top, _SKY130_TAP)
    nsdm = _region(layout, top, _SKY130_NSDM)
    uhvi = _region(layout, top, _SKY130_UHVI)

    threshold_dbu = int(round(_difftap_10_um() / dbu))
    assert nwell.enclosing_check((tap - uhvi) & nsdm, threshold_dbu).is_empty()

    # Liveness: the base-tie pads are tap-under-nsdm shapes inside the well,
    # flush with the top and bottom of the units' box (the collector ring is
    # the only `tap` outside it). The well is what covers them -- shrinking it
    # back to the generic margin makes this very check fire.
    base_ties = tap.overlapping(nwell)
    assert not base_ties.is_empty()
    assert base_ties.inside((tap - uhvi) & nsdm).count() == base_ties.count()
    margin_um = _ring_well_margin_um("sky130")
    well_um, diff_um = _um(dbu, nwell.bbox()), _um(dbu, diff.bbox())
    assert well_um == pytest.approx(
        (
            diff_um[0] - margin_um,
            diff_um[1] - margin_um,
            diff_um[2] + margin_um,
            diff_um[3] + margin_um,
        )
    )
    generic_well = nwell.sized(
        -int(round((margin_um - gen.WELL_ENCLOSURE_MARGIN_UM) / dbu))
    )
    assert not generic_well.enclosing_check(base_ties, threshold_dbu).is_empty()

    report = run_drc(str(output), "sky130")
    assert report["status"] == "clean", report["violations"]


def test_gf180mcu_bjt_array_keeps_the_generic_well_and_ring(tmp_path, both_pdk_root):
    """gf180mcu resolves no ring well margin, so its `bjt_array` draws what it
    drew before #9050: the well `WELL_ENCLOSURE_MARGIN_UM` past the units and
    the collector ring 0.61um outside it (0.4 + 0.16 + 0.2 - 0.15um, the
    implant-spacing bound rounded up to 0.01um)."""
    output, _ = _generate_bjt_array(tmp_path, both_pdk_root, _GF180MCU_VARIANT, {})
    layout, top = _read_top(output)
    dbu = layout.dbu
    nwell = _region(layout, top, _GF180MCU_NWELL)
    comp = _region(layout, top, _GF180MCU_COMP)

    units = comp.overlapping(nwell)
    well_um, units_um = _um(dbu, nwell.bbox()), _um(dbu, units.bbox())
    margin = gen.WELL_ENCLOSURE_MARGIN_UM
    assert well_um == pytest.approx(
        (
            units_um[0] - margin,
            units_um[1] - margin,
            units_um[2] + margin,
            units_um[3] + margin,
        )
    )

    ring = comp.outside(nwell)
    assert ring.count() == 1
    ring_w_um = gen.CONTACT_SIZE_UM + 2 * gen.ENCLOSURE_MARGIN_UM
    outer_um = _um(dbu, ring.bbox())
    inner_um = (
        outer_um[0] + ring_w_um,
        outer_um[1] + ring_w_um,
        outer_um[2] - ring_w_um,
        outer_um[3] - ring_w_um,
    )
    assert pytest.approx(
        (
            well_um[0] - inner_um[0],
            well_um[1] - inner_um[1],
            inner_um[2] - well_um[2],
            inner_um[3] - well_um[3],
        )
    ) == (0.61, 0.61, 0.61, 0.61)

    report = run_drc(str(output), "gf180mcu")
    assert report["status"] == "clean", report["violations"]


def test_sky130_bjt_array_wider_well_keeps_the_collector_ring_in_place(
    tmp_path, both_pdk_root
):
    """With `add_collector_ring` the ring's inner edge is the collector gap
    -- `BJT_COLLECTOR_GAP_UM`, or the larger gap that keeps the ring's implant
    `MIN_SAME_LAYER_SPACING_UM` off the units' implants -- outside the well,
    and `describe`'s `COLL_*` ports sit on the ring that was drawn."""
    output, report = _generate_bjt_array(tmp_path, both_pdk_root, _SKY130_VARIANT, {})
    layout, top = _read_top(output)
    dbu = layout.dbu
    nwell = _region(layout, top, _SKY130_NWELL)
    diff = _region(layout, top, _SKY130_DIFF)
    tap = _region(layout, top, _SKY130_TAP)
    psdm = _region(layout, top, _SKY130_PSDM)

    ring = tap.outside(nwell)
    assert ring.count() == 1
    ring_w_um = gen.CONTACT_SIZE_UM + 2 * gen.ENCLOSURE_MARGIN_UM
    well_um, outer_um = _um(dbu, nwell.bbox()), _um(dbu, ring.bbox())
    gaps_um = (
        well_um[0] - (outer_um[0] + ring_w_um),
        well_um[1] - (outer_um[1] + ring_w_um),
        (outer_um[2] - ring_w_um) - well_um[2],
        (outer_um[3] - ring_w_um) - well_um[3],
    )
    margin_um = _ring_well_margin_um("sky130")
    implant_margin_um = _bjt_unit_implant_margin_um("sky130")
    unit_pplus = psdm.overlapping(diff)
    overhang_um = _um(dbu, unit_pplus.bbox())[3] - _um(dbu, diff.bbox())[3]
    implant_gap_um = (
        math.ceil(
            (
                gen.MIN_SAME_LAYER_SPACING_UM
                + implant_margin_um
                + overhang_um
                - margin_um
            )
            * 100
        )
        / 100
    )
    collector_gap_um = max(gen.BJT_COLLECTOR_GAP_UM, implant_gap_um)
    assert collector_gap_um >= gen.BJT_COLLECTOR_GAP_UM
    assert gaps_um == pytest.approx((collector_gap_um,) * 4)

    # The ring's own implant is P+ like the units' emitter implants; the gap
    # above is what keeps the two apart by the same-type spacing.
    spacing_dbu = int(round(gen.MIN_SAME_LAYER_SPACING_UM / dbu))
    ring_pplus = psdm.outside(nwell)
    assert ring_pplus.count() == 1
    assert unit_pplus.separation_check(ring_pplus, spacing_dbu).is_empty()
    assert not unit_pplus.separation_check(
        ring_pplus, spacing_dbu + int(round(margin_um / dbu))
    ).is_empty()

    ports = {p["name"]: p for p in report["ports"] if p["name"].startswith("COLL_")}
    assert set(ports) == {"COLL_N", "COLL_S", "COLL_E", "COLL_W"}
    half_um = ring_w_um / 2
    assert ports["COLL_W"]["x_um"] == pytest.approx(outer_um[0] + half_um)
    assert ports["COLL_E"]["x_um"] == pytest.approx(outer_um[2] - half_um)
    assert ports["COLL_S"]["y_um"] == pytest.approx(outer_um[1] + half_um)
    assert ports["COLL_N"]["y_um"] == pytest.approx(outer_um[3] - half_um)
    assert ports["COLL_W"]["y_um"] == pytest.approx(ports["COLL_E"]["y_um"])
    assert ports["COLL_N"]["x_um"] == pytest.approx(ports["COLL_S"]["x_um"])
    for port in ports.values():
        assert port["width_um"] == pytest.approx(ring_w_um)


@pytest.mark.parametrize(
    "family", ["sky130", "gf180mcu"], ids=["sky130_lifted", "gf180mcu_unchanged"]
)
def test_wider_well_narrows_the_collector_gap_without_moving_the_ring(family):
    """`_bjt_array_layout` sizes the collector gap off the well margin as well
    as measuring it from the well, so lifting the margin by what sky130's ring
    margin adds only narrows the gap between well and ring: the ring, and with
    it the spacing between the two implants, is where the generic margin put
    it."""
    args = (0.6, 3, 3, 1, "common_centroid", True)
    implant_um = _bjt_unit_implant_margin_um(family)
    generic = gen._bjt_array_layout(*args, unit_implant_margin_um=implant_um)
    lifted_margin_um = _ring_well_margin_um(family)
    lifted = gen._bjt_array_layout(
        *args, unit_implant_margin_um=implant_um, well_margin_um=lifted_margin_um
    )
    # The same ring: identical grid-snapped offset, and the same band and
    # opening geometry up to the float noise of `0.15 + 0.58` against
    # `0.2 + 0.53`.
    assert lifted["ring_offset_um"] == generic["ring_offset_um"]
    for key in ("inner_box_um", "outer_box_um"):
        assert lifted["ring"][key] == pytest.approx(generic["ring"][key])
    assert lifted["ring"]["gap"] == generic["ring"]["gap"]

    growth_um = lifted_margin_um - gen.WELL_ENCLOSURE_MARGIN_UM
    generic_well, lifted_well = generic["well_box_um"], lifted["well_box_um"]
    assert lifted_well == pytest.approx(
        (
            generic_well[0] - growth_um,
            generic_well[1] - growth_um,
            generic_well[2] + growth_um,
            generic_well[3] + growth_um,
        )
    )
    ring_inner_um = lifted["ring_offset_um"][0] + lifted["ring"]["inner_box_um"][0]
    generic_gap_um = generic_well[0] - ring_inner_um
    lifted_gap_um = lifted_well[0] - ring_inner_um
    assert lifted_gap_um == pytest.approx(generic_gap_um - growth_um)
    assert lifted_gap_um >= gen.BJT_COLLECTOR_GAP_UM
