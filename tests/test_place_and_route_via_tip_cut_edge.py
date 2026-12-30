"""A landing that cuts a library pin edge to a tip, ``M1.S.3`` (issue #12102).

On ``TIEHIx1`` the output pin's lower edge passes 1 nm over the end of the
cell's own obstruction arm, 25 nm above it: legal as tip-to-side. A
``VIA_VIA12`` pad on that pin sticks 9 nm past the edge and leaves 32 nm of
it, a tip facing a 32 nm tip, which needs 27 nm. ``TIELOx1`` mirrors it. The
merge lengthens the cut edge's free end past 36 nm.

The fixture is the public library's own M1 outlines for the two tie cells, in
nm (``asap7sc7p5t_28``, read from the merged GDS under
``blocks/asap7-riscv-core``), and the tech LEF's ``VIA12`` at the issue's
landings.
"""

from __future__ import annotations

from collections import Counter

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_pad import trim_via_pads
from klayout_tools.place_and_route_via_tip import check_via_pad_tips
from test_place_and_route_via_tip import M1, M2, V1, _needs_klayout

#: The deck's own nominal dbu (``asap7.lyt``).
_DBU = 0.00025
_PER_NM = 4
_V0 = (18, 0)
_LEF_TO_GDS = {"M1": M1, "M2": M2, "V1": V1}
_RAILS = ("0,-9 0,9 162,9 162,-9", "0,261 0,279 162,279 162,261")
#: Cell M1 as ``x,y`` points in nm: the output pin, the obstruction, the rails.
_MASTERS = {
    "TIEHIx1": (
        "67,70 67,88 126,88 126,225 94,225 94,243 144,243 144,70",
        "18,27 18,173 95,173 95,155 36,155 36,45 68,45 68,27",
        *_RAILS,
    ),
    "TIELOx1": (
        "94,27 94,45 126,45 126,182 67,182 67,200 144,200 144,27",
        "18,97 18,243 68,243 68,225 36,225 36,115 95,115 95,97",
        *_RAILS,
    ),
}
#: The tech LEF's ``VIA12`` rectangles: M1 18 x 22, V1 18 x 18, M2 28 x 18 nm.
_VIA12 = {M1: (-9, -11, 9, 11), V1: (-9, -9, 9, 9), M2: (-14, -9, 14, 9)}
#: ``(master, landing centre)`` -> the deck's markers on the unrepaired pad box.
_ROWS = {
    ("TIEHIx1", None): {},
    ("TIEHIx1", (108, 72)): {"M1.S.3": 1},
    ("TIEHIx1", (72, 72)): {"M1.S.5": 1},
    ("TIEHIx1", (81, 72)): {"M1.S.5": 1, "M1.S.6": 2},
    ("TIEHIx1", (126, 72)): {},
    ("TIELOx1", None): {},
    ("TIELOx1", (108, 198)): {"M1.S.3": 1},
}
#: The two cut-edge rows: the pair's marker and the stub the merge adds, in
#: upright cell coordinates (nm).
_CUT = {
    "TIEHIx1": ((108, 72), (67, 45, 68, 70), (62.75, 70, 67, 88)),
    "TIELOx1": ((108, 198), (67, 200, 68, 225), (62.75, 182, 67, 200)),
}
_ORIENTATIONS = pytest.mark.parametrize(
    "turn",
    [kdb.Trans(), kdb.Trans(kdb.Trans.M0), kdb.Trans(kdb.Trans.M90), kdb.Trans(2)],
    ids=["R0", "M0", "M90", "R180"],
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


def _layout():
    layout = kdb.Layout()
    layout.dbu = _DBU
    return layout, layout.create_cell("top")


def _land(layout, top, origin, turn=None, pad=_VIA12[M1]):
    """A top-level ``VIA_*`` placement at ``origin`` (nm, cell coordinates)."""
    via = layout.create_cell("VIA_VIA12")
    for gds, box in {**_VIA12, M1: pad}.items():
        via.shapes(layout.layer(*gds)).insert(_box(*box))
    offset = kdb.Trans(*(v * _PER_NM for v in origin))
    turn = kdb.Trans() if turn is None else turn
    top.insert(kdb.CellInstArray(via.cell_index(), turn * offset))


def _cell(master, landing=None, turn=None):
    """One placed library cell, landed at ``landing``, the whole turned."""
    turn = kdb.Trans() if turn is None else turn
    layout, top = _layout()
    cell = layout.create_cell(master)
    for outline in _MASTERS[master]:
        cell.shapes(layout.layer(*M1)).insert(_polygon(outline))
    top.insert(kdb.CellInstArray(cell.cell_index(), turn))
    if landing is not None:
        _land(layout, top, landing, turn)
    return layout, top


def _metal(layout, top, gds=M1):
    return kdb.Region(top.begin_shapes_rec(layout.layer(*gds))).merged()


def _repair(layout, top):
    return trim_via_pads(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7",
        lef_to_gds=_LEF_TO_GDS,
    )


def _check(layout, top):
    return check_via_pad_tips(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7",
        lef_to_gds=_LEF_TO_GDS,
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
@pytest.mark.parametrize("master, centre", _ROWS, ids=str)
def test_the_deck_flags_the_reported_pad_boxes(tmp_path, master, centre):
    """The issue's table: the library cell plus one bare 18 x 22 nm M1 box."""
    layout, top = _cell(master)
    if centre is not None:
        pad = _box(*_VIA12[M1]).moved(*(v * _PER_NM for v in centre))
        top.shapes(layout.layer(*M1)).insert(pad)
    assert _deck(layout, tmp_path / "row.gds") == _ROWS[master, centre]


@pytest.mark.parametrize("master", _CUT)
@_ORIENTATIONS
def test_the_cut_edge_is_lengthened_and_the_tip_pair_is_gone(master, turn):
    landing, marker, stub = _CUT[master]
    layout, top = _cell(master, landing, turn)
    before, cuts = _metal(layout, top), _metal(layout, top, V1)
    # The marker does not touch the pad that causes it.
    assert _markers(_check(layout, top)) == [("M1.S.3", _turned(marker, turn), False)]

    report = _repair(layout, top)

    assert report["m1_landing_cut_edges_extended"] == 1
    assert report["m1_landing_pairs_extended"] == 0
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    assert report["tip_check"]["violations"] == 0
    after = _metal(layout, top)
    assert (after ^ (before + kdb.Region(_box(*stub).transformed(turn)))).is_empty()
    # Add-only and on the pin alone: nothing opened, nothing joined.
    assert after.count() == before.count()
    assert (_metal(layout, top, V1) ^ cuts).is_empty()

    assert _repair(layout, top)["m1_landing_cut_edges_extended"] == 0
    assert (_metal(layout, top) ^ after).is_empty()


@_needs_klayout
@pytest.mark.parametrize("master", _CUT)
def test_the_repaired_tie_cell_is_deck_clean(tmp_path, master):
    layout, top = _cell(master, _CUT[master][0])
    assert _deck(layout, tmp_path / "before.gds") == {"M1.S.3": 1}
    _repair(layout, top)
    assert _deck(layout, tmp_path / "after.gds") == {}


@pytest.mark.parametrize(
    "centre, rule", [((72, 72), "M1.S.5"), ((81, 72), "M1.S.5"), ((126, 72), None)]
)
def test_the_other_landings_are_not_edge_repairs(centre, rule):
    """A pad on the west end faces the obstruction itself and stays reported;
    the east-end pad was clean and stays clean."""
    layout, top = _cell("TIEHIx1", centre)
    report = _repair(layout, top)
    assert report["m1_landing_cut_edges_extended"] == 0
    assert [entry["rule"] for entry in report["tip_check"]["rules"]] == (
        [rule] if rule else []
    )


@pytest.mark.parametrize(
    "layer, box",
    [
        # A V0 where the stub would go.
        (_V0, (58, 70, 65, 88)),
        # Another conductor 7 nm past the free end.
        (M1, (20, 70, 60, 88)),
    ],
    ids=["cut", "conductor"],
)
def test_a_blocked_cut_edge_stays_reported(layer, box):
    layout, top = _cell("TIEHIx1", (108, 72))
    top.shapes(layout.layer(*layer)).insert(_box(*box))
    before = _metal(layout, top)
    report = _repair(layout, top)
    assert report["m1_landing_cut_edges_extended"] == 0
    assert "M1.S.3" in [entry["rule"] for entry in report["tip_check"]["rules"]]
    assert (_metal(layout, top) ^ before).is_empty()


@pytest.mark.parametrize(
    "origin, pad",
    [
        # Away from the pair altogether.
        ((300, 0), _VIA12[M1]),
        # Flush with the facing edge and sticking out of the far side only.
        ((9, 11), _VIA12[M1]),
    ],
    ids=["elsewhere", "flush"],
)
def test_a_tip_pair_no_pad_cut_is_left_alone(origin, pad):
    """Two 32 nm wire ends 25 nm apart: ``M1.S.3``, but not a landing's doing."""
    layout, top = _layout()
    wires = top.shapes(layout.layer(*M1))
    wires.insert(_box(0, 0, 32, 18))
    wires.insert(_box(0, -43, 32, -25))
    _land(layout, top, origin, pad=pad)
    wires.insert(_box(origin[0] - 40, origin[1] - 9, origin[0] - 9, origin[1] + 9))
    report = _repair(layout, top)
    assert report["m1_landing_cut_edges_extended"] == 0
    assert "M1.S.3" in [entry["rule"] for entry in report["tip_check"]["rules"]]
