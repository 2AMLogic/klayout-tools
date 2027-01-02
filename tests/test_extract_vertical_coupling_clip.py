"""The vertical-overlap pass cuts an operand far larger than its partner down
to the polygons near the partner's before each boolean (issue #12653), and
must give what booleaning the whole per-net regions gives.

The geometry a boolean walks is proxied by the polygon counts of the operands
that reach it: ``extract_parasitics_neighbours._boolean`` is wrapped to record
them, which does not depend on timing.
"""

from __future__ import annotations

from typing import NamedTuple

import klayout.db as kdb
import pytest

from klayout_tools import extract_parasitics_coupling as coupling
from klayout_tools import extract_parasitics_neighbours as neighbours
from klayout_tools.decks import sky130

_DBU = 0.001
_PITCH = 300
#: The large net's shapes: ``_CUT_ABOVE`` times the polygon count of the
#: largest partner below, with room to spare.
_RAILS = 1000
_PARTNERS = 40
_OVERLAP_DBU2 = 60 * 200
_COEF = sky130.PARASITICS.metal_overlaps[0]


def _rail(k: int) -> kdb.Box:
    """Shape ``k`` of a large net, apart from its neighbours."""
    return kdb.Box(k * _PITCH, 0, k * _PITCH + 200, 400)


def _over_rail(k: int) -> kdb.Box:
    """A shape inside rail ``k``, 60 by 200 database units."""
    return kdb.Box(k * _PITCH + 20, 100, k * _PITCH + 80, 300)


def _um2(dbu2: int) -> float:
    """An area in database units, as the pass converts it."""
    return dbu2 * _DBU * _DBU


class _Run(NamedTuple):
    """One pass over a synthetic level pair: its circuit, which owns the nets
    and so must outlive them; the level regions keyed by net; the pass's three
    results; and the ``(lower, upper)`` polygon counts of every operand pair
    that reached the boolean."""

    circuit: kdb.Circuit
    levels: list[dict]
    net_ids: dict
    deductions: dict
    coupling_ff: dict
    coupling_levels: dict
    handed: list[tuple[int, int]]


def _run(
    lower: dict, upper: dict, monkeypatch, *, cut_above=neighbours._CUT_ABOVE
) -> _Run:
    """``compute_vertical_coupling`` on one synthetic level pair -- ``lower``
    and ``upper`` map a net's name to its boxes -- with ``cut_above`` for the
    pass's ratio."""
    circuit = kdb.Circuit()
    levels: list[dict[kdb.Net, kdb.Region]] = [{} for _ in sky130.PARASITICS.metals]
    for level, nets in enumerate((lower, upper)):
        for name, boxes in nets.items():
            levels[level][circuit.create_net(name)] = kdb.Region(boxes)
    all_nets = [net for regions in levels for net in regions]
    net_ids = {net: index for index, net in enumerate(all_nets)}
    handed: list[tuple[int, int]] = []
    boolean = neighbours._boolean

    def counting(region_a, region_b):
        handed.append((region_a.count(), region_b.count()))
        return boolean(region_a, region_b)

    with monkeypatch.context() as patch:
        patch.setattr(neighbours, "_boolean", counting)
        patch.setattr(neighbours, "_CUT_ABOVE", cut_above)
        results = coupling.compute_vertical_coupling(
            levels, net_ids, sky130.PARASITICS, _DBU, circuit
        )
    return _Run(circuit, levels, net_ids, *results, handed)


def _net(run: _Run, level: int, name: str) -> kdb.Net:
    (net,) = [net for net in run.levels[level] if net.name == name]
    return net


def _named(run: _Run) -> dict:
    """The deduction accumulators, keyed by ``(net name, level)`` so two runs'
    can be compared: a ``kdb.Net`` is only its own circuit's."""
    names = {net: net.name for regions in run.levels for net in regions}
    return {
        (names[net], level): region for (net, level), region in run.deductions.items()
    }


def _ff(run: _Run, lower_name: str, upper_name: str):
    """One pair's accumulated capacitance, ``None`` if it has none."""
    key = coupling._net_pair_key(
        run.net_ids[_net(run, 0, lower_name)], run.net_ids[_net(run, 1, upper_name)]
    )
    return run.coupling_ff.get(key)


@pytest.mark.parametrize("rails", [200, 2000])
def test_large_lower_net_is_cut_down_to_its_candidates(monkeypatch, rails):
    """One lower net of ``rails`` separate shapes under one-shape upper nets,
    each over one shape: every boolean sees the one shape under its upper
    net, never the whole lower net, however many shapes that net has."""
    step = rails // _PARTNERS
    run = _run(
        {"supply": [_rail(k) for k in range(rails)]},
        {f"u{j}": [_over_rail(j * step)] for j in range(_PARTNERS)},
        monkeypatch,
    )

    assert run.handed == [(1, 1)] * _PARTNERS
    assert len(run.coupling_ff) == _PARTNERS
    assert _ff(run, "supply", "u0") == _um2(_OVERLAP_DBU2) * _COEF
    areas = coupling.collapse_deductions_um2(run.deductions, _DBU)
    assert len(areas) == _PARTNERS + 1
    assert areas[(_net(run, 0, "supply"), 0)] == _um2(_PARTNERS * _OVERLAP_DBU2)


def test_large_upper_net_is_cut_down_to_its_candidates(monkeypatch):
    """The mirror: one upper net of ``_RAILS`` separate shapes over one-shape
    lower nets, each under one shape. Its index is built once for them all."""
    built: list[int] = []
    index = neighbours.PolygonIndex

    def counting(region):
        built.append(region.count())
        return index(region)

    with monkeypatch.context() as patch:
        patch.setattr(neighbours, "PolygonIndex", counting)
        run = _run(
            {f"l{j}": [_over_rail(j * _RAILS // _PARTNERS)] for j in range(_PARTNERS)},
            {"supply": [_rail(k) for k in range(_RAILS)]},
            monkeypatch,
        )

    assert run.handed == [(1, 1)] * _PARTNERS
    assert built == [_RAILS]
    assert _ff(run, "l0", "supply") == _um2(_OVERLAP_DBU2) * _COEF
    areas = coupling.collapse_deductions_um2(run.deductions, _DBU)
    assert areas[(_net(run, 1, "supply"), 1)] == _um2(_PARTNERS * _OVERLAP_DBU2)


def _overlapping_large_net() -> list[kdb.Box]:
    """Rails plus, over every other gap between two of them, a shape that
    overlaps both rails: the net's shapes overlap each other."""
    return [_rail(k) for k in range(_RAILS)] + [
        kdb.Box(m * _PITCH + 100, 100, m * _PITCH + 500, 300)
        for m in range(0, _RAILS - 1, 2)
    ]


#: Partners of the overlapping large net, each over rails far from the others'.
_PARTNERS_OVERLAPPING = {
    # Straddles three rails and two of the overlapping shapes, and sticks
    # out past theirs at every side but the rails', which cross its box.
    "wide": [kdb.Box(5 * _PITCH - 50, 50, 7 * _PITCH + 250, 350)],
    # Two shapes over one rail, which both of them reach.
    "two": [
        kdb.Box(10 * _PITCH + 10, 20, 10 * _PITCH + 100, 200),
        kdb.Box(10 * _PITCH + 120, 20, 10 * _PITCH + 190, 200),
    ],
    # A shape along a rail's edge that overlaps none of it, and the exact
    # left half of an overlapping shape, edges shared with a rail.
    "edge": [
        kdb.Box(20 * _PITCH + 200, 0, 20 * _PITCH + 260, 400),
        kdb.Box(30 * _PITCH + 100, 100, 30 * _PITCH + 300, 300),
    ],
    # From inside one rail to inside the next, across the gap between them.
    "gap": [kdb.Box(40 * _PITCH + 150, 120, 40 * _PITCH + 350, 280)],
}


@pytest.mark.parametrize("large_on", ["lower", "upper"])
def test_cut_operands_give_the_whole_regions_overlap(monkeypatch, large_on):
    """With the large net's shapes overlapping each other and sticking out of
    their partners' boxes, and partners reaching one shape twice or only an
    edge of one, the pass gives what booleaning the whole regions gives --
    every float, every level pair, and deduction geometry equal under XOR --
    whichever level the large net is on."""
    large = _overlapping_large_net()
    if large_on == "lower":
        lower, upper, side = {"large": large}, _PARTNERS_OVERLAPPING, 0
    else:
        lower, upper, side = _PARTNERS_OVERLAPPING, {"large": large}, 1
    cut = _run(lower, upper, monkeypatch)
    whole = _run(lower, upper, monkeypatch, cut_above=float("inf"))

    # The cut really happened, and the baseline is the whole regions.
    assert all(pair[side] < len(large) for pair in cut.handed)
    assert all(pair[side] == len(large) for pair in whole.handed)

    assert cut.coupling_ff == whole.coupling_ff
    assert cut.coupling_levels == whole.coupling_levels
    cut_named, whole_named = _named(cut), _named(whole)
    assert cut_named.keys() == whole_named.keys()
    for key in cut_named:
        assert (cut_named[key].merged() ^ whole_named[key].merged()).is_empty()

    # Against merged whole regions too, as an oracle independent of the pass.
    whole_large = kdb.Region(large).merged()
    assert len(cut.coupling_ff) == len(_PARTNERS_OVERLAPPING)
    for name, boxes in _PARTNERS_OVERLAPPING.items():
        names = ("large", name) if side == 0 else (name, "large")
        area = (whole_large & kdb.Region(boxes).merged()).area()
        assert area > 0
        assert _ff(cut, *names) == _um2(area) * _COEF
    partners = kdb.Region(
        [box for boxes in _PARTNERS_OVERLAPPING.values() for box in boxes]
    )
    large_deduction = cut.deductions[(_net(cut, side, "large"), side)]
    assert large_deduction.merged().area() == (whole_large & partners).merged().area()


@pytest.mark.parametrize("cut", [False, True])
def test_an_operand_is_cut_only_far_above_its_partner(monkeypatch, cut):
    """At ``_CUT_ABOVE`` times its partner's polygons an operand is cut down
    to the polygons near it; one shape fewer, it is booleaned whole."""
    shapes = neighbours._CUT_ABOVE - (0 if cut else 1)
    run = _run(
        {"a": [_rail(k) for k in range(shapes)]}, {"b": [_over_rail(0)]}, monkeypatch
    )

    assert run.handed == ([(1, 1)] if cut else [(shapes, 1)])


def test_index_gives_whole_shapes_once_however_many_boxes_reach_them():
    index = neighbours.PolygonIndex(kdb.Region([_rail(0), _rail(1), _rail(2)]))

    # Two boxes inside rail 0, one on rail 1's edge, one in the gap beyond.
    found = index.touching(
        [
            kdb.Box(-10, -10, 10, 10),
            kdb.Box(150, 0, 160, 400),
            kdb.Box(290, 0, 310, 10),
            kdb.Box(550, 0, 560, 10),
        ]
    )

    # Rail 1 comes back for the box on its edge, and whole: nothing is
    # clipped to a box.
    assert found.count() == 2
    assert (found ^ kdb.Region([_rail(0), _rail(1)])).is_empty()
    assert index.touching([]).is_empty()
