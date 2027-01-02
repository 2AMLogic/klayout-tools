"""Surviving pad-to-wire pairs from the public ASAP7 UCIe slice."""

import shutil
from collections import Counter

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_pad import trim_via_pads


def _region(layout, cell, layer):
    return kdb.Region(cell.begin_shapes_rec(layout.layer(layer, 0))).merged()


def _repair(layout, top):
    return trim_via_pads(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )


@pytest.mark.parametrize("rotation", [0, 1])
@pytest.mark.parametrize("crowded", [False, True])
def test_pad_faces_wire_with_another_via_further_along_its_side(rotation, crowded):
    # Translate the public slice's landing at (8028, 27432) nm to the origin.
    # Its facing 216 nm side shares 22 nm with a second pad 72 nm away.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1 = layout.layer(19, 0), layout.layer(21, 0)
    via.shapes(m1).insert(kdb.Box(-9, -11, 9, 11))
    via.shapes(v1).insert(kdb.Box(-9, -9, 9, 9))
    turn = kdb.Trans(rotation, False, 0, 0)
    for x, y in ((0, 0), (36, -72)):
        top.insert(kdb.CellInstArray(via.cell_index(), turn * kdb.Trans(x, y)))
    for box in (kdb.Box(-18, -135, 0, 45), kdb.Box(27, -135, 45, 81)):
        top.shapes(m1).insert(box.transformed(turn))
    if crowded:
        # Extending up or down brings a separate wire within the spacing floor.
        for y in (-50, 32):
            top.shapes(m1).insert(kdb.Box(1, y, 25, y + 18).transformed(turn))
    before = _region(layout, top, 19)
    cuts = _region(layout, top, 21)
    master = _region(layout, via, 19)
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    assert report["m1_landing_pad_wire_pairs_extended"] == int(not crowded)
    target = kdb.Box(9, -11, 27, 11).transformed(turn)
    s2 = [
        m
        for row in report["tip_check"]["rules"]
        if row["rule"] == "M1.S.2"
        for m in row["markers"]
    ]
    assert (
        any(kdb.DBox(*m["box_um"]).to_itype(layout.dbu) == target for m in s2)
        == crowded
    )
    if crowded:
        assert (after ^ before).is_empty()
    else:
        assert (before - after).is_empty() and after.count() == before.count()
        assert (after - before).interacting(cuts).is_empty()
    assert (_region(layout, top, 21) ^ cuts).is_empty()
    assert (_region(layout, via, 19) ^ master).is_empty()
    assert _repair(layout, top)["m1_landing_pad_wire_pairs_extended"] == 0
    assert (_region(layout, top, 19) ^ after).is_empty()


def _via12(layout, name="VIA_VIA12", obstruction=None):
    via = layout.create_cell(name)
    via.shapes(layout.layer(19, 0)).insert(kdb.Box(0, 0, 18, 22))
    if obstruction == "v0":
        via.shapes(layout.layer(18, 0)).insert(kdb.Box(0, 2, 18, 20))
    elif obstruction == "multi_cut":
        cuts = via.shapes(layout.layer(21, 0))
        cuts.insert(kdb.Box(0, 2, 8, 20))
        cuts.insert(kdb.Box(10, 2, 18, 20))
    else:
        inset = int(obstruction == "inset")
        via.shapes(layout.layer(21, 0)).insert(kdb.Box(inset, 2, 18 - inset, 20))
    return via


def _notch(rotation, obstruction):
    # Relative to (3042, 34864) nm on the public slice, the 27 nm routed lip
    # faces just 9 nm of a placed pad across a 27 nm notch in the CLK metal.
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), _via12(layout, obstruction=obstruction)
    m1 = layout.layer(19, 0)
    target = via
    if obstruction == "nested":
        target = layout.create_cell("wrapper")
        target.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans()))
    turn = kdb.Trans(rotation, False, 0, 0)
    top.insert(kdb.CellInstArray(target.cell_index(), turn * kdb.Trans(9, 81)))
    route = layout.create_cell("STANDARD_CELL")
    if obstruction == "separate":
        route.shapes(m1).insert(kdb.Box(0, 36, 18, 60))
        route.shapes(m1).insert(kdb.Box(0, 78, 18, 166))
    else:
        route.shapes(m1).insert(kdb.Box(0, 36, 18, 166))
    route.shapes(m1).insert(kdb.Box(0, 36, 45, 54))
    route.shapes(m1).insert(kdb.Box(27, 0, 45, 54))
    top.insert(kdb.CellInstArray(route.cell_index(), turn))
    if obstruction in ("cut", "passive"):
        index = layout.layer(18 if obstruction == "cut" else 112, 0)
        top.shapes(index).insert(kdb.Box(45, 40, 49, 47).transformed(turn))
    if obstruction == "label":
        top.shapes(layout.layer(19, 251)).insert(
            kdb.Text("OTHER", 46, 45).transformed(turn)
        )
    return layout, top, route, turn


@pytest.mark.parametrize("rotation", [0, 1])
@pytest.mark.parametrize(
    "obstruction", [None, "cut", "passive", "label", "inset", "nested", "separate"]
)
def test_routed_notch_opposite_exposed_part_of_via(rotation, obstruction):
    layout, top, route, turn = _notch(rotation, obstruction)
    before, master, cuts = (
        _region(layout, top, 19),
        _region(layout, route, 19),
        _region(layout, top, 21),
    )
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    # Where the lip cannot grow, the notch between the pad and its own wire is
    # filled instead (issue #12600). Via metal nested in another cell, or a pad
    # on another conductor than the lip, leaves nothing to repair.
    filled = obstruction in ("cut", "passive", "label", "inset")
    assert report["m1_landing_pad_wire_pairs_extended"] == int(obstruction is None)
    assert report["m1_landing_notches_filled"] == int(filled)
    s5 = [r for r in report["tip_check"]["rules"] if r["rule"] == "M1.S.5"]
    target_box = kdb.Box(18, 54, 27, 81).transformed(turn)
    assert any(
        kdb.DBox(*m["box_um"]).to_itype(layout.dbu) == target_box
        for r in s5
        for m in r["markers"]
    ) == (obstruction in ("nested", "separate"))
    if obstruction is None:
        # The following V1 enclosure stage may independently add metal at the pad.
        wire_area = kdb.Region(kdb.Box(-20, -20, 80, 64).transformed(turn))
        extension = kdb.Region(kdb.Box(45, 36, 55, 54).transformed(turn))
        assert (((after - before) & wire_area) ^ extension).is_empty()
        assert (before - after).is_empty() and after.count() == before.count()
    else:
        # The lip is never extended.
        assert (before - after).is_empty()
        added = kdb.Region()
        if filled:
            # The fill also gives the cut its 5 nm side, below the pad.
            added = kdb.Region(target_box)
        elif obstruction == "separate":
            # No pass can change the notch, so its M1.S.5 marker stays; the
            # fallback enclosure pass (issue #11085) still closes the cut's
            # top side, an addition that creates no pair.
            added = kdb.Region(kdb.Box(18, 103, 27, 106).transformed(turn))
        assert ((after - before) ^ added).is_empty()
        assert after.count() == before.count()
    assert report["m1_v1_enclosures_repaired"] == int(obstruction in (None, "separate"))
    # A nested via is not an eligible landing, so it is never counted.
    assert report["m1_v1_enclosures_remaining"] == 0
    assert (_region(layout, route, 19) ^ master).is_empty()
    assert (_region(layout, top, 21) ^ cuts).is_empty()
    assert _repair(layout, top)["m1_landing_pad_wire_pairs_extended"] == 0
    assert (_region(layout, top, 19) ^ after).is_empty()


@pytest.mark.parametrize("placement", ["nested", "v0", "multi_cut"])
def test_a_distant_landing_cannot_enable_a_fill_at_an_ineligible_pad(placement):
    layout, top, _, _ = _notch(0, placement)
    # For the nested case even the same master has an eligible placement.
    via = (
        layout.cell("VIA_VIA12")
        if placement == "nested"
        else _via12(layout, "VIA_OTHER")
    )
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(1000, 1000)))
    before = _region(layout, top, 19)

    report = _repair(layout, top)

    assert report["m1_landing_notches_filled"] == 0
    assert (_region(layout, top, 19) ^ before).is_empty()
    (rule,) = report["tip_check"]["rules"]
    assert rule["rule"] == "M1.S.5"
    assert rule["markers"][0]["box_um"] == [0.018, 0.054, 0.027, 0.081]


def test_a_pad_further_along_the_wire_cannot_enable_a_notch_fill():
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), _via12(layout)
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans()))
    # The pad shares the wire's x = 18 edge but ends 170 nm below the notch.
    for box in ((0, 7, 18, 218), (18, 200, 90, 218), (39, 192, 90, 218)):
        top.shapes(layout.layer(19, 0)).insert(kdb.Box(*box))
    before = _region(layout, top, 19)

    report = _repair(layout, top)

    assert report["m1_landing_notches_filled"] == 0
    assert (_region(layout, top, 19) ^ before).is_empty()
    (rule,) = report["tip_check"]["rules"]
    assert rule["rule"] == "M1.S.2"
    (marker,) = rule["markers"]
    assert marker["box_um"] == [0.018, 0.192, 0.039, 0.2]
    assert marker["via_pad"] is False


@pytest.mark.skipif(
    shutil.which("klayout") is None, reason="requires the KLayout binary"
)
@pytest.mark.parametrize(
    "obstruction, counter, cleared",
    [
        # The lip cannot grow over the V0, so the notch is filled (issue
        # #12600): the fill is also the cut's missing enclosure.
        ("cut", "m1_landing_notches_filled", {"V1.M1.EN.1": 1, "M1.S.5": 1}),
        # The fallback enclosure pass's 3 nm strip (issue #11085) keeps the
        # ``M1.S.5`` of a notch between two conductors.
        ("separate", "m1_v1_enclosures_repaired", {"V1.M1.EN.1": 1}),
    ],
)
def test_notch_obstruction_gains_its_enclosure_and_no_deck_marker(
    tmp_path, obstruction, counter, cleared
):
    """Either repair removes ``V1.M1.EN.1`` and adds no marker."""
    layout, top, _, _ = _notch(0, obstruction)
    path = tmp_path / "notch.gds"

    def deck():
        layout.write(str(path))
        return Counter(
            v["rule"]
            for v in run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]
        )

    before = deck()
    assert before["V1.M1.EN.1"] == before["M1.S.5"] == 1
    assert _repair(layout, top)[counter] == 1
    assert deck() == before - Counter(cleared)


@pytest.mark.parametrize("reverse", [False, True])
def test_interacting_side_and_notch_reach_the_final_geometry_in_one_trim(reverse):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1 = layout.layer(19, 0), layout.layer(21, 0)
    via.shapes(m1).insert(kdb.Box(0, 0, 18, 22))
    via.shapes(v1).insert(kdb.Box(0, 2, 18, 20))
    # The S.2 neighbour initially blocks the S.5 notch. Once the landing
    # grows, the changed facing edges permit the notch and its enclosure.
    groups = [
        (kdb.Trans(), [(9, 81)], [(0, 36, 18, 166), (0, 36, 45, 54), (27, 0, 45, 54)]),
        (
            kdb.Trans(0, True, 100, -10),
            [(-9, -11), (27, -83)],
            [(-18, -135, 0, 45), (27, -135, 45, 81)],
        ),
    ]
    for turn, placements, wires in reversed(groups) if reverse else groups:
        for x, y in placements:
            top.insert(kdb.CellInstArray(via.cell_index(), turn * kdb.Trans(x, y)))
        for wire in wires:
            top.shapes(m1).insert(kdb.Box(*wire).transformed(turn))
    cuts = _region(layout, top, 21)
    first = _repair(layout, top)
    after = _region(layout, top, 19)
    second = _repair(layout, top)
    assert first["m1_landing_pad_wire_pairs_extended"] == 2
    assert first["m1_v1_enclosures_repaired"] == 1
    assert first["m1_v1_enclosures_remaining"] == 0
    assert first["tip_check"] == second["tip_check"]
    assert (
        second["m1_landing_pad_wire_pairs_extended"]
        == second["m1_v1_enclosures_repaired"]
        == 0
    )
    assert (_region(layout, top, 19) ^ after).is_empty()
    assert (_region(layout, top, 21) ^ cuts).is_empty()
