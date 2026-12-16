"""Which poly contacts connect to a non-gate endpoint (issue #9918)."""

import gc
import random
import time
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools._unionfind import UnionFind
from klayout_tools.extract_graph_ports import PinSite
from klayout_tools.extract_poly_dead_end import _contact_paths
from klayout_tools.extract_poly_endpoint_geometry import (
    _TILE_ABOVE,
    MetalContacts,
    _cuts_by_pad,
    metal_components,
)

CUT_A, CUT_B = kdb.Box(0, 0, 200, 200), kdb.Box(500, 0, 700, 200)
PAD_A, PAD_B = kdb.Box(-100, -100, 300, 300), kdb.Box(400, -100, 800, 300)
WIDE_PAD = kdb.Box(-100, -100, 800, 300)
VIA_ON_A = kdb.Box(220, 20, 280, 80)
PIN_ON_A = PinSite("N", "metal0", 100, 250)
UPPER_PIN_ON_A = PinSite("N", "metal1", 100, 250)


def _region(shapes):
    return shapes if isinstance(shapes, kdb.Region) else kdb.Region(shapes)


def _metal_l2n(metal, via=None, upper=PAD_A):
    layers = {"metal0": _region(metal), "metal1": _region(upper)}
    if via is not None:
        layers["via0"] = _region(via)
    return SimpleNamespace(
        polygons_of_net=lambda net, layer: layers[layer],
        layer_names=lambda: layers,
        layer_index=lambda name: name,
    )


@pytest.mark.parametrize("via_count", [32, 64])
def test_parallel_vias_between_two_pads_are_batched(monkeypatch, via_count):
    vias = [kdb.Box(4 * i, 0, 4 * i + 2, 2) for i in range(via_count)]
    l2n = _metal_l2n(PAD_A, vias)
    interactions = unions = 0
    interacting = kdb.Region.interacting
    union = UnionFind.union

    def count_interactions(region, other):
        nonlocal interactions
        interactions += 1
        return interacting(region, other)

    def count_unions(groups, a, b):
        nonlocal unions
        unions += 1
        return union(groups, a, b)

    monkeypatch.setattr(kdb.Region, "interacting", count_interactions)
    monkeypatch.setattr(UnionFind, "union", count_unions)
    _, groups = metal_components(l2n, None, set(l2n.layer_names()))
    pad = kdb.Polygon(PAD_A)
    assert groups.find(("metal0", pad)) == groups.find(("metal1", pad))
    assert interactions <= 2
    assert unions <= 1


def test_via_joins_all_touching_islands_and_skips_a_pad_hole():
    # One via touches both lower pads and the upper pad. Another sits
    # inside a hole in the lower ring and touches only the upper pad.
    ring = kdb.Region(kdb.Box(25, 25, 125, 125)) - kdb.Region(kdb.Box(40, 40, 110, 110))
    (isolated_pad,) = ring.each()
    pads = [
        kdb.Polygon(box)
        for box in (kdb.Box(180, 0, 200, 100), kdb.Box(220, 0, 240, 100))
    ]
    vias = [kdb.Box(195, 30, 220, 60), kdb.Box(50, 50, 60, 60)]
    l2n = _metal_l2n([*pads, isolated_pad], vias)
    _, groups = metal_components(l2n, None, set(l2n.layer_names()))
    upper = groups.find(("metal1", kdb.Polygon(PAD_A)))
    for pad in pads:
        assert groups.find(("metal0", pad)) == upper
    assert groups.find(("metal0", isolated_pad)) != upper


@pytest.mark.parametrize("distant_cuts", [511, 512])
def test_distant_cuts_preserve_triangular_via_connectivity(distant_cuts):
    pad = kdb.Polygon(kdb.Box(0, 0, 1100, 30))
    pad.insert_hole(kdb.Box(9, 9, 15, 11))
    upper = kdb.Polygon(kdb.Box(-8, 5, -1, 12))
    via = kdb.Polygon([kdb.Point(-6, 7), kdb.Point(-1, 10), kdb.Point(1, 10)])
    cuts = kdb.Region(via)
    for i in range(distant_cuts):
        x = 20 + 2 * i
        cuts.insert(kdb.Box(x, 2, x + 1, 3))

    # Only the triangle can bridge the two pads. Use KLayout's whole-pad
    # result on each side of the threshold as the connectivity reference.
    assert kdb.Region(via).interacting(kdb.Region(upper)).count() == 1
    expected = set(cuts.interacting(kdb.Region(pad)).each())
    assert len(expected - {via}) == distant_cuts
    l2n = _metal_l2n(pad, cuts, upper=upper)
    metals, groups = metal_components(l2n, None, set(l2n.layer_names()))
    joined = groups.find(("metal0", pad)) == groups.find(("metal1", upper))
    assert joined == (via in expected)
    contacts = MetalContacts(metals["metal0"], cuts.merged(), groups)
    assert set(contacts.groups_by_cut) == expected


def _strap_with_vias(fingers):
    """One merged strap that picks up a stub per finger, a via under each:
    the li1 strap of the diode-connected array in issue #9943, whose vertex
    count grows with its via count."""
    strap = kdb.Region(kdb.Box(0, 1640, 1500 * fingers + 500, 1960))
    vias = []
    for i in range(fingers):
        x = 1500 * i
        strap += kdb.Region(kdb.Box(x + 650, 80, x + 940, 1850))
        vias.append(kdb.Box(x + 160, 1715, x + 330, 1885))
    return strap.merged(), kdb.Region(vias).merged()


def _grouping_seconds(fingers):
    """CPU seconds for the via-to-pad grouping over a ``fingers``-finger strap
    on both metal levels: the minimum of five runs, cyclic GC off across
    each, so a shared runner cannot inflate the ratio."""
    strap, vias = _strap_with_vias(fingers)
    l2n = _metal_l2n(strap, vias, upper=strap)
    best = None
    for _ in range(5):
        gc.disable()
        try:
            start = time.process_time()
            _, groups = metal_components(l2n, None, set(l2n.layer_names()))
            elapsed = time.process_time() - start
        finally:
            gc.enable()
        best = elapsed if best is None else min(best, elapsed)
    (pad,) = strap.each()
    assert pad.num_points() == 4 * fingers + 4
    assert groups.find(("metal0", pad)) == groups.find(("metal1", pad))
    return best


def test_vias_under_a_growing_strap_group_in_near_linear_time():
    quarter = _grouping_seconds(2048)
    full = _grouping_seconds(8192)
    # 4x the vias under a strap with 4x the vertices: ~4x when linear, ~16x
    # when every via is tested against the whole strap (issue #9943).
    assert full / quarter <= 9.0, (
        f"via-to-pad grouping grew {full / quarter:.2f}x for a 4x-larger "
        "strap (near-linear expected; one whole-pad test per via is quadratic)"
    )


def _random_strap(rng, angle, chamfer):
    """The 32-finger strap with 45-degree corners clipped off random stubs
    and an optional hole, turned by ``angle`` degrees."""
    strap, _ = _strap_with_vias(32)
    if chamfer:
        for i in range(32):
            if rng.random() < 0.5:
                x, d = 1500 * i + 650, rng.randint(50, 150)
                corner = kdb.Polygon(
                    [kdb.Point(x, 80), kdb.Point(x + d, 80), kdb.Point(x, 80 + d)]
                )
                strap -= kdb.Region(corner)
    if rng.random() < 0.5:
        strap -= kdb.Region(kdb.Box(10000, 1700, 11000, 1900))
    if angle:
        strap = strap.transformed(kdb.ICplxTrans(1.0, angle, False, 0.0, 0.0))
    return strap.merged()


def _cuts_near(rng, pad):
    """Cuts that overlap, abut, touch at a corner, miss by a hair or sit in
    a hole, on both sides of every contour of ``pad``."""
    (polygon,) = pad.each()
    contours = [list(polygon.each_point_hull())]
    contours += [list(polygon.each_point_hole(i)) for i in range(polygon.holes())]
    cuts = kdb.Region()
    bb = pad.bbox()
    for _ in range(16):
        x, y = rng.randint(bb.left, bb.right), rng.randint(bb.bottom, bb.top)
        cuts += kdb.Region(
            kdb.Box(x, y, x + rng.randint(1, 400), y + rng.randint(1, 400))
        )
    for contour in contours:
        for p, q in zip(contour, contour[1:] + contour[:1], strict=True):
            if rng.random() < 0.5:
                continue
            dx, dy = q.x - p.x, q.y - p.y
            span = abs(dx) + abs(dy)
            middle = kdb.Point((p.x + q.x) // 2, (p.y + q.y) // 2)
            for side in (1, -1):
                ox, oy = side * dy * 60 // span, -side * dx * 60 // span
                for step in (0, 1):
                    # a sliver whose tip is the edge's midpoint, or 1 dbu off it
                    tip = kdb.Point(
                        middle.x + step * ((ox > 0) - (ox < 0)),
                        middle.y + step * ((oy > 0) - (oy < 0)),
                    )
                    cuts += kdb.Region(
                        kdb.Polygon(
                            [
                                tip,
                                kdb.Point(
                                    middle.x + ox + dx // 3, middle.y + oy + dy // 3
                                ),
                                kdb.Point(
                                    middle.x + ox - dx // 5, middle.y + oy - dy // 5
                                ),
                            ]
                        )
                    )
    return cuts.merged()


@pytest.mark.parametrize(
    ("angle", "chamfer"), [(0, False), (0, True), (30, False), (30, True)]
)
@pytest.mark.parametrize("rectilinear_cuts", [False, True])
@pytest.mark.parametrize("seed", range(3))
def test_grouping_equals_a_whole_pad_query(seed, angle, chamfer, rectilinear_cuts):
    rng = random.Random(seed)
    pad = _random_strap(rng, angle, chamfer)
    cuts = _cuts_near(rng, pad)
    if rectilinear_cuts:
        cuts = cuts.extents().merged()
    (polygon,) = pad.each()
    assert polygon.is_rectilinear() == (angle == 0 and not chamfer)
    assert all(cut.is_rectilinear() for cut in cuts.each()) == rectilinear_cuts
    # Exercise the large-query path for both rectilinear and sloped inputs.
    assert polygon.num_points() * cuts.count() > _TILE_ABOVE
    whole = {}
    for pad_polygon in pad.each():
        touching = cuts.interacting(kdb.Region(pad_polygon))
        if not touching.is_empty():
            whole[pad_polygon] = touching
    assert whole  # the reference is not vacuous
    grouped = dict(_cuts_by_pad(pad, cuts))
    assert set(grouped) == set(whole)
    for pad_polygon, touching in whole.items():
        assert set(grouped[pad_polygon].each()) == set(touching.each())


@pytest.mark.parametrize(
    ("metal", "poly", "cuts", "via", "sites", "kept"),
    [
        ([PAD_A], [PAD_A], [CUT_A], [], (), []),
        ([], [PAD_A], [CUT_A], [], (), []),
        ([WIDE_PAD], [WIDE_PAD], [CUT_A, CUT_B], [], (), []),
        ([WIDE_PAD], [PAD_A, PAD_B], [CUT_A, CUT_B], [], (), []),
        (
            [WIDE_PAD],
            [PAD_A, PAD_B],
            [CUT_A, CUT_B],
            [],
            (PinSite("N", "poly", 100, 100), PinSite("P", "poly", 600, 100)),
            [CUT_A, CUT_B],
        ),
        ([PAD_A], [PAD_A], [CUT_A], [VIA_ON_A], (), []),
        ([PAD_A], [PAD_A], [CUT_A], [VIA_ON_A], (UPPER_PIN_ON_A,), [CUT_A]),
        ([PAD_A], [PAD_A], [CUT_A], [], (PIN_ON_A,), [CUT_A]),
        ([PAD_A], [PAD_A], [CUT_A], [], (PinSite("N", "metal0", 900, 900),), None),
        ([PAD_A], [PAD_A], [CUT_A], [], (UPPER_PIN_ON_A,), None),
        (
            [PAD_A, PAD_B],
            [WIDE_PAD],
            [CUT_A, CUT_B],
            [],
            (PinSite("N", "metal0", 600, 250),),
            [CUT_B],
        ),
    ],
    ids=[
        "pad that ends there",
        "cut with no metal",
        "two cuts between the same conductors",
        "floating bridge between two poly components",
        "metal bridge between two poly pins",
        "floating pad with upper metal",
        "via to a pin on upper metal",
        "pin label on the pad",
        "pin label off the pad",
        "pin on the level above, no via",
        "only the pinned pad of two",
    ],
)
def test_a_contact_is_a_port_only_if_its_metal_leads_on(
    metal, poly, cuts, via, sites, kept
):
    l2n = _metal_l2n(metal, via or None)
    continuous_poly = kdb.Region(poly)
    paths = _contact_paths(
        l2n, None, kdb.Region(cuts), continuous_poly, kdb.Region(), sites, ()
    )
    if kept is None:
        assert paths is None  # Known pin with no trace to poly.
    else:
        cuts = [
            cut
            for attachments in paths[0].values()
            for attachment in attachments
            for cut in attachment.each()
        ]
        assert sorted(cut.bbox().left for cut in cuts) == [b.left for b in kept]


def test_cuts_from_one_poly_island_to_one_pad_are_a_single_attachment():
    poly = kdb.Region(WIDE_PAD)
    paths = _contact_paths(
        _metal_l2n(WIDE_PAD),
        None,
        kdb.Region([CUT_A, CUT_B]),
        poly,
        kdb.Region(),
        (PIN_ON_A,),
        (),
    )
    assert set(paths[0]) == {kdb.Polygon(WIDE_PAD)}
    (attachment,) = paths[0][kdb.Polygon(WIDE_PAD)]
    assert sorted(cut.bbox().left for cut in attachment.each()) == [0, 500]


def test_every_contact_stays_a_port_when_the_metal_cannot_be_followed():
    contacts = kdb.Region([CUT_A, CUT_B])
    no_metal = SimpleNamespace(layer_names=lambda: ())
    poly = kdb.Region(WIDE_PAD)
    kept, connected, plates = _contact_paths(
        no_metal, None, contacts, poly, poly, (), ()
    )
    assert set(kept) == {kdb.Polygon(WIDE_PAD)}
    ports = kept[kdb.Polygon(WIDE_PAD)]
    assert len(ports) == 2
    assert {cut.bbox() for port in ports for cut in port.each()} == {CUT_A, CUT_B}
    assert connected is poly
    assert plates.is_empty()
    kept, connected, plates = _contact_paths(
        _metal_l2n(WIDE_PAD), None, None, poly, poly, (), ()
    )
    assert kept == {}
    assert (connected ^ poly).is_empty()
    assert plates.is_empty()


def test_well_label_without_a_traceable_tap_leaves_the_path_unresolved():
    poly = kdb.Region(PAD_A)
    well_pin = PinSite("N", "well", 100, 100)
    paths = _contact_paths(
        _metal_l2n(PAD_A), None, kdb.Region(CUT_A), poly, poly, (well_pin,), ()
    )
    assert paths is None
