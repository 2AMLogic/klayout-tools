"""gf180mcu tap pads on ring-less ``mos_array`` / ``diff_pair`` (issue #3648).

The gf180mcu deck enforces ``DF.13_LV`` / ``DF.14_LV`` (every active within
20 um of a well/substrate tap) by default, so the generators' default output
must carry taps of the right polarity -- pads when ``add_guard_ring`` is off,
the ring when it is on -- and still pass the whole deck.
"""

from __future__ import annotations

from itertools import pairwise

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import gen, gen_layer_params
from klayout_tools.decks import gf180mcu
from klayout_tools.drc import run_drc
from klayout_tools.gen import generate
from klayout_tools.gen_tap_pads import _tap_pad_um
from klayout_tools.tap_distance import run_tap_distance

COMP, POLY, PPLUS, NPLUS, NWELL = "22/0", "30/0", "31/0", "32/0", "21/0"

#: gf180mcu's minimum COMP area (um2): ``DF.9`` in the PDK's own runset
#: (``comp.not(otp_mk).with_area(nil, 0.2025.um)``, DRM 7.5 -- issue #10166).
COMP_MIN_AREA_UM2 = 0.2025

#: Every ring-less gf180mcu cell that draws tap pads (issue #10166).
RING_LESS_CELLS = [
    ("mos_array", {"flavor": "nfet"}),
    ("mos_array", {"flavor": "pfet"}),
    ("diff_pair", {"flavor": "nfet", "add_guard_ring": False}),
    ("diff_pair", {"flavor": "pfet", "add_guard_ring": False}),
]


pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "gf180mcuD" / "libs.tech").mkdir(parents=True)
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _gen(root, tmp_path, generator, params, name, variant="gf180mcuD"):
    output = tmp_path / f"{name}.gds"
    report = generate(
        {
            "generator": generator,
            "pdk": {"variant": variant, "root": str(root)},
            "params": params,
            "options": {"output": str(output)},
        }
    )
    return output, report


def _assert_deck_clean_and_in_reach(output, flavor):
    drc_report = run_drc(str(output), "gf180mcu")
    assert drc_report["status"] == "clean", drc_report["violations"]
    # Independent of the deck rule: every gate region is within 20 um of a tap
    # whose implant matches the flavor's tie (Pplus substrate / Nplus well).
    tap_implant = NPLUS if flavor == "pfet" else PPLUS
    taps = run_tap_distance(
        str(output), f"{COMP} & {POLY}", f"{COMP} & {tap_implant}", 20.0
    )
    assert taps["status"] == "pass", taps["violations"]


def _region(layout, spec):
    import klayout.db as kdb

    layer, datatype = (int(v) for v in spec.split("/"))
    return kdb.Region(
        layout.top_cell().begin_shapes_rec(layout.layer(layer, datatype))
    ).merged()


def test_tap_pad_reach_matches_the_deck_rules():
    # The generators size pads for the 3.3V (LV) column; the 5V/6V `.mv.1`
    # rules (15 um, issue #3793) are a separate column and are not pinned here.
    reaches = {
        r.region_spec.max_distance_um
        for r in gf180mcu.DECK
        if r.check == "tap_distance" and r.region_spec.voltage == "lv"
    }
    assert reaches == {gen_layer_params.TAP_PAD_REACH_UM}


@pytest.mark.parametrize("flavor", ["nfet", "pfet"])
@pytest.mark.parametrize("add_guard_ring", [False, True])
@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
def test_default_sized_blocks_are_whole_deck_clean(
    root, tmp_path, generator, add_guard_ring, flavor
):
    output, _ = _gen(
        root,
        tmp_path,
        generator,
        {"flavor": flavor, "add_guard_ring": add_guard_ring},
        f"{generator}_{flavor}_{add_guard_ring}",
    )
    _assert_deck_clean_and_in_reach(output, flavor)


@pytest.mark.parametrize("flavor", ["nfet", "pfet"])
def test_array_wider_than_the_reach_gets_interior_pads(root, tmp_path, flavor):
    """A footprint wider than 20 um needs more than the corner pads."""
    output, report = _gen(
        root,
        tmp_path,
        "mos_array",
        {"flavor": flavor, "rows": 1, "cols": 14, "dummy": 0},
        f"wide_{flavor}",
    )
    bbox = report["bbox_um"]
    assert bbox["x1"] - bbox["x0"] > 20.0
    _assert_deck_clean_and_in_reach(output, flavor)


def test_tap_pads_have_the_flavors_polarity(root, tmp_path):
    import klayout.db as kdb

    for flavor, tap_implant, other_implant in (
        ("nfet", PPLUS, NPLUS),
        ("pfet", NPLUS, PPLUS),
    ):
        output, _ = _gen(root, tmp_path, "mos_array", {"flavor": flavor}, flavor)
        layout = kdb.Layout()
        layout.read(str(output))

        comp, poly = _region(layout, COMP), _region(layout, POLY)
        pads = comp - comp.interacting(poly)
        assert not pads.is_empty()
        # Every pad carries the tie implant and none the device's own.
        assert (pads - _region(layout, tap_implant)).is_empty()
        assert (pads & _region(layout, other_implant)).is_empty()
        if flavor == "pfet":
            assert (pads - _region(layout, NWELL)).is_empty()


def test_pad_geometry_is_on_the_mfg_grid():
    layout = gen._tap_pad_layout((0.123, -0.457, 40.987, 3.331), 0.42, 20.0)
    for pad in layout["pads"]:
        for box in (pad["box_um"], pad["contact_um"]):
            for v in box:
                assert round(v / 0.005) * 0.005 == pytest.approx(v, abs=1e-9)


def test_pad_layout_spacing_and_corner_placement():
    layout = gen._tap_pad_layout((0.0, 0.0, 8.0, 5.0), 0.42, 20.0)
    xs = sorted({round(p["box_um"][0], 2) for p in layout["pads"]})
    # Corner pads only: both ends of the top and bottom sides, none on the
    # (short) left and right sides.
    assert len(layout["pads"]) == 4
    assert xs[0] < 0.0 < xs[-1] + 0.42 and xs[-1] > 7.0

    wide = gen._tap_pad_layout((0.0, 0.0, 45.0, 5.0), 0.42, 20.0)
    top = sorted(p["box_um"][0] for p in wide["pads"] if p["box_um"][1] >= 5.0)
    assert len(top) == 4  # ceil(45 / 20) + 1
    assert max(b - a for a, b in pairwise(top)) <= 20.0


def test_sky130_draws_no_pads(root, tmp_path):
    assert not gen_layer_params._tap_pads_wanted("sky130")
    assert gen_layer_params._tap_pads_wanted("gf180mcu")
    output, _ = _gen(root, tmp_path, "mos_array", {}, "sky130", variant="sky130A")
    assert run_drc(str(output), "sky130")["status"] == "clean"


def test_tap_pad_gate_margins_are_unique_to_tap_distance_families():
    """``gen._pcell_tap_reach_um`` keys on the resolved ring implant margin
    (``diff_pair`` resolves the ring role for every family), so no family
    outside ``_TAP_DISTANCE_FAMILIES`` may share a tap-distance family's."""
    margins = gen_layer_params._tap_pad_ring_implant_margins_um()
    others = {
        fam: m
        for fam, m in gen_layer_params._PDK_RING_IMPLANT_MARGIN_UM.items()
        if fam not in gen_layer_params._TAP_DISTANCE_FAMILIES
    }
    assert margins and all(m > 0.0 for m in margins)
    assert not {fam for fam, m in others.items() if m in margins}


def _tap_pad_ports(report):
    return [p for p in report["ports"] if p["name"].startswith("TAP_PAD")]


def _drawn_pad_centres(output, report):
    """Centres of the tap-only COMP squares (COMP not crossed by poly)."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(output))
    comp, poly = _region(layout, COMP), _region(layout, POLY)
    pads = comp - comp.interacting(poly)
    return sorted(
        (
            round(p.bbox().center().x * layout.dbu, 3),
            round(p.bbox().center().y * layout.dbu, 3),
        )
        for p in pads.each_merged()
    )


@pytest.mark.parametrize(
    ("generator", "params"),
    [
        ("mos_array", {"flavor": "nfet"}),
        ("mos_array", {"flavor": "pfet", "rows": 1, "cols": 14, "dummy": 0}),
        ("diff_pair", {"flavor": "nfet", "add_guard_ring": False}),
        ("diff_pair", {"flavor": "pfet", "add_guard_ring": False}),
    ],
)
def test_tap_pads_are_reported_as_ports(root, tmp_path, generator, params):
    output, report = _gen(root, tmp_path, generator, params, f"ports_{generator}")
    ports = _tap_pad_ports(report)
    assert ports
    assert [p["name"] for p in ports] == [f"TAP_PAD{k}" for k in range(len(ports))]
    assert all(p["net"] is None for p in ports)
    reported = sorted((round(p["x_um"], 3), round(p["y_um"], 3)) for p in ports)
    assert reported == _drawn_pad_centres(output, report)


def test_wide_array_reports_interior_pads(root, tmp_path):
    _, narrow = _gen(root, tmp_path, "mos_array", {"rows": 1, "cols": 2}, "narrow")
    _, wide = _gen(
        root, tmp_path, "mos_array", {"rows": 1, "cols": 14, "dummy": 0}, "wide"
    )
    assert len(_tap_pad_ports(wide)) > len(_tap_pad_ports(narrow)) == 4


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
def test_no_pad_ports_with_ring_or_on_sky130(root, tmp_path, generator):
    _, ringed = _gen(
        root, tmp_path, generator, {"add_guard_ring": True}, f"ring_{generator}"
    )
    assert not _tap_pad_ports(ringed)
    _, sky = _gen(
        root,
        tmp_path,
        generator,
        {"add_guard_ring": False},
        f"sky_{generator}",
        variant="sky130A",
    )
    assert not _tap_pad_ports(sky)


def test_gf180mcu_tap_pad_side_clears_the_minimum_comp_area():
    """The pad has its own size, apart from the ring width (issue #10166):
    0.45um is the smallest 0.005um-grid square at or above ``DF.9``'s
    0.2025um2, and every family that draws no tap pad keeps the default."""
    side = _tap_pad_um("gf180mcu")
    assert side == 0.45
    assert side**2 == pytest.approx(COMP_MIN_AREA_UM2)
    assert (side - 0.005) ** 2 < COMP_MIN_AREA_UM2
    assert gen.GUARD_RING_DEFAULT_WIDTH_UM**2 < COMP_MIN_AREA_UM2
    assert _tap_pad_um("sky130") == gen.GUARD_RING_DEFAULT_WIDTH_UM


def _tap_pad_polygons(layout):
    """The merged COMP polygons no gate crosses: the tap pads."""
    comp, poly = _region(layout, COMP), _region(layout, POLY)
    return comp - comp.interacting(poly)


def _pad_centres_um(layout):
    """``(x, y)`` centre of every tap pad, in um, sorted."""
    dbu = layout.dbu
    return sorted(
        ((b.left + b.right) / 2 * dbu, (b.bottom + b.top) / 2 * dbu)
        for b in (p.bbox() for p in _tap_pad_polygons(layout).each_merged())
    )


@pytest.mark.parametrize(("generator", "params"), RING_LESS_CELLS)
def test_tap_pads_meet_the_minimum_comp_area(root, tmp_path, generator, params):
    """Every tap pad a ring-less gf180mcu cell draws clears ``DF.9``."""
    import klayout.db as kdb

    output, _ = _gen(root, tmp_path, generator, params, "area")
    layout = kdb.Layout()
    layout.read(str(output))
    pads = _tap_pad_polygons(layout)
    assert pads.count() == 4
    side = _tap_pad_um("gf180mcu")
    # The deck measures in integer dbu, where exactly the minimum passes.
    min_area_dbu = round(COMP_MIN_AREA_UM2 / layout.dbu**2)
    for pad in pads.each_merged():
        box = pad.bbox()
        assert (box.width() * layout.dbu, box.height() * layout.dbu) == pytest.approx(
            (side, side)
        )
        assert pad.area() >= min_area_dbu


@pytest.mark.parametrize("generator", ["mos_array", "diff_pair"])
@pytest.mark.parametrize("flavor", ["nfet", "pfet"])
def test_implant_well_ports_and_bbox_follow_the_pad_box(
    root, tmp_path, generator, flavor
):
    """The pad box drives everything drawn or reported around it (issue #10166):
    the tie implant, the pfet well, the ``TAP_PAD<k>`` ports and ``bbox_um``."""
    import klayout.db as kdb

    output, report = _gen(
        root, tmp_path, generator, {"flavor": flavor, "add_guard_ring": False}, "box"
    )
    layout = kdb.Layout()
    layout.read(str(output))
    dbu = layout.dbu
    side = _tap_pad_um("gf180mcu")
    span = _tap_pad_polygons(layout).bbox()

    ports = sorted(_tap_pad_ports(report), key=lambda p: (p["x_um"], p["y_um"]))
    assert [p["width_um"] for p in ports] == pytest.approx([side] * 4)
    centres = _pad_centres_um(layout)
    assert [p["x_um"] for p in ports] == pytest.approx([c[0] for c in centres])
    assert [p["y_um"] for p in ports] == pytest.approx([c[1] for c in centres])

    implant = _region(layout, NPLUS if flavor == "pfet" else PPLUS)
    assert (_tap_pad_polygons(layout) - implant).is_empty()
    margin = round(gen_layer_params._ring_implant_margin_um("gf180mcu") / dbu)
    assert implant.bbox() == span.enlarged(margin, margin)

    outer = implant.bbox()
    if flavor == "pfet":
        well = _region(layout, NWELL).bbox()
        assert (_tap_pad_polygons(layout) - _region(layout, NWELL)).is_empty()
        margin = round(gen_layer_params._ring_well_margin_um("gf180mcu") / dbu)
        # The well encloses the ring box: the pad band, plus half a pad either
        # side of the corner pads' outer edges.
        grown = (well.width() - span.width() - 2 * margin) * dbu
        assert grown == pytest.approx(side, abs=0.015)
        grown = (well.height() - span.height() - 2 * margin) * dbu
        assert grown == pytest.approx(0.0, abs=0.015)
        outer = outer + well

    bbox = report["bbox_um"]
    assert (bbox["x0"], bbox["y0"], bbox["x1"], bbox["y1"]) == pytest.approx(
        (outer.left * dbu, outer.bottom * dbu, outer.right * dbu, outer.top * dbu)
    )


def test_pads_on_every_side_report_that_sides_normal():
    """A footprint taller than the reach gets left and right pads too, and each
    reported port faces out of the side its pad sits on."""
    from klayout_tools import gen_tap_pads

    layout = gen._tap_pad_layout((0.0, 0.0, 3.0, 45.0), 0.45, 20.0)
    ports = gen_tap_pads._tap_pad_ports(layout, {"layer": 34, "datatype": 0})
    assert len(ports) == len(layout["pads"]) == 8
    assert sorted(p["direction_deg"] for p in ports) == [
        0,
        0,
        90,
        90,
        180,
        180,
        270,
        270,
    ]
    assert [p["width_um"] for p in ports] == pytest.approx([0.45] * 8)
    assert gen_tap_pads._tap_pad_ports(None, {}) == []
