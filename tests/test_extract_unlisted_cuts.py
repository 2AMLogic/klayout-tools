"""``parasitics.nets[].unlisted_cut_count`` and the poly contacts of a deck
without a poly sheet resistance (issue #10571, review of PR #10609).

``cut_landings`` lists a cut that overlaps a conductor on both sides. The star
leaves every other cut out too, so the report counts those per net: an empty
list with a zero count is the only way to read "this net has no cuts".
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from test_extract import (
    _make_sky130_mim_layout_with_far_away_routing,
    _write_gds,
    run_extract,
)

ROOT = Path(__file__).parent.parent


def _layout(shapes, labels, dbu: float = 0.001) -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    for layer, *box in shapes:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    for layer, text, x, y in labels:
        top.shapes(layout.layer(*layer)).insert(kdb.Text(text, kdb.Trans(x, y)))
    return layout


def _cuts_by_net(layout: kdb.Layout, deck: str, tmp_path) -> dict[str, tuple]:
    """``{net: ([(lower, upper, count, ohm)], unlisted_cut_count)}``."""
    path = _write_gds(layout, tmp_path / "cuts.gds")
    report = run_extract(
        path, deck, output=str(tmp_path / "cuts.spice"), parasitics=True
    )
    return {
        entry["net"]: (
            [tuple(landing.values()) for landing in entry["cut_landings"]],
            entry["unlisted_cut_count"],
        )
        for entry in report["parasitics"]["nets"]
    }


@pytest.mark.parametrize(
    ("deck", "m1_pin", "poly_ohm", "sd_ohm"),
    [("sg13g2", (8, 25), 15.0, 17.0), ("sg13cmos5l", (8, 2), None, None)],
)
def test_gate_contacts_are_listed_without_a_poly_sheet_resistance(
    tmp_path, deck, m1_pin, poly_ohm, sd_ohm
):
    """Neither IHP deck curates a poly sheet resistance. The gate net's two
    contacts are landings all the same, at the deck's contact price where it
    has one. ``D``'s third contact lies on field oxide under Metal1 alone."""
    activ, gatpoly, cont, metal1 = (1, 0), (5, 0), (6, 0), (8, 0)
    layout = _layout(
        [
            (activ, 0, 0, 2000, 1000),
            (gatpoly, 900, -200, 1030, 1500),
            (gatpoly, 600, 1500, 1400, 2000),
            (cont, 700, 1650, 860, 1810),
            (cont, 1100, 1650, 1260, 1810),
            (metal1, 600, 1550, 1400, 1950),
            (cont, 300, 400, 460, 560),
            (metal1, 200, 200, 600, 800),
            (cont, 1500, 400, 1660, 560),
            (metal1, 1400, 200, 3000, 800),
            (cont, 2600, 400, 2760, 560),
        ],
        [(m1_pin, "G", 1000, 1600), (m1_pin, "S", 250, 300), (m1_pin, "D", 1450, 300)],
    )
    assert _cuts_by_net(layout, deck, tmp_path) == {
        "G": ([("poly", "metal0", 2, poly_ohm)], 0),
        "S": ([("nfet_sd", "metal0", 1, sd_ohm)], 0),
        "D": ([("nfet_sd", "metal0", 1, sd_ohm)], 1),
    }


def test_mim_top_plate_via_on_a_routing_via_layer_is_counted_once(tmp_path):
    """sky130 draws the MiM top-plate contact on ``via3``. The top-plate net
    lists no landing and counts that cut, while a routing ``via3`` elsewhere
    stays a priced landing and is not counted a second time."""
    layout = _make_sky130_mim_layout_with_far_away_routing()
    layout.top_cell().shapes(layout.layer(71, 5)).insert(
        kdb.Text("PLATE", kdb.Trans(3500, 500))
    )
    cuts = _cuts_by_net(layout, "sky130", tmp_path)
    assert cuts["PLATE"] == ([], 1)
    assert cuts["FARBOT|FARTOP"] == ([("metal3", "metal4", 1, 3.41)], 0)


def test_mim_top_plate_via_on_its_own_layer_is_counted_once(tmp_path):
    """sg13g2 draws it on ``Vmim``, which is not one of the deck's ``vias``.
    Both capacitor flavours declare that layer, so with one of each drawn
    (``PWell.block`` marks ``rfcmim``) every ``Vmim`` cut is registered twice."""
    metal5, mim, vmim, topmetal1 = (67, 0), (36, 0), (129, 0), (126, 0)
    layout = _layout(
        [
            (metal5, 0, 0, 10000, 10000),
            (mim, 1000, 1000, 9000, 9000),
            (vmim, 3000, 3000, 3420, 3420),
            (vmim, 5000, 3000, 5420, 3420),
            (topmetal1, 2000, 2000, 7000, 7000),
            ((46, 21), 19000, -1000, 31000, 11000),
            (metal5, 20000, 0, 30000, 10000),
            (mim, 21000, 1000, 29000, 9000),
            (vmim, 23000, 3000, 23420, 3420),
            (topmetal1, 22000, 2000, 27000, 7000),
        ],
        [
            ((126, 25), "PLATE", 2500, 2500),
            ((67, 25), "BOTTOM", 500, 500),
            ((126, 25), "RFPLATE", 22500, 2500),
            ((67, 25), "RFBOTTOM", 20500, 500),
        ],
    )
    assert _cuts_by_net(layout, "sg13g2", tmp_path) == {
        "PLATE": ([], 2),
        "BOTTOM": ([], 0),
        "RFPLATE": ([], 1),
        "RFBOTTOM": ([], 0),
    }


def test_a_cut_that_only_abuts_its_conductor_is_not_a_landing(tmp_path):
    """The extraction joins shapes that touch, so an abutting cut is on the
    net, but it shares no area with the conductor and is counted, not listed.
    One cut here abuts the lower conductor and one the upper."""
    li1, mcon, met1 = (67, 20), (67, 44), (68, 20)
    layout = _layout(
        [
            (li1, 0, 0, 1000, 170),
            (mcon, 330, 0, 500, 170),
            (mcon, 700, 0, 870, 170),
            (mcon, 1000, 0, 1170, 170),
            (met1, 500, 0, 2000, 170),
        ],
        [((67, 5), "N", 100, 85)],
    )
    assert _cuts_by_net(layout, "sky130", tmp_path) == {
        "N": ([("metal0", "metal1", 1, 9.3)], 2)
    }


@pytest.mark.parametrize(
    ("deck", "gds", "top", "cut_layers", "listed"),
    [
        (
            "gf180mcu",
            "tests/corpus/gf180mcu/gf180mcu_fd_sc_mcu9t5v0__clkinv_1.gds",
            None,
            [(33, 0), (35, 0)],
            8,
        ),
        (
            "sky130",
            "tests/corpus/sky130/sky130_fd_sc_hd__inv_1.gds",
            None,
            [(66, 44), (67, 44)],
            None,
        ),
        (
            "sg13g2",
            "blocks/sg13g2-pa/output/sg13g2_inv_1.gds",
            "sg13g2_inv_1",
            [(6, 0), (19, 0)],
            12,
        ),
        (
            "asap7",
            "blocks/asap7-stdcells/output/AND2x1_A7S_75t_R.gds",
            None,
            [(18, 0), (88, 0), (21, 0)],
            3,
        ),
    ],
)
def test_every_drawn_cut_is_listed_or_counted(
    tmp_path, deck, gds, top, cut_layers, listed
):
    """The two fields together account for each merged cut polygon drawn in
    the cell. On asap7 only the ``V1`` cuts are landings: ``V0`` and the
    source/drain trench contact land on local interconnect."""
    layout = kdb.Layout()
    layout.read(str(ROOT / gds))
    cell = layout.cell(top) if top else layout.top_cell()
    drawn = sum(
        kdb.Region(cell.begin_shapes_rec(layout.layer(*layer))).merged().count()
        for layer in cut_layers
    )
    report = run_extract(
        str(ROOT / gds),
        deck,
        top=top,
        output=str(tmp_path / "cell.spice"),
        parasitics=True,
    )
    nets = report["parasitics"]["nets"]
    in_list = sum(cut["cut_count"] for net in nets for cut in net["cut_landings"])
    unlisted = sum(net["unlisted_cut_count"] for net in nets)
    assert in_list + unlisted == drawn > 0
    if listed is not None:
        assert in_list == listed
