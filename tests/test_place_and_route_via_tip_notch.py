"""A landing pad that re-enters its own pin's notch, ``M1.S.5`` (issue #12600).

On ``AO21x2`` the output pin's arm runs east of its foot, 31 nm above the
foot's lower end. A ``VIA_VIA12`` pad on the arm hangs 8 nm below it and leaves
an 8 nm edge facing the foot's 31 nm edge, which ``M1.S.5`` wants 31 nm away.
Both edges bound the one pin, so the merge fills the notch between them.

The fixture is the public library's own M1 outlines for the cell, the V0 under
the pin's foot and the pin's label, in nm (``asap7sc7p5t_28``, read from the
merged GDS under ``blocks/asap7-riscv-core``), and the tech LEF's ``VIA12`` at
the issue's landings.
"""

from __future__ import annotations

from collections import Counter

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_index import FixedContacts
from klayout_tools.place_and_route_via_pad import trim_via_pads
from klayout_tools.place_and_route_via_tip import check_via_pad_tips
from klayout_tools.place_and_route_via_tip_notch import _facing_gap, notch_fill
from test_place_and_route_via_tip import M1, M2, V1, _needs_klayout

#: The deck's own nominal dbu (``asap7.lyt``).
_DBU = 0.00025
_PER_NM = 4
_V0, _LABEL, _RES_MK, _CAP_MK = (18, 0), (19, 251), (112, 0), (113, 0)
_LEF_TO_GDS = {"M1": M1, "M2": M2, "V1": V1}
#: ``AO21x2``'s M1 as ``x,y`` points in nm: the output pin ``Y`` first, then the
#: input pins, the internal nets and the rails.
_Y_PIN = "276,38 276,87 315,87 315,225 230,225 230,243 333,243 333,69 294,69 294,38"
_CELL_M1 = (
    _Y_PIN,
    "126,70 126,164 144,164 144,70",
    "180,70 180,164 198,164 198,70",
    "18,34 18,207 55,207 55,189 36,189 36,144 95,144 95,126 36,126 36,34",
    "148,27 148,45 234,45 234,189 94,189 94,207 252,207 252,27",
    "40,225 40,243 176,243 176,225",
    "0,-9 0,9 378,9 378,-9",
    "0,261 0,279 378,279 378,261",
)
#: The V0 under the pin's foot, which the fill abuts, and the pin's label.
_FOOT_V0 = (276, 45, 294, 63)
_Y_LABEL = (323, 115)
#: The tech LEF's ``VIA12`` rectangles: M1 18 x 22, V1 18 x 18, M2 28 x 18 nm.
_VIA12 = {M1: (-9, -11, 9, 11), V1: (-9, -9, 9, 9), M2: (-14, -9, 14, 9)}
#: Landing centre -> the deck's ``M1.S.5`` marker, which is also the fill.
_NOTCHES = {
    (306, 72): (294, 61, 297, 69),
    (315, 72): (294, 61, 306, 69),
    (324, 72): (294, 61, 315, 69),
}
_LANDINGS = pytest.mark.parametrize("landing", _NOTCHES, ids=str)
_COUNTERS = (
    "m1_landing_pairs_extended",
    "m1_landing_pad_wire_pairs_extended",
    "m1_landing_cut_edges_extended",
    "m1_landing_wire_tips_retracted",
    "m1_v1_enclosures_repaired",
    "m1_v1_enclosures_remaining",
)


def _box(x1, y1, x2, y2):
    return kdb.Box(*(round(v * _PER_NM) for v in (x1, y1, x2, y2)))


def _polygon(outline):
    return kdb.Polygon(
        [
            kdb.Point(*(int(v) * _PER_NM for v in point.split(",")))
            for point in outline.split()
        ]
    )


def _cell(landing=None, turn=None, contacts=True):
    """The placed library cell, landed at ``landing``, the whole turned.

    ``contacts`` draws the foot's V0 and the pin label in the cell master; the
    packaged-deck runs leave them out, since a V0 with no LISD under it is a
    marker of its own.
    """
    turn = kdb.Trans() if turn is None else turn
    layout = kdb.Layout()
    layout.dbu = _DBU
    top, cell = layout.create_cell("top"), layout.create_cell("AO21x2_ASAP7_75t_R")
    for outline in _CELL_M1:
        cell.shapes(layout.layer(*M1)).insert(_polygon(outline))
    if contacts:
        cell.shapes(layout.layer(*_V0)).insert(_box(*_FOOT_V0))
        x, y = (v * _PER_NM for v in _Y_LABEL)
        cell.shapes(layout.layer(*_LABEL)).insert(kdb.Text("Y", x, y))
    top.insert(kdb.CellInstArray(cell.cell_index(), turn))
    if landing is not None:
        via = layout.create_cell("VIA_VIA12")
        for gds, box in _VIA12.items():
            via.shapes(layout.layer(*gds)).insert(_box(*box))
        offset = kdb.Trans(*(v * _PER_NM for v in landing))
        top.insert(kdb.CellInstArray(via.cell_index(), turn * offset))
    return layout, top


def _metal(layout, cell, gds=M1):
    return kdb.Region(cell.begin_shapes_rec(layout.layer(*gds))).merged()


def _holes(region):
    return sum(polygon.holes() for polygon in region.each())


def _repair(layout, top, variant="asap7"):
    return trim_via_pads(
        kdb, layout=layout, top_cell=top, variant=variant, lef_to_gds=_LEF_TO_GDS
    )


def _markers(report):
    """``(rule, marker box in nm, via_pad)`` for every marker, in report order."""
    return [
        (
            entry["rule"],
            tuple(round(um * 1000, 2) for um in marker["box_um"]),
            marker["via_pad"],
        )
        for entry in report["rules"]
        for marker in entry["markers"]
    ]


def _turned(box, turn):
    turned = _box(*box).transformed(turn)
    return tuple(
        v / _PER_NM for v in (turned.left, turned.bottom, turned.right, turned.top)
    )


def _deck(layout, path):
    """The packaged deck's markers, counted by rule."""
    layout.write(str(path))
    violations = run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]
    return Counter(violation["rule"] for violation in violations)


@_needs_klayout
@pytest.mark.parametrize("centre", [None, *_NOTCHES], ids=str)
def test_the_deck_flags_the_reported_pad_boxes(tmp_path, centre):
    """The issue's table: the library cell plus one bare 18 x 22 nm M1 box."""
    layout, top = _cell(contacts=False)
    if centre is not None:
        pad = _box(*_VIA12[M1]).moved(*(v * _PER_NM for v in centre))
        top.shapes(layout.layer(*M1)).insert(pad)
    expected = {} if centre is None else {"M1.S.5": 1}
    assert _deck(layout, tmp_path / "row.gds") == expected


@_LANDINGS
@pytest.mark.parametrize(
    "turn",
    [kdb.Trans(), kdb.Trans(kdb.Trans.M0), kdb.Trans(kdb.Trans.M90), kdb.Trans(2)],
    ids=["R0", "M0", "M90", "R180"],
)
def test_the_notch_is_filled_and_the_tip_pair_is_gone(landing, turn):
    notch = _NOTCHES[landing]
    layout, top = _cell(landing, turn)
    via = layout.cell("VIA_VIA12")
    before, cuts, master = (
        _metal(layout, top),
        _metal(layout, top, V1),
        _metal(layout, via),
    )
    check = check_via_pad_tips(
        kdb, layout=layout, top_cell=top, variant="asap7", lef_to_gds=_LEF_TO_GDS
    )
    assert _markers(check) == [("M1.S.5", _turned(notch, turn), True)]

    report = _repair(layout, top)

    assert report["m1_landing_notches_filled"] == 1
    assert {key: report[key] for key in _COUNTERS} == dict.fromkeys(_COUNTERS, 0)
    assert report["tip_check"]["violations"] == 0
    after = _metal(layout, top)
    # The fill abuts the foot's V0 and, at (324, 72), the landing's own V1.
    assert (after ^ (before + kdb.Region(_box(*notch).transformed(turn)))).is_empty()
    # Add-only and inside the one pin: nothing joined, split or enclosed.
    assert after.count() == before.count()
    assert _holes(after) == _holes(before) == 0
    assert (_metal(layout, top, V1) ^ cuts).is_empty()
    assert (_metal(layout, via) ^ master).is_empty()

    assert _repair(layout, top)["m1_landing_notches_filled"] == 0
    assert (_metal(layout, top) ^ after).is_empty()


@_needs_klayout
@_LANDINGS
@pytest.mark.parametrize(
    "turn", [kdb.Trans(), kdb.Trans(kdb.Trans.M0)], ids=["upright", "mirrored"]
)
def test_the_repaired_cell_is_deck_clean(tmp_path, landing, turn):
    layout, top = _cell(landing, turn, contacts=False)
    assert _deck(layout, tmp_path / "before.gds") == {"M1.S.5": 1}
    assert _repair(layout, top)["m1_landing_notches_filled"] == 1
    assert _deck(layout, tmp_path / "after.gds") == {}


def _insert_box(gds, box):
    return lambda layout, top: top.shapes(layout.layer(*gds)).insert(_box(*box))


def _insert_label(layout, top):
    top.shapes(layout.layer(*_LABEL)).insert(kdb.Text("B", 300 * _PER_NM, 65 * _PER_NM))


@pytest.mark.parametrize(
    "obstruct",
    [
        # Another net's cut reaching into the notch, and one only abutting it.
        pytest.param(_insert_box(V1, (296, 52, 314, 66)), id="v1-cut"),
        pytest.param(_insert_box(_V0, (296, 43, 314, 61)), id="v0-cut-abutting"),
        pytest.param(_insert_box(_RES_MK, (290, 55, 300, 65)), id="resistor-marker"),
        pytest.param(_insert_box(_CAP_MK, (310, 66, 320, 75)), id="capacitor-marker"),
        pytest.param(_insert_label, id="label"),
        # Another conductor under the notch: the fill would short it to the pin.
        pytest.param(_insert_box(M1, (297, 43, 312, 61)), id="conductor"),
    ],
)
def test_a_notch_the_fill_may_not_enter_stays_reported(obstruct):
    landing = (324, 72)
    layout, top = _cell(landing)
    obstruct(layout, top)
    before = _metal(layout, top)

    report = _repair(layout, top)

    assert report["m1_landing_notches_filled"] == 0
    assert ("M1.S.5", _NOTCHES[landing], True) in _markers(report["tip_check"])
    assert (_metal(layout, top) ^ before).is_empty()


@pytest.mark.parametrize("gap, filled", [(28, 0), (32, 1)])
def test_a_fill_that_brings_a_neighbour_too_close_is_refused(gap, filled):
    """Filling shortens the foot's 31 nm edge to 23 nm, a narrow tip, which
    must then be 31 nm from a neighbour's tip instead of 27 nm."""
    layout = kdb.Layout()
    layout.dbu = _DBU
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    for gds, box in _VIA12.items():
        via.shapes(layout.layer(*gds)).insert(_box(*box))
    wires = top.shapes(layout.layer(*M1))
    wires.insert(_polygon("0,0 0,49 80,49 80,31 18,31 18,0"))
    wires.insert(_box(18 + gap, -27, 36 + gap, 3))
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(33 * _PER_NM, 136)))
    before = _metal(layout, top)
    notch = (18, 23, 24, 31)

    report = _repair(layout, top)

    assert report["m1_landing_notches_filled"] == filled
    assert _markers(report["tip_check"]) == (
        [] if filled else [("M1.S.5", notch, True)]
    )
    added = kdb.Region(_box(*notch)) if filled else kdb.Region()
    assert (_metal(layout, top) ^ (before + added)).is_empty()


def _edge(region, x1, y1, x2, y2):
    """The boundary edge of ``region`` spanning the given box, in nm."""
    (edge,) = [e for e in region.edges().each() if e.bbox() == _box(x1, y1, x2, y2)]
    return edge


def _sides(*pads):
    sides = kdb.Shapes()
    for pad in pads:
        sides.insert(kdb.Region(_box(*pad)).edges())
    return sides


def _never(added, own=None):
    return False


def test_the_fill_is_the_gap_between_the_facing_edges():
    """An L whose arm carries a pad overhanging the corner: the pad's exposed
    edge and the foot's edge bound the one conductor."""
    metal = kdb.Region(_polygon("0,0 0,58 60,58 60,32 42,32 42,40 18,40 18,0"))
    pair = kdb.EdgePair(_edge(metal, 18, 0, 18, 40), _edge(metal, 42, 32, 42, 40))
    fill = notch_fill(kdb, pair, _sides((42, 32, 60, 54)), metal, _never)
    assert (fill ^ kdb.Region(_box(18, 32, 42, 40))).is_empty()
    # Either edge order, and the same notch on its side.
    swapped = kdb.EdgePair(pair.second, pair.first)
    assert (
        notch_fill(kdb, swapped, _sides((42, 32, 60, 54)), metal, _never) ^ fill
    ).is_empty()
    quarter = kdb.Trans(1, False, 0, 0)
    turned = kdb.EdgePair(
        pair.first.transformed(quarter), pair.second.transformed(quarter)
    )
    sides = kdb.Shapes()
    sides.insert(kdb.Region(_box(42, 32, 60, 54)).transformed(quarter).edges())
    assert (
        notch_fill(kdb, turned, sides, metal.transformed(quarter), _never)
        ^ fill.transformed(quarter)
    ).is_empty()


def test_a_notch_no_pad_bounds_is_left_alone():
    metal = kdb.Region(_polygon("0,0 0,58 60,58 60,32 42,32 42,40 18,40 18,0"))
    pair = kdb.EdgePair(_edge(metal, 18, 0, 18, 40), _edge(metal, 42, 32, 42, 40))
    assert notch_fill(kdb, pair, _sides((100, 32, 118, 54)), metal, _never) is None


@pytest.mark.parametrize("end, filled", [(32, False), (33, True)])
def test_pad_side_must_overlap_the_facing_span_by_more_than_a_point(end, filled):
    metal = kdb.Region(_polygon("0,0 0,58 60,58 60,32 42,32 42,40 18,40 18,0"))
    pair = kdb.EdgePair(_edge(metal, 18, 0, 18, 40), _edge(metal, 42, 32, 42, 40))
    sides = _sides((0, end - 22, 18, end))
    assert (notch_fill(kdb, pair, sides, metal, _never) is not None) == filled


def test_a_gap_between_two_conductors_is_never_filled():
    """The same two edges, with the foot cut loose from the arm."""
    metal = kdb.Region(_polygon("0,62 0,80 60,80 60,32 42,32 42,62"))
    metal.insert(_box(0, 0, 18, 40))
    pair = kdb.EdgePair(_edge(metal, 18, 0, 18, 40), _edge(metal, 42, 32, 42, 62))
    assert notch_fill(kdb, pair, _sides((42, 32, 60, 54)), metal, _never) is None


def test_a_fill_that_would_enclose_a_hole_is_refused():
    """A pad overhanging the mouth of a slot: the fill would seal the slot
    into a ring."""
    metal = kdb.Region(
        _polygon("0,-18 0,58 18,58 18,0 50,0 50,36 42,36 42,58 68,58 68,-18")
    )
    pair = kdb.EdgePair(_edge(metal, 18, 0, 18, 58), _edge(metal, 42, 36, 42, 58))
    assert _holes(metal) == 0
    assert _holes((metal + kdb.Region(_box(18, 36, 42, 58))).merged()) == 1
    assert notch_fill(kdb, pair, _sides((42, 36, 60, 58)), metal, _never) is None


def test_a_pair_the_conductor_no_longer_holds_is_skipped():
    """An earlier repair in the same pass can change an edge of a later pair."""
    metal = kdb.Region(_polygon("0,0 0,58 60,58 60,32 42,32 42,40 18,40 18,0"))
    pair = kdb.EdgePair(_edge(metal, 18, 0, 18, 40), _edge(metal, 42, 32, 42, 40))
    grown = (metal + kdb.Region(_box(18, 0, 24, 10))).merged()
    assert notch_fill(kdb, pair, _sides((42, 32, 60, 54)), grown, _never) is None


@pytest.mark.parametrize(
    "first, second",
    [
        # No common span.
        ((0, 0, 0, 10), (20, 10, 20, 30)),
        ((0, 0, 10, 0), (10, 20, 30, 20)),
        # Collinear: no gap to fill.
        ((0, 0, 0, 10), (0, 5, 0, 30)),
    ],
)
def test_edges_that_do_not_face_each_other_leave_no_gap(first, second):
    pair = kdb.EdgePair(kdb.Edge(*first), kdb.Edge(*second))
    assert _facing_gap(kdb, pair) is None


def test_added_metal_may_abut_only_its_own_conductors_cuts():
    """The guard every M1 repair shares: a cut inside the conductor being
    added to is that conductor's, any other cut is not."""
    layout, top = _cell((324, 72))
    contacts = FixedContacts(kdb, layout, top, layout.layer(*V1))
    pin = _metal(layout, top).interacting(kdb.Region(_box(*_FOOT_V0)))
    fill = kdb.Region(_box(*_NOTCHES[324, 72]))
    assert pin.count() == 1
    # Without a conductor to belong to, an abutting cut still refuses.
    assert contacts.blocks(fill)
    assert not contacts.blocks(fill, pin)
    # Nor does the pin own a cut that only part of it covers.
    top.shapes(layout.layer(*_V0)).insert(_box(290, 43, 308, 61))
    contacts = FixedContacts(kdb, layout, top, layout.layer(*V1))
    assert contacts.blocks(fill, pin)


def test_the_counter_is_present_on_asap7_alone():
    layout, top = _cell()
    assert _repair(layout, top)["m1_landing_notches_filled"] == 0
    layout, top = _cell((324, 72))
    assert "m1_landing_notches_filled" not in _repair(layout, top, variant="sky130A")
