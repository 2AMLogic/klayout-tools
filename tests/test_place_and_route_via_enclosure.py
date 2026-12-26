"""Placed ASAP7 V1s share a master, while each M1 repair belongs to one route."""

import shutil
from collections import Counter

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


def _overhang():
    """Issue #11085's reproduction at the deck's own dbu (coordinates in
    0.25 nm): a ``VIA_VIA12`` landing whose cut overhangs its pin's right
    edge by 5 nm, so that side is 2 nm short, above an ``M1.S.2`` pair between
    two pins of one master. Neither edge of that pair is a landing side or a
    wire end, so no merge-time pass can change it."""
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top, cell, via = (layout.create_cell(n) for n in ("top", "CELL", "VIA_VIA12"))
    metal, cut, upper = layout.layer(19, 0), layout.layer(21, 0), layout.layer(20, 0)
    for box in (kdb.Box(224, 240, 372, 756), kdb.Box(368, -160, 536, 168)):
        cell.shapes(metal).insert(box)
    top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans()))
    # Landing metal merged into the lower pin: its exposed top edge is 20 nm
    # long, facing the upper pin's long edge across 18 nm.
    top.shapes(metal).insert(kdb.Box(448, -80, 520, 200))
    via.shapes(metal).insert(kdb.Box(-36, -44, 36, 44))
    via.shapes(cut).insert(kdb.Box(-36, -36, 36, 36))
    via.shapes(upper).insert(kdb.Box(-56, -36, 56, 36))
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(356, 436)))
    return layout, top


_ADDED = kdb.Box(392, 400, 400, 472)


def test_a_tip_marker_no_pass_can_change_no_longer_blocks_the_enclosure():
    layout, top = _overhang()
    metal, cut = layout.layer(19, 0), layout.layer(21, 0)
    before, cuts = _region(top, metal), _region(top, cut)
    master = _region(layout.cell("CELL"), metal)
    # The strict pass still refuses the landing: that is the signal the wire
    # tip pass of issue #9335 relies on.
    assert repair_m1_v1_enclosures(kdb, layout, top, {"M1": (19, 0)})[:2] == (0, 1)
    report = trim_via_pads(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )
    assert (
        report["m1_v1_enclosures_repaired"],
        report["m1_v1_enclosures_remaining"],
    ) == (
        1,
        0,
    )
    assert report["m1_landing_wire_tips_retracted"] == 0
    after = _region(top, metal)
    assert ((after - before) ^ kdb.Region(_ADDED)).is_empty()
    assert (before - after).is_empty()
    assert (_region(top, cut) ^ cuts).is_empty()
    assert (_region(layout.cell("CELL"), metal) ^ master).is_empty()
    assert [
        (row["rule"], row["violations"]) for row in report["tip_check"]["rules"]
    ] == [("M1.S.2", 1)]
    assert _repair(layout, top) == (0, 0)
    assert (_region(top, metal) ^ after).is_empty()


@pytest.mark.skipif(
    shutil.which("klayout") is None, reason="requires the KLayout binary"
)
def test_packaged_deck_drops_only_the_enclosure_marker_above_a_tip_marker(
    tmp_path,
):
    layout, top = _overhang()
    path = tmp_path / "overhang.gds"

    def deck():
        layout.write(str(path))
        return Counter(
            v["rule"]
            for v in run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]
        )

    assert deck() == {"M1.S.2": 1, "V1.M1.EN.1": 1}
    assert _repair(layout, top) == (1, 0)
    assert deck() == {"M1.S.2": 1}


def _deck_layout():
    """An empty layout at the deck's own dbu with a ``VIA_VIA12`` master whose
    M1 pad is 22 nm tall around an 18 nm cut, flush on the left and right."""
    layout = kdb.Layout()
    layout.dbu = 0.00025
    layout.create_cell("top")
    via = layout.create_cell("VIA_VIA12")
    via.shapes(layout.layer(19, 0)).insert(kdb.Box(-36, -44, 36, 44))
    via.shapes(layout.layer(21, 0)).insert(kdb.Box(-36, -36, 36, 36))
    return layout


def _nm(layout, box, origin=(0, 0)):
    """``box`` and ``origin``, in nm, as one Box in the layout's dbu."""
    per_nm = round(1 / layout.dbu / 1000)
    x1, y1, x2, y2 = (round(value * per_nm) for value in box)
    x, y = (round(value * per_nm) for value in origin)
    return kdb.Box(x1 + x, y1 + y, x2 + x, y2 + y)


def _scene(top, origin, metal=(), conductors=(), markers=()):
    """Place the master at ``origin`` (nm) with a route leaving to the left
    and nothing else within reach. ``metal`` extends the landing's conductor,
    ``conductors`` are separate M1 and ``markers`` passive boxes, in nm."""
    layout = top.layout()
    at = _nm(layout, (0, 0, 0, 0), origin)
    top.insert(
        kdb.CellInstArray(
            layout.cell("VIA_VIA12").cell_index(), kdb.Trans(at.left, at.bottom)
        )
    )
    metal_index, passive = layout.layer(19, 0), layout.layer(112, 0)
    top.shapes(metal_index).insert(_nm(layout, (-200, -9, -9, 9), origin))
    for box in (*metal, *conductors):
        top.shapes(metal_index).insert(_nm(layout, box, origin))
    for box in markers:
        top.shapes(passive).insert(_nm(layout, box, origin))


#: Landings whose every admissible enclosure addition creates or changes the
#: named pair, as ``(conductor metal, other conductors, passive markers, the
#: addition the packaged deck flags)``, in nm around the cut.
_REFUSED = {
    # The 2 nm right end would face a long wire 13 nm away.
    "M1.S.2": ((), ((24, -100, 42, 100),), (), ((9, -9, 11, 9),)),
    # A 26 nm end (a tip) faces the landing's 22 nm right edge: M1.S.5. A 5 nm
    # top side makes that edge 25 nm, a tip too, and the pair becomes M1.S.3.
    "M1.S.3": ((), ((26, -13, 44, 13),), (), ((-9, 11, 9, 14),)),
    # Two L-shaped wires whose corners are 21 and 22 nm from the pad's own
    # corners: every candidate's new corner lands within 20 nm of one.
    "M1.S.6": (
        (),
        ((30, 13, 70, 60), (20, 30, 70, 60), (30, -60, 70, -13), (20, -60, 70, -30)),
        (),
        ((9, -9, 11, 9),),
    ),
    # An 8 nm arm on the top edge is an M1.W.1 arm. The markers leave only the
    # top side's candidates admissible, and each widens the arm's base.
    "M1.W.1": (
        ((-4, 11, 4, 23),),
        (),
        ((9, -8, 11, 8), (-8, -13, -1, -12)),
        ((-9, 11, -4, 14), (4, 11, 9, 14)),
    ),
}


@pytest.mark.parametrize("rule", sorted(_REFUSED))
def test_an_addition_that_creates_or_changes_a_pair_is_still_refused(rule):
    """The fallback guard drops only the pairs already in the window. What an
    addition creates or changes still refuses it, check by check: separation
    (``M1.S.2``), a changed edge class (``M1.S.3``), the corner check
    (``M1.S.6``) and width (``M1.W.1``)."""
    layout = _deck_layout()
    top, metal = layout.cell("top"), layout.layer(19, 0)
    _scene(top, (0, 0), *_REFUSED[rule][:3])
    before = _region(top, metal)
    assert _repair(layout, top) == (0, 1)
    relaxed = repair_m1_v1_enclosures(
        kdb, layout, top, {"M1": (19, 0)}, created_only=True
    )
    assert relaxed[:2] == (0, 1)
    assert (_region(top, metal) ^ before).is_empty()


@pytest.mark.skipif(
    shutil.which("klayout") is None, reason="requires the KLayout binary"
)
def test_the_refused_additions_are_deck_markers(tmp_path):
    """Drawn by hand, each fixture's addition changes what the packaged deck
    reports on M1 around its landing, so those refusals are not vacuous. The
    scenes sit 1 um apart, far outside every pass's window."""
    layout = _deck_layout()
    top, metal = layout.cell("top"), layout.layer(19, 0)
    rules = sorted(_REFUSED)
    for index, rule in enumerate(rules):
        _scene(top, (index * 1000, 0), *_REFUSED[rule][:3])
    path = tmp_path / "refused.gds"

    def deck():
        """The M1 markers around each scene, as ``(rule, left, bottom)``."""
        layout.write(str(path))
        violations = run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]
        return [
            {
                (v["rule"], v["bbox"]["left"], v["bbox"]["bottom"])
                for v in violations
                if v["rule"].startswith("M1.")
                and (index - 0.5) * 4000 < v["bbox"]["left"] < (index + 0.5) * 4000
            }
            for index in range(len(rules))
        ]

    before = deck()
    for index, rule in enumerate(rules):
        for box in _REFUSED[rule][3]:
            top.shapes(metal).insert(_nm(layout, box, (index * 1000, 0)))
    for rule, was, markers in zip(rules, before, deck(), strict=True):
        assert markers != was, rule
        assert rule in {marker[0] for marker in markers}
