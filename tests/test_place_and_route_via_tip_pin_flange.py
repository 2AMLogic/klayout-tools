"""A V1 landing pad's overhang on a library pin: the pin-flange tip class
(issue #11090).

Pin access centres a ``VIA_VIA12`` cut on the track at a cell pin bar's edge,
and the ``VIA12`` M1 pad (18 x 22 nm) then reaches 9 nm past the bar. On the
public ASAP7 cells that overhang either cuts one of the pin's own edges to a
tip edge that sits too close to a neighbouring pin, or faces another part of
the same cell. ``tip_check`` reports it. Where the overhang faces another pin
no merge-time repair reaches it: an accepted remainder of a routed stream,
decided in ``docs/cli/place-and-route.md``. Where it faces its own pin, as on
``AOI21xp33``, the merge fills the notch between the two (issue #12600).

The fixture is the issue's synthetic reproducer: the public library's own
M1 outlines for the four pins the markers sit on, in nm (traced from
``The-OpenROAD-Project/asap7sc7p5t_28`` at ``97f13d43``; the library itself
is not vendored), and the tech LEF's ``VIA12`` at the issue's landings, so
its three marker shapes match in cell-local coordinates. Split out of
``tests/test_place_and_route_via_tip.py`` to keep that module under the
per-file size ratchet.
"""

from __future__ import annotations

import re

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_pad import trim_via_pads
from klayout_tools.place_and_route_via_tip import check_via_pad_tips
from test_place_and_route_via_tip import M1, M2, V1, _needs_klayout

#: The deck's own nominal dbu (``asap7.lyt``), so every 1 nm edge is 4 dbu.
_DBU = 0.00025
_PER_NM = round(1 / _DBU / 1000)
_LEF_TO_GDS = {"M1": M1, "M2": M2, "V1": V1}
#: Slot spacing along x in nm, the reproducer's: a multiple of the 108 nm on
#: which the site grid (54) and the M1 track pitch (36) coincide.
_PITCH = 2160

# The M1 outlines of the public cells' pins, ``x,y`` points in nm in upright
# cell coordinates, as the library draws them: the pins the markers sit on.
# An 18 nm bar has an edge, not its centre, on an M1 track; M2 tracks are at
# 18 + 36k.
#: `NAND2xp33`'s output pin: its lower flange leaves a 37 nm top edge.
_NAND2_Y = "143,27 143,45 180,45 180,225 94,225 94,243 198,243 198,27"
#: `NOR2xp33`'s output pin: the long lower flange, 77 nm of top edge after
#: the overhang.
_NOR2_Y = "94,27 94,45 180,45 180,225 143,225 143,243 198,243 198,27"
#: The input pin: its 37 nm bottom edge is 18 nm above the output flange.
_B_PIN = "107,63 107,81 126,81 126,189 107,189 107,207 144,207 144,63"
#: `AOI21xp33`'s A2 pin: the arm off the bar, its underside at y = 125.
_A2_PIN = (
    "18,27 18,207 55,207 55,189 36,189 36,143 95,143 95,125 36,125 36,45 55,45 55,27"
)

_MASTERS = {
    "NAND2xp33": (_NAND2_Y, _B_PIN),
    "NOR2xp33": (_NOR2_Y, _B_PIN),
    "AOI21xp33": (_A2_PIN,),
}

#: A landing: the V1 origin (cut centre) and the M2 stub left on the pad.
#: The output landing sits on the first M2 track beside the flange edge; the
#: input landing, on the first M2 track inside its bar.
_Y_LANDING = ((180, 54), (171, 45, 261, 63))
_B_LANDING = ((144, 90), (135, 81, 189, 99))
_A2_LANDING = ((36, 90), (13, 81, 36, 99))
#: The gap between the A2 landing pad's overhang and the underside of the A2
#: pin's own arm: the ``M1.S.2`` marker, and the metal the merge fills it with.
_A2_NOTCH = (36, 101, 45, 125)
#: The output landing one M2 track further up its bar, off the flange edge:
#: the input landing's own track.
_Y_OFF_THE_FLANGE = ((180, 90), (171, 81, 261, 99))

#: The tech LEF's ``VIA12`` rectangles: M1 18 x 22, V1 18 x 18, M2 28 x 18 nm.
_VIA12 = {M1: (-9, -11, 9, 11), V1: (-9, -9, 9, 9), M2: (-14, -9, 14, 9)}

#: ``(master, landings)`` per slot: the pins alone, then one slot for each
#: row of the issue's marker table.
_LANDED = (
    ("NAND2xp33", ()),
    ("NAND2xp33", (_Y_LANDING,)),
    ("NAND2xp33", (_Y_LANDING, _B_LANDING)),
    ("AOI21xp33", (_A2_LANDING,)),
)
#: The upright row, and the row mirrored at the x axis as a flipped cell is.
_ORIENTATIONS = pytest.mark.parametrize(
    "turn", [kdb.Trans(), kdb.Trans(kdb.Trans.M0)], ids=["upright", "flipped"]
)


def _nm(value):
    return round(float(value) * _PER_NM)


def _pin(outline):
    """A pin outline, its ``x,y`` points in nm, as a polygon."""
    return kdb.Polygon(
        [
            kdb.Point(_nm(x), _nm(y))
            for x, y in (point.split(",") for point in outline.split())
        ]
    )


def _box(x1, y1, x2, y2):
    return kdb.Box(_nm(x1), _nm(y1), _nm(x2), _nm(y2))


def _slot(index, turn):
    """Where slot ``index``'s cell sits: ``turn`` about the cell origin, then
    ``_PITCH`` along x."""
    return kdb.Trans(_PITCH * index * _PER_NM, 0) * turn


def _block(slots, turn=None):
    """One top cell over placed library cells and, where a slot lands on a
    pin, top-level ``VIA_VIA12`` placements with their M2 stubs.

    The pins are library metal inside a cell master; the vias are top-level,
    where the merge's repairs look for them.
    """
    turn = kdb.Trans() if turn is None else turn
    layout = kdb.Layout()
    layout.dbu = _DBU
    top = layout.create_cell("top")
    layers = {gds: layout.layer(*gds) for gds in _VIA12}
    cells = {}
    for master, _ in slots:
        if master not in cells:
            cells[master] = layout.create_cell(master)
            for outline in _MASTERS[master]:
                cells[master].shapes(layers[M1]).insert(_pin(outline))
    via = None
    if any(landings for _, landings in slots):
        via = layout.create_cell("VIA_VIA12")
        for gds, (x1, y1, x2, y2) in _VIA12.items():
            via.shapes(layers[gds]).insert(_box(x1, y1, x2, y2))
    for index, (master, landings) in enumerate(slots):
        place = _slot(index, turn)
        top.insert(kdb.CellInstArray(cells[master].cell_index(), place))
        for (x, y), stub in landings:
            origin = place * kdb.Trans(_nm(x), _nm(y))
            top.insert(kdb.CellInstArray(via.cell_index(), origin))
            top.shapes(layers[M2]).insert(_box(*stub).transformed(place))
    return layout, top, via


def _check(layout, top):
    return check_via_pad_tips(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7",
        lef_to_gds=_LEF_TO_GDS,
    )


def _repair(layout, top):
    return trim_via_pads(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7",
        lef_to_gds=_LEF_TO_GDS,
    )


def _region(layout, cell, gds):
    return kdb.Region(cell.begin_shapes_rec(layout.layer(*gds))).merged()


def _nm_box(box):
    """A database-unit box as ``(left, bottom, right, top)`` in nm."""
    return tuple(round(v / _PER_NM) for v in (box.left, box.bottom, box.right, box.top))


def _markers(report):
    """``(rule, marker box in nm, via_pad)`` for every marker, in report order."""
    return [
        (
            entry["rule"],
            tuple(round(um / _DBU / _PER_NM) for um in marker["box_um"]),
            marker["via_pad"],
        )
        for entry in report["rules"]
        for marker in entry["markers"]
    ]


def _expected(turn, merged=False):
    """The issue's three marker shapes on ``_LANDED``, largest slot last;
    ``merged`` leaves out the one the merge repairs, the A2 pin's own notch.

    Cell coordinates, before the slot offset and ``turn``: the pad-free
    ``M1.S.2`` pair is 1 x 18 nm on the output pin's cut flange edge and the
    input pin's bottom edge, at x 143..144; the pad-touching ``M1.S.4`` pair
    is 27 x 2 nm on the output landing pad's overhang and the input pin's
    stub below its own pad; the pad-touching ``M1.S.2`` pair is 9 x 24 nm on
    the A2 landing pad's overhang and the underside of the A2 arm.
    """
    return [
        (rule, _nm_box(_box(*box).transformed(_slot(index, turn))), via_pad)
        for rule, index, box, via_pad in (
            ("M1.S.2", 1, (143, 45, 144, 63), False),
            ("M1.S.2", 2, (143, 45, 144, 63), False),
            ("M1.S.2", 3, _A2_NOTCH, True),
            ("M1.S.4", 2, (144, 63, 171, 65), True),
        )
        if not (merged and box == _A2_NOTCH)
    ]


def test_the_pins_alone_pass_every_tip_rule():
    """Without a landing the flange edge beside the input pin is 37 nm, a
    side edge: the 18 nm gap between the two library pins is ``M1.S.1``."""
    layout, top, _ = _block([(master, ()) for master, _ in _LANDED])
    report = _check(layout, top)
    assert report["status"] == "clean"
    assert report["rules"] == [] and report["violations"] == 0


@_ORIENTATIONS
def test_the_overhang_leaves_the_three_marker_shapes(turn):
    """Each landing turns a legal library gap into a tip pair: the output
    landing's overhang cuts its own pin's flange edge to 28 nm, which is then
    18 nm from the neighbouring pin (``M1.S.2``, no pad edge in the pair);
    with the input pin landed too, the output pad's overhang faces the 16 nm
    stub below the input pad (``M1.S.4``); and on the A2 pin the overhang
    comes 24 nm under the pin's own arm (``M1.S.2``)."""
    layout, top, _ = _block(_LANDED, turn=turn)
    report = _check(layout, top)
    assert report["status"] == "violations"
    assert [
        (entry["rule"], entry["violations"], entry["via_pads"])
        for entry in report["rules"]
    ] == [("M1.S.2", 3, 1), ("M1.S.4", 1, 1)]
    assert report["violations"] == 4
    assert report["via_pad_violations"] == 2
    assert report["router_fill_violations"] == 0
    assert all(entry["markers_truncated"] is False for entry in report["rules"])
    assert _markers(report) == _expected(turn)


@_ORIENTATIONS
def test_the_merge_repairs_keep_the_pin_flange_markers_and_fill_the_a2_notch(turn):
    """The #11085 fallback adds 2 nm of M1 at the short B landing. The A2
    landing's overhang faces its own pin, so that notch is filled (issue
    #12600), which is also the A2 cut's missing enclosure. The pairs that face
    another pin keep their boxes and pad flags."""
    layout, top, via = _block(_LANDED, turn=turn)
    expected_metal = {gds: _region(layout, top, gds) for gds in _VIA12}
    # The B cut's missing right enclosure and the A2 notch, in cell-local nm.
    expected_metal[M1].insert(_box(153, 81, 155, 99).transformed(_slot(2, turn)))
    expected_metal[M1].insert(_box(*_A2_NOTCH).transformed(_slot(3, turn)))
    master = {gds: _region(layout, via, gds) for gds in _VIA12}
    polygons = expected_metal[M1].merged().count()
    assert _markers(_check(layout, top)) == _expected(turn)

    report = _repair(layout, top)

    for key in (
        "pads_trimmed",
        "pads_shrunk",
        "m1_landing_pairs_extended",
        "m1_landing_pad_wire_pairs_extended",
        "m1_landing_wire_tips_retracted",
    ):
        assert report[key] == 0, key
    assert report["status"] == "clean"
    assert report["m1_landing_notches_filled"] == 1
    assert report["m1_v1_enclosures_repaired"] == 1
    assert report["m1_v1_enclosures_remaining"] == 0
    for gds in _VIA12:
        assert (_region(layout, top, gds) ^ expected_metal[gds]).is_empty()
        assert (_region(layout, via, gds) ^ master[gds]).is_empty()
    # Neither addition joins two pins.
    assert _region(layout, top, M1).count() == polygons == 7
    assert _markers(report["tip_check"]) == _expected(turn, merged=True)


def test_a_flange_that_stays_a_side_edge_leaves_no_pad_free_marker():
    """The cut is what makes the pad-free marker: NOR2xp33's flange keeps 77
    nm of its top edge under the same output landing, a side edge 18 nm from
    the input pin (``M1.S.1``), so only the pad-touching ``M1.S.4`` pair on
    the input landing remains."""
    layout, top, _ = _block([("NOR2xp33", (_Y_LANDING, _B_LANDING))])
    report = _check(layout, top)
    assert [
        (entry["rule"], entry["violations"], entry["via_pads"])
        for entry in report["rules"]
    ] == [("M1.S.4", 1, 1)]
    assert _markers(report) == [("M1.S.4", (144, 63, 171, 65), True)]


def test_moving_the_landing_is_a_placement_choice_not_a_local_fix():
    """Why the class is a pin-access question: one M2 track off the flange the
    output landing leaves the flange edge whole and reports nothing, but on
    the track where the input pin is landed the two overhangs face each other
    18 nm apart, a new pad-touching ``M1.S.4`` pair (18 x 22 nm)."""
    layout, top, _ = _block([("NAND2xp33", (_Y_OFF_THE_FLANGE,))])
    assert _check(layout, top)["rules"] == []
    layout, top, _ = _block([("NAND2xp33", (_Y_OFF_THE_FLANGE, _B_LANDING))])
    report = _check(layout, top)
    assert _markers(report) == [("M1.S.4", (153, 79, 171, 101), True)]


def _deck_markers(layout, path):
    """The packaged deck's tip-family markers as ``(rule, box in nm)`` and the
    rule of every other marker it reports, each sorted."""
    layout.write(str(path))
    violations = run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]
    tips, others = [], []
    for violation in violations:
        bbox = violation["bbox"]
        if re.fullmatch(r"M[123]\.S\.[2345]", violation["rule"]):
            box = _nm_box(
                kdb.Box(bbox["left"], bbox["bottom"], bbox["right"], bbox["top"])
            )
            tips.append((violation["rule"], box))
        else:
            others.append(violation["rule"])
    return sorted(tips), sorted(others)


@_needs_klayout
@_ORIENTATIONS
def test_the_deck_reports_the_markers_before_and_after_the_merge_repairs(
    tmp_path, turn
):
    """The deck drops both V1 enclosure markers and the A2 pin's own notch, and
    keeps the three tip boxes that face another pin."""
    path = tmp_path / "pin_flange.gds"
    layout, top, _ = _block([(master, ()) for master, _ in _LANDED], turn=turn)
    assert _deck_markers(layout, path) == ([], [])

    layout, top, _ = _block(_LANDED, turn=turn)
    before = _deck_markers(layout, path)
    assert before[0] == [(rule, box) for rule, box, _ in _expected(turn)]
    assert before[1] == ["V1.M1.EN.1"] * 2
    _repair(layout, top)
    remaining = [(rule, box) for rule, box, _ in _expected(turn, merged=True)]
    assert _deck_markers(layout, path) == (remaining, [])
