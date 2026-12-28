"""The per-fragment port lookups stop at the fragment's neighbourhood (#9372).

``_region_n_squares`` asks, for every connected fragment of a net's conductor,
where current can enter or leave it: the fragment's intersections with the
net's contact/via landing layers and the fragment edges lying strictly inside
the role's drawn layer. Issue #9372 found those two lookups sweeping the
net-wide and layout-wide regions once per fragment -- ``fragments x (ports +
drawn shapes)``, 84% of a ~30 min ``post_route_spef`` extraction.

The windowed lookups must change nothing about what is returned, so these
tests pin:

- golden values captured from the pre-windowing code
  (``fixtures/extract_fragment_window_golden.json``), in order -- the order
  feeds the farthest-pair tie-breaks and the >24-landing reduction;
- the same equality on seeded random nets, against the pre-windowing lookups
  kept verbatim below;
- the index's cache: shared while its region lives, rebuilt when the region
  is mutated in place, swept once the region is gone;
- that no per-fragment boolean scans more than the fragment's neighbourhood
  as the net grows -- a cost bound without a wall clock.
"""

from __future__ import annotations

import gc
import json
import random
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._touching_region_index import TouchingRegionIndex, index_for
from klayout_tools.extract_fragment_resistance import (
    _fragment_port_groups_um,
    _fragment_port_points_um,
    _region_n_squares,
)

DBU = 0.001

GOLDEN = json.loads(
    (
        Path(__file__).parent / "fixtures" / "extract_fragment_window_golden.json"
    ).read_text()
)


def _fixture() -> tuple[kdb.Region, list[kdb.Region], kdb.Region]:
    """``(conductor, [contacts, via_below, via_above], drawn)`` in dbu units.

    The conductor splits into four fragments: a 20 x 1 um wire with a square
    kissing its top-right corner (KLayout merges point-touching polygons), an
    L-shaped 10 x 10 um pad, an 8 x 8 um plate with a hole, and a 20 x 0.8 um
    bar joining a row of 20 contacts to a facing row of 20 vias (the issue
    #7028 shape: 0.04 squares while the two rows stay separate groups, 25
    once flattened). The landing and drawn geometry hits every case a window
    must not lose: 30 contacts along the wire (more than
    ``_MAX_PORT_SAMPLES``), an overlapping pair, a duplicate, one straddling
    the wire's edge, one abutting the wire's bbox exactly, a zero-height box,
    landings on every fragment, one inside the plate's hole and one off every
    fragment; a drawn layer covering the wire's right end, an abutting pair
    under the pad's arm, a ring around the plate's hole and a zero-height box
    on the wire's edge.
    """
    plate = kdb.Polygon(kdb.Box(0, 20000, 8000, 28000))
    plate.insert_hole(kdb.Box(2000, 22000, 6000, 26000))
    conductor = kdb.Region(
        [
            kdb.Box(0, 0, 20000, 1000),
            kdb.Box(20000, 1000, 20600, 1600),
            kdb.Polygon(
                [
                    kdb.Point(25000, 0),
                    kdb.Point(35000, 0),
                    kdb.Point(35000, 10000),
                    kdb.Point(30000, 10000),
                    kdb.Point(30000, 4000),
                    kdb.Point(25000, 4000),
                ]
            ),
            plate,
            kdb.Box(0, 40000, 20000, 40800),
        ]
    )
    contacts = kdb.Region()
    for i in range(30):
        contacts.insert(kdb.Box(300 + 650 * i, 600, 470 + 650 * i, 770))
    contacts.insert(kdb.Box(300, 600, 470, 770))  # duplicate of the first
    contacts.insert(kdb.Box(7000, 100, 7300, 400))  # overlapping pair
    contacts.insert(kdb.Box(7150, 250, 7450, 550))
    contacts.insert(kdb.Box(12000, 900, 12300, 1200))  # straddles the wire
    contacts.insert(kdb.Box(-170, 415, 0, 585))  # abuts the wire's bbox
    contacts.insert(kdb.Box(8000, 500, 8500, 500))  # zero height
    contacts.insert(kdb.Box(20150, 1100, 20320, 1270))  # on the kissing square
    contacts.insert(kdb.Box(26000, 500, 26170, 670))  # on the pad
    contacts.insert(kdb.Box(1000, 21000, 1170, 21170))  # on the plate
    contacts.insert(kdb.Box(6500, 26500, 6670, 26670))
    contacts.insert(kdb.Box(3000, 23000, 3170, 23170))  # inside the hole
    contacts.insert(kdb.Box(40000, 0, 40170, 170))  # off every fragment
    via_below = kdb.Region()
    for i in range(8):
        via_below.insert(kdb.Box(32500, 2000 + 1000 * i, 32680, 2180 + 1000 * i))
    via_below.insert(kdb.Box(19000, 100, 19180, 280))
    via_below.insert(kdb.Box(7500, 27000, 7680, 27180))
    via_above = kdb.Region(
        [
            kdb.Box(24000, -500, 26500, 1500),  # over the pad's corner
            kdb.Box(19900, 800, 20300, 1200),  # across the wire's corner
            kdb.Box(2000, 19900, 2200, 20200),  # over the plate's edge
        ]
    )
    for i in range(20):  # the bar's two facing rows of landings (issue #7028)
        x = 500 + 1000 * i
        contacts.insert(kdb.Box(x - 85, 40115, x + 85, 40285))
        via_above.insert(kdb.Box(x - 85, 40515, x + 85, 40685))
    drawn = kdb.Region(
        [
            kdb.Box(15000, -1000, 21000, 1500),
            kdb.Box(25000, 9000, 30000, 11000),
            kdb.Box(30000, 9000, 35000, 11000),
            kdb.Box(5000, 1000, 9000, 1000),  # zero height, on the wire's edge
            kdb.Box(40000, 40000, 41000, 41000),
        ]
    )
    drawn.insert(
        kdb.Region(kdb.Box(0, 21000, 8000, 27000))
        - kdb.Region(kdb.Box(1000, 22500, 7000, 25500))
    )
    return conductor, [contacts, via_below, via_above], drawn


def _fragments(conductor: kdb.Region) -> dict[tuple[int, int, int, int], kdb.Region]:
    """``conductor``'s connected fragments, keyed by their bbox corners."""
    fragments = {}
    for polygon in conductor.merged().each():
        box = polygon.bbox()
        fragments[(box.left, box.bottom, box.right, box.top)] = kdb.Region(polygon)
    return fragments


def _pre_change_points(
    fragment: kdb.Region,
    dbu: float,
    port_region: kdb.Region | None,
    drawn_region: kdb.Region | None,
) -> list[tuple[float, float]]:
    """The pre-#9372 point lookup, verbatim: one whole-region boolean and one
    whole-region ``inside_part`` per fragment."""
    points: list[tuple[float, float]] = []
    if port_region is not None and not port_region.is_empty():
        for polygon in (port_region & fragment).merged().each():
            centre = polygon.bbox().center()
            points.append((centre.x * dbu, centre.y * dbu))
    if drawn_region is not None and not drawn_region.is_empty():
        for edge in fragment.edges().inside_part(drawn_region).each():
            points.append(
                (
                    0.5 * (edge.p1.x + edge.p2.x) * dbu,
                    0.5 * (edge.p1.y + edge.p2.y) * dbu,
                )
            )
    return points


def _pre_change_groups(
    fragment: kdb.Region,
    dbu: float,
    port_regions: list[kdb.Region],
    drawn_region: kdb.Region | None,
) -> list[list[tuple[float, float]]]:
    """The pre-#9372 group lookup, verbatim: one whole-region boolean per
    landing layer and one whole-region ``inside_part`` per fragment."""
    groups: list[list[tuple[float, float]]] = []
    for port_region in port_regions:
        if port_region is None or port_region.is_empty():
            continue
        landings = [
            (polygon.bbox().center().x * dbu, polygon.bbox().center().y * dbu)
            for polygon in (port_region & fragment).merged().each()
        ]
        if landings:
            groups.append(landings)
    if drawn_region is not None and not drawn_region.is_empty():
        cut: list[tuple[float, float]] = []
        for edge in fragment.edges().inside_part(drawn_region).merged().each():
            cut.append((edge.p1.x * dbu, edge.p1.y * dbu))
            cut.append((edge.p2.x * dbu, edge.p2.y * dbu))
        if cut:
            groups.append(cut)
    return groups


def _flat(port_regions: list[kdb.Region]) -> kdb.Region:
    """``_region_n_squares``' flattened port cloud."""
    flat = kdb.Region()
    for layer_ports in port_regions:
        flat += layer_ports
    return flat


def _tuples(points: list[list[float]]) -> list[tuple[float, float]]:
    return [(x, y) for x, y in points]


def test_fragment_port_lookups_match_the_pre_windowing_golden_values():
    """Captured from the whole-region code before the window landed."""
    conductor, port_regions, drawn = _fixture()
    flat = _flat(port_regions)
    fragments = _fragments(conductor)
    assert sorted(fragments) == sorted(tuple(f["bbox"]) for f in GOLDEN["fragments"])
    for golden in GOLDEN["fragments"]:
        fragment = fragments[tuple(golden["bbox"])]
        assert _fragment_port_points_um(fragment, DBU, flat, drawn) == _tuples(
            golden["points"]
        )
        assert _fragment_port_groups_um(fragment, DBU, port_regions, drawn) == [
            _tuples(group) for group in golden["groups"]
        ]


def test_region_n_squares_is_unchanged_on_the_fixture():
    """The fixture's net-level square counts, from the pre-windowing code: the
    bar is measured across its 0.8 um normal only while its two landing rows
    stay separate groups, which is what the per-layer lookups preserve."""
    conductor, port_regions, drawn = _fixture()
    expected = GOLDEN["n_squares"]
    assert (
        _region_n_squares(conductor, DBU, port_regions[0]) == expected["contacts_only"]
    )
    assert (
        _region_n_squares(conductor, DBU, port_region=port_regions, drawn_region=drawn)
        == expected["layers_and_drawn"]
    )
    assert (
        _region_n_squares(
            conductor, DBU, port_region=_flat(port_regions), drawn_region=drawn
        )
        == expected["flat_and_drawn"]
    )
    assert expected["layers_and_drawn"] < expected["flat_and_drawn"]


@pytest.mark.parametrize("seed", range(24))
def test_windowed_lookups_equal_the_whole_region_ones_on_random_nets(seed):
    conductor, port_regions, drawn = _random_net(seed)
    flat = _flat(port_regions)
    for fragment in _fragments(conductor).values():
        assert _fragment_port_points_um(
            fragment, DBU, flat, drawn
        ) == _pre_change_points(fragment, DBU, flat, drawn)
        assert _fragment_port_groups_um(
            fragment, DBU, port_regions, drawn
        ) == _pre_change_groups(fragment, DBU, port_regions, drawn)


def _random_shape(rnd: random.Random, size: int) -> kdb.Polygon:
    """A box, an L, a T, a chamfered octagon or a box with a hole, at random."""
    x, y = rnd.randint(0, 6000), rnd.randint(0, 6000)
    w, h = rnd.randint(60, size), rnd.randint(60, size)
    kind = rnd.choice("BLTSH")
    if kind == "B":
        return kdb.Polygon(kdb.Box(x, y, x + w, y + h))
    if kind == "L":
        a = rnd.randint(20, w - 20) if w > 40 else w // 2
        b = rnd.randint(20, h - 20) if h > 40 else h // 2
        return kdb.Polygon(
            [
                kdb.Point(x, y),
                kdb.Point(x + a, y),
                kdb.Point(x + a, y + b),
                kdb.Point(x + w, y + b),
                kdb.Point(x + w, y + h),
                kdb.Point(x, y + h),
            ]
        )
    if kind == "T":
        a = rnd.randint(20, w - 20) if w > 40 else w // 2
        return kdb.Polygon(
            [
                kdb.Point(x, y),
                kdb.Point(x + w, y),
                kdb.Point(x + w, y + h),
                kdb.Point(x + w - a, y + h),
                kdb.Point(x + w - a, y + h // 2),
                kdb.Point(x + a, y + h // 2),
                kdb.Point(x + a, y + h),
                kdb.Point(x, y + h),
            ]
        )
    if kind == "S":
        c = min(w, h) // 4
        return kdb.Polygon(
            [
                kdb.Point(x + c, y),
                kdb.Point(x + w - c, y),
                kdb.Point(x + w, y + c),
                kdb.Point(x + w, y + h - c),
                kdb.Point(x + w - c, y + h),
                kdb.Point(x + c, y + h),
                kdb.Point(x, y + h - c),
                kdb.Point(x, y + c),
            ]
        )
    holed = kdb.Polygon(kdb.Box(x, y, x + w, y + h))
    if w > 60 and h > 60:
        holed.insert_hole(
            kdb.Box(x + w // 3, y + h // 3, x + 2 * w // 3, y + 2 * h // 3)
        )
    return holed


def _random_net(seed: int) -> tuple[kdb.Region, list[kdb.Region], kdb.Region]:
    """``(conductor, port layers, drawn)`` under ``seed``: up to a dozen
    conductor polygons, up to three landing layers of small squares -- mostly
    on the fragments, with overlapping pairs, duplicates and degenerate ones
    -- and a drawn layer of larger shapes with an abutting pair and a
    zero-width box, each region under a random merged semantics and the
    drawn layer merged half the time."""
    rnd = random.Random(seed)
    merged = kdb.Region([_random_shape(rnd, 400) for _ in range(rnd.randint(2, 12))])
    merged = merged.merged()
    port_regions = []
    for _ in range(rnd.randint(0, 3)):
        polys = []
        for polygon in merged.each():
            box = polygon.bbox()
            for _ in range(rnd.randint(0, 40)):
                x, y = (
                    rnd.randint(box.left, box.right),
                    rnd.randint(box.bottom, box.top),
                )
                s = rnd.choice([0, 1, 5, 17, 60, 200])
                polys.append(kdb.Box(x, y, x + s, y + s))
            if polys and rnd.random() < 0.7:
                first = polys[0]
                polys.append(
                    kdb.Box(
                        first.left + 3, first.bottom + 2, first.right + 3, first.top + 2
                    )
                )
                polys.append(kdb.Box(first.left, first.bottom, first.right, first.top))
        region = kdb.Region(polys)
        region.merged_semantics = rnd.random() < 0.7
        port_regions.append(region)
    polys = [_random_shape(rnd, 2500) for _ in range(rnd.randint(0, 8))]
    x0, y0 = rnd.randint(0, 6000), rnd.randint(0, 6000)
    polys += [
        kdb.Box(x0, y0, x0 + 300, y0 + 200),
        kdb.Box(x0 + 300, y0, x0 + 600, y0 + 200),  # abutting pair
        kdb.Box(x0 + 150, y0 + 150, x0 + 150, y0 + 400),  # zero width
    ]
    drawn = kdb.Region(polys)
    if rnd.random() < 0.5:
        drawn = drawn.merged()
    drawn.merged_semantics = rnd.random() < 0.7
    return merged, port_regions, drawn


def test_index_is_shared_while_its_region_lives_and_rebuilt_after_a_mutation():
    """One index per live ``Region`` object -- and none served to a region
    mutated in place: the count/bbox stamp changes, so the lookup is rebuilt
    and the windowed result still equals the whole-region one."""
    conductor, port_regions, drawn = _fixture()
    contacts = port_regions[0]
    fragment = next(iter(_fragments(conductor).values()))
    index_for(drawn)
    index = index_for(contacts)
    assert index_for(contacts) is index
    assert isinstance(index, TouchingRegionIndex)
    assert not index.is_empty()

    contacts.insert(kdb.Box(19500, 200, 19600, 300))  # the polygon count moves
    rebuilt = index_for(contacts)
    assert rebuilt is not index
    assert _fragment_port_points_um(
        fragment, DBU, contacts, drawn
    ) == _pre_change_points(fragment, DBU, contacts, drawn)

    contacts.merged_semantics = not contacts.merged_semantics
    assert index_for(contacts) is not rebuilt


def test_index_entries_are_dropped_once_their_region_is_gone():
    """The cache holds regions weakly and sweeps the collected ones before
    it evicts anything still alive: a region that outlives the sweep keeps
    its index, and the cache never grows past its cap."""
    import klayout_tools._touching_region_index as module

    module._indexed.clear()
    live = [kdb.Region(kdb.Box(i, 0, i + 1, 1)) for i in range(module._INDEXED_MAX)]
    indices = [index_for(region) for region in live]
    assert len(module._indexed) == module._INDEXED_MAX
    del live[::2]  # half the entries are dead from here on
    gc.collect()
    index_for(kdb.Region(kdb.Box(-1, -1, 0, 0)))
    assert all(
        index_for(region) is index
        for region, index in zip(live, indices[1::2], strict=True)
    )
    assert len(module._indexed) <= module._INDEXED_MAX

    module._indexed.clear()
    survivor = kdb.Region(kdb.Box(0, 0, 10, 10))
    kept = index_for(survivor)
    for i in range(3 * module._INDEXED_MAX):
        index_for(kdb.Region(kdb.Box(i, 0, i + 1, 1)))
    gc.collect()
    assert index_for(survivor) is kept
    assert len(module._indexed) <= module._INDEXED_MAX


def _grid_net(n: int) -> tuple[kdb.Region, kdb.Region, kdb.Region]:
    """``(conductor, contacts, drawn)`` for an ``n x n`` grid of 2 x 0.2 um
    wires 8 um apart, each carrying 5 contacts and lying inside a drawn
    square of its own: ``n^2`` fragments, ``5 n^2`` landings, ``n^2`` drawn
    shapes, every fragment's neighbourhood the same size whatever ``n``."""
    wires: list[kdb.Polygon] = []
    contacts = kdb.Region()
    drawn = kdb.Region()
    for i in range(n):
        for j in range(n):
            x0, y0 = 8000 * i, 8000 * j
            wires.append(kdb.Polygon(kdb.Box(x0, y0, x0 + 2000, y0 + 200)))
            for k in range(5):
                contacts.insert(
                    kdb.Box(x0 + 200 + 350 * k, y0 + 20, x0 + 370 + 350 * k, y0 + 180)
                )
            drawn.insert(kdb.Box(x0 - 100, y0 - 100, x0 + 2100, y0 + 300))
    return kdb.Region(wires), contacts, drawn


def test_per_fragment_booleans_scan_only_each_fragment_s_neighbourhood(monkeypatch):
    """The quadratic term was one whole-region boolean per fragment. The
    lookups still make one per fragment, but over the bbox-touching
    candidates only: every landing boolean scans the fragment's five
    contacts and every cut-face lookup its one drawn shape, at a 20 x 20
    grid exactly as at 2 x 2, where the whole-region reference scans
    regions that grow with the grid."""
    scans: list[int] = []
    bool_and, inside_part = kdb.Region.__and__, kdb.Edges.inside_part

    def recording(fn, size):
        def wrapper(obj, *args, **kwargs):
            scans.append(size(obj, *args))
            return fn(obj, *args, **kwargs)

        return wrapper

    monkeypatch.setattr(
        kdb.Region, "__and__", recording(bool_and, lambda a, b: a.count())
    )
    monkeypatch.setattr(
        kdb.Edges,
        "inside_part",
        recording(inside_part, lambda edges, region: region.count()),
    )
    whole_region_sizes = {}
    for n in (2, 20):
        conductor, contacts, drawn = _grid_net(n)
        fragments = _fragments(conductor)
        assert len(fragments) == n * n
        scans.clear()
        for fragment in fragments.values():
            _fragment_port_points_um(fragment, DBU, contacts, drawn)
            _fragment_port_groups_um(fragment, DBU, [contacts], drawn)
        assert len(scans) == 4 * n * n
        assert set(scans) == {5, 1}
        scans.clear()
        for fragment in fragments.values():
            _pre_change_points(fragment, DBU, contacts, drawn)
            _pre_change_groups(fragment, DBU, [contacts], drawn)
        assert len(scans) == 4 * n * n
        assert set(scans) == {5 * n * n, n * n}
        whole_region_sizes[n] = (contacts.count(), drawn.count())
    assert whole_region_sizes == {2: (20, 4), 20: (2000, 400)}
