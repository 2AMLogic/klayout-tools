"""Placed ASAP7 V1s share a master, while each M1 repair belongs to one route."""

import shutil

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_enclosure import repair_m1_v1_enclosures
from klayout_tools.place_and_route_via_pad import trim_via_pads


def _region(cell, layer):
    return kdb.Region(cell.begin_shapes_rec(layer)).merged()


def _layout(rotation=0, mirror=False):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    metal, cut = layout.layer(19, 0), layout.layer(21, 0)
    box = kdb.Box(0, 0, 18, 18)
    via.shapes(metal).insert(box)
    via.shapes(cut).insert(box)
    trans = kdb.Trans(rotation, mirror, 100, 200)
    top.insert(kdb.CellInstArray(via.cell_index(), trans))
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(400, 0)))
    top.shapes(metal).insert(kdb.Box(-50, 0, 16, 18).transformed(trans))
    return layout, top, via, trans


def _repair(layout, top):
    report = trim_via_pads(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )
    return report["m1_v1_enclosures_repaired"], report["m1_v1_enclosures_remaining"]


@pytest.mark.parametrize(
    ("rotation", "mirror"), [(0, False), (1, False), (2, True), (3, True)]
)
def test_placed_enclosure_preserves_master_and_bare_instance(rotation, mirror):
    layout, top, master, trans = _layout(rotation, mirror)
    metal, cut = layout.layer(19, 0), layout.layer(21, 0)
    before, cuts = _region(top, metal), _region(top, cut)
    pad = _region(master, metal)
    # Only the missing 2 nm end has room. The passive strips protect both
    # alternative sides and the point beyond the 2 nm end of the landing.
    for blocker in [
        kdb.Box(-1, -3, 19, -1),
        kdb.Box(-1, 19, 19, 21),
        kdb.Box(21, 4, 23, 14),
    ]:
        top.shapes(layout.layer(112, 0)).insert(blocker.transformed(trans))
    assert _repair(layout, top) == (1, 1)
    expected = kdb.Region(kdb.Box(18, 0, 20, 18).transformed(trans))
    assert ((_region(top, metal) - before) ^ expected).is_empty()
    assert (before - _region(top, metal)).is_empty()
    assert (_region(top, cut) ^ cuts).is_empty()
    assert (_region(master, metal) ^ pad).is_empty()
    assert _repair(layout, top) == (0, 1)


@pytest.mark.parametrize(
    "mode", ["legal", "M1 neighbor", "V0", "V1", "resistor", "capacitor", "label"]
)
def test_legal_and_obstructed_placements_keep_their_geometry(mode):
    layout, top, _, trans = _layout()
    local = [kdb.Box(19, 7, 20, 11), kdb.Box(7, -2, 11, -1), kdb.Box(7, 19, 11, 20)]
    if mode == "legal":
        top.shapes(layout.layer(19, 0)).insert(kdb.Box(3, 0, 20, 18).transformed(trans))
    elif mode == "label":
        for box in local:
            anchor = trans * box.center()
            top.shapes(layout.layer(19, 251)).insert(
                kdb.Text("other", anchor.x, anchor.y)
            )
    else:
        layer = {
            "M1 neighbor": 19,
            "V0": 18,
            "V1": 21,
            "resistor": 112,
            "capacitor": 113,
        }[mode]
        for box in local:
            top.shapes(layout.layer(layer, 0)).insert(box.transformed(trans))
    metal = layout.layer(19, 0)
    before = _region(top, metal)
    assert _repair(layout, top) == (0, 1 if mode == "legal" else 2)
    assert (_region(top, metal) ^ before).is_empty()


def test_notch_needs_enclosure_along_the_entire_side():
    layout, top, _, trans = _layout()
    metal = layout.layer(19, 0)
    # The right side already clears 2 nm except for a 1 nm wide notch.
    for box in [kdb.Box(18, 0, 20, 8), kdb.Box(18, 9, 20, 18)]:
        top.shapes(metal).insert(box.transformed(trans))
    before = _region(top, metal)
    assert _repair(layout, top) == (1, 1)
    assert (
        (_region(top, metal) - before)
        ^ kdb.Region(kdb.Box(18, 8, 20, 9).transformed(trans))
    ).is_empty()


@pytest.mark.parametrize("lower_first", [True, False])
def test_repair_does_not_depend_on_placement_order(lower_first):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    metal, cut = layout.layer(19, 0), layout.layer(21, 0)
    via.shapes(metal).insert(kdb.Box(0, 0, 18, 18))
    via.shapes(cut).insert(kdb.Box(0, 0, 18, 18))
    for y in (0, 50) if lower_first else (50, 0):
        top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(0, y)))
        top.shapes(metal).insert(kdb.Box(-50, y, 16, y + 18))
    # The upper right side already clears 2 nm except for a 1 nm notch. While
    # the notch is open it blocks the lower landing's extension, so the lower
    # landing is only repairable once the upper one has been repaired.
    for box in [kdb.Box(18, 50, 20, 58), kdb.Box(18, 59, 20, 68)]:
        top.shapes(metal).insert(box)
    assert _repair(layout, top) == (2, 0)
    assert _repair(layout, top) == (0, 0)


@pytest.mark.parametrize(
    "mode",
    ["M1 neighbor", "V0", "V1", "resistor", "capacitor", "label"],
)
def test_only_a_spacing_refusal_blocks_a_landing(mode):
    """The third return value names the paired case of issue #9335: a landing
    an admissible addition was refused for by the local M1 spacing. A landing
    that is repaired, one refused by a protected site or a second conductor,
    and a bare pad are all left out, so no wire tip is ever retracted on
    their behalf."""
    layout, top, _, trans = _layout()
    local = [kdb.Box(19, 7, 20, 11), kdb.Box(7, -2, 11, -1), kdb.Box(7, 19, 11, 20)]
    if mode == "label":
        for box in local:
            anchor = trans * box.center()
            top.shapes(layout.layer(19, 251)).insert(
                kdb.Text("other", anchor.x, anchor.y)
            )
    else:
        layer = {
            "M1 neighbor": 19,
            "V0": 18,
            "V1": 21,
            "resistor": 112,
            "capacitor": 113,
        }[mode]
        for box in local:
            top.shapes(layout.layer(layer, 0)).insert(box.transformed(trans))
    assert repair_m1_v1_enclosures(kdb, layout, top, {"M1": (19, 0)}) == (0, 2, [])


def test_landing_refused_by_a_tip_marker_in_its_window_blocks():
    layout, top, _, _ = _layout()
    metal = layout.layer(19, 0)
    # An M1.S.2 pair of its own 20 nm from a 22 nm landing face: inside the
    # enclosure check's window, clear of every candidate box.
    top.shapes(metal).insert(kdb.Box(130, 240, 148, 258))
    top.shapes(metal).insert(kdb.Box(168, 230, 300, 290))
    repaired, remaining, blocked = repair_m1_v1_enclosures(
        kdb, layout, top, {"M1": (19, 0)}
    )
    assert (repaired, remaining) == (0, 2)
    # The routed landing only: its bare sibling is refused for carrying no route.
    assert blocked == [(kdb.Box(100, 200, 118, 218), kdb.Box(100, 200, 118, 218))]


@pytest.mark.skipif(
    shutil.which("klayout") is None, reason="requires the KLayout binary"
)
def test_packaged_deck_removes_only_the_routed_v1_marker(tmp_path):
    layout, top, _, _ = _layout()
    path = tmp_path / "placements.gds"

    def markers():
        layout.write(str(path))
        report = run_drc_klayout_engine(str(path), str(DECK_PATH))
        return {
            (
                v["cell"],
                v["bbox"]["left"],
                v["bbox"]["bottom"],
                v["bbox"]["right"],
                v["bbox"]["top"],
            )
            for v in report["violations"]
            if v["rule"] == "V1.M1.EN.1"
        }

    routed = ("top", 100, 200, 118, 218)
    bare = ("top", 400, 0, 418, 18)
    assert markers() == {routed, bare}
    assert _repair(layout, top) == (1, 1)
    assert markers() == {bare}
