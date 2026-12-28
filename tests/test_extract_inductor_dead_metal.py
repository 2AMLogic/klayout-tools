"""Issue #10235: a recognised inductor's own winding vias are not dead metal.

The winding cut removes the recognised core from TopMetal1/TopMetal2, but the
TopVia2 vias joining that core at both levels stayed in the deck's generic
``vias`` -- landing on cut metal only, so on no net -- and ``dead_metal[]``
reported a device's own spiral-to-underpass array as "joins no extracted
net" (128 clusters per ``inductor2`` on the reporter's layout). The cut now
takes those vias too, and only those: a floating via anywhere, geometry that
merely shares the marker, a via that leaves the winding for other routing,
and everything under a marker no entry recognised stay eligible.

Both families' fixtures come from ``test_extract_sg13g2_inductor.py`` and
``test_extract_sg13g2_inductor3.py``; this file is separate because both sit
at their per-file line ratchet ceiling.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract
from klayout_tools.extract_inductors import cut_inductor_windings
from test_extract_sg13g2_inductor import (
    UM,
    _add_winding,
    _extract,
    _gds,
    _merged,
)
from test_extract_sg13g2_inductor3 import _tapped

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

TOPMETAL1, TOPMETAL2, TOPVIA2 = (126, 0), (134, 0), (133, 0)
VIA = {"role": "via5", "layer": 133, "datatype": 0}
ZERO_SUMMARY = {"clusters": 0, "shapes": 0, "area_um2": 0.0, "by_layer": []}


def _two_terminal(top: kdb.Cell, **kwargs) -> None:
    _add_winding(top, 0, ("a", "b"), **kwargs)


# Each family: its winding, the device class, the layer of the winding's top
# bar (26-30 um), the other top metal, and the device's signal terminals.
FAMILIES = [
    pytest.param(
        _two_terminal,
        "inductor",
        TOPMETAL2,
        TOPMETAL1,
        {"a": "a", "b": "b"},
        id="inductor",
    ),
    pytest.param(
        _tapped,
        "inductor3",
        TOPMETAL1,
        TOPMETAL2,
        {"a": "a", "b": "b", "c": "tap"},
        id="inductor3",
    ),
]


def _um_box(x1: float, y1: float, x2: float, y2: float) -> kdb.Box:
    return kdb.Box(round(x1 * UM), round(y1 * UM), round(x2 * UM), round(y2 * UM))


def _box(top: kdb.Cell, layer: tuple[int, int], x1, y1, x2, y2) -> kdb.Box:
    box = _um_box(x1, y1, x2, y2)
    top.shapes(top.layout().layer(*layer)).insert(box)
    return box


def _bbox(x1, y1, x2, y2) -> dict:
    return {
        "left": float(x1),
        "bottom": float(y1),
        "right": float(x2),
        "top": float(y2),
    }


def _row(x1, y1, x2, y2) -> dict:
    return {**VIA, "bbox_um": _bbox(x1, y1, x2, y2), "shapes": 1, "area_um2": 4.0}


def _stacked(top: kdb.Cell, draw, bar, other, **kwargs) -> None:
    """``draw`` the winding, then join a patch of ``other`` top metal onto its
    ``bar`` through two TopVia2 vias: the PCell's own spiral-to-underpass
    stack, as two clusters."""
    draw(top, **kwargs)
    _box(top, other, 10, 27, 20, 29)
    _box(top, TOPVIA2, 11, 27.5, 13, 28.5)
    _box(top, TOPVIA2, 15, 27.5, 17, 28.5)


def _floating(top: kdb.Cell) -> kdb.Box:
    """A TopVia2 via on nothing, beside the marker."""
    return _box(top, TOPVIA2, 60, 27, 62, 29)


def _same(left: kdb.Region, right: kdb.Region) -> bool:
    """Geometric equality: ``kdb.Region``'s ``==`` is not a set comparison."""
    return (left ^ right).is_empty()


def _dead_metal_warnings(report: dict) -> list[str]:
    return [w for w in report["warnings"] if "routing-stack cluster" in w]


@pytest.mark.parametrize(("draw", "family", "bar", "other", "nets"), FAMILIES)
@pytest.mark.parametrize("omit", [False, True], ids=["rows", "omit-dead-metal"])
def test_a_recognised_windings_own_vias_leave_no_dead_metal(
    tmp_path, draw, family, bar, other, nets, omit
):
    def build(top: kdb.Cell) -> None:
        _stacked(top, draw, bar, other)

    report = run_extract(
        _gds(tmp_path, build),
        "sg13g2",
        output=str(tmp_path / "layout.spice"),
        omit_dead_metal=omit,
    )

    assert report["device_counts"] == {family: 1}
    (device,) = report["devices"]
    assert device["nets"] == {**nets, "sub": "vsubs"}
    assert _merged(report) == ["c|d"]
    assert report["dead_metal"] == []
    assert report["dead_metal_summary"] == ZERO_SUMMARY
    assert report["dead_metal_omitted"] is omit
    assert _dead_metal_warnings(report) == []


@pytest.mark.parametrize(("draw", "family", "bar", "other", "nets"), FAMILIES)
@pytest.mark.parametrize("omit", [False, True], ids=["rows", "omit-dead-metal"])
def test_a_floating_via_beside_the_winding_is_still_dead_metal(
    tmp_path, draw, family, bar, other, nets, omit
):
    def build(top: kdb.Cell) -> None:
        _stacked(top, draw, bar, other)
        _floating(top)

    report = run_extract(
        _gds(tmp_path, build),
        "sg13g2",
        output=str(tmp_path / "layout.spice"),
        omit_dead_metal=omit,
    )

    assert report["device_counts"] == {family: 1}
    assert report["devices"][0]["nets"] == {**nets, "sub": "vsubs"}
    assert report["dead_metal"] == ([] if omit else [_row(60, 27, 62, 29)])
    assert report["dead_metal_summary"] == {
        "clusters": 1,
        "shapes": 1,
        "area_um2": 4.0,
        "by_layer": [{**VIA, "clusters": 1, "shapes": 1, "area_um2": 4.0}],
    }
    assert report["dead_metal_omitted"] is omit
    (warning,) = _dead_metal_warnings(report)
    assert warning.startswith("1 routing-stack cluster (1 shape on 133/0)")
    assert ("dead_metal_summary" in warning) is omit


@pytest.mark.parametrize(("draw", "family", "bar", "other", "nets"), FAMILIES)
def test_geometry_under_the_marker_that_is_not_the_winding_vias_is_still_dead(
    tmp_path, draw, family, bar, other, nets
):
    """Inside the marker, a via on nothing and one that lands on the winding
    from one side only are not the device's own connection: both stay
    eligible, with their role, layer, bbox, shape count and area."""

    def build(top: kdb.Cell) -> None:
        _stacked(top, draw, bar, other)
        _box(top, TOPVIA2, 10, 10, 12, 12)
        _box(top, TOPVIA2, 25, 27, 27, 29)

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {family: 1}
    assert report["devices"][0]["nets"] == {**nets, "sub": "vsubs"}
    assert report["dead_metal"] == [_row(10, 10, 12, 12), _row(25, 27, 27, 29)]
    assert report["dead_metal_summary"]["clusters"] == 2
    (warning,) = _dead_metal_warnings(report)
    assert warning.startswith("2 routing-stack clusters (2 shapes on 133/0)")


def _drawn(top: kdb.Cell, layers) -> list[kdb.Region]:
    layout = top.layout()
    return [kdb.Region(top.shapes(layout.layer(*layer))) for layer in layers]


def _cut(top: kdb.Cell):
    """``cut_inductor_windings`` over ``top``'s flat sg13g2 layers."""
    deck = get_extraction_deck("sg13g2")
    return deck, cut_inductor_windings(
        top.layout(),
        top,
        deck,
        _drawn(top, deck.metals),
        _drawn(top, deck.vias),
    )


@pytest.mark.parametrize(
    ("draw", "family", "bar", "other"),
    [pytest.param(*f.values[:4], id=f.id) for f in FAMILIES],
)
def test_only_the_footprint_on_recognised_metal_at_both_levels_is_cut(
    draw, family, bar, other
):
    """The cut is geometric and two-sided: a via that is the winding's own
    connection over part of its footprint keeps the rest, and a terminal via
    leaving the marker keeps all of itself."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    _stacked(top, draw, bar, other)
    _box(top, TOPVIA2, 9, 27, 11, 29)  # two-sided over x 10-11 only
    floating = _floating(top)
    deck, (_, cut_vias, recognitions) = _cut(top)

    assert [not r.markers.is_empty() for r in recognitions] == [
        family == "inductor",
        family == "inductor3",
    ]
    kept = [_um_box(9, 27, 10, 29), floating]
    if family == "inductor3":
        # The fixture's own tap lead reaches the strip through a via on the
        # marker edge; outside the marker it is on no recognised metal.
        kept.insert(0, kdb.Box(18500, -500, 19500, 500))
    assert _same(cut_vias[deck.vias.index(TOPVIA2)], kdb.Region(kept))


def test_vias_under_a_marker_no_entry_recognised_are_untouched(tmp_path):
    """A rejected marker keeps its winding as plain wire: nothing is cut, so
    the stack on the winding is live routing and only a floating via under
    the marker is reported."""

    def build(top: kdb.Cell) -> None:
        _stacked(top, _two_terminal, TOPMETAL2, TOPMETAL1, device_text="inductor4")
        _box(top, TOPVIA2, 10, 10, 12, 12)

    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    build(top)
    deck, (metals, vias, recognitions) = _cut(top)
    assert all(r.markers.is_empty() for r in recognitions)
    drawn = _drawn(top, (*deck.metals, *deck.vias))
    assert all(map(_same, metals + vias, drawn))

    report = _extract(tmp_path, build)

    assert report["device_counts"] == {}
    assert "a|b" in _merged(report)
    assert report["dead_metal"] == [_row(10, 10, 12, 12)]
