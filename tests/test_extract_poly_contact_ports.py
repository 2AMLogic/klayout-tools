"""Which poly contacts connect to a non-gate endpoint (issue #9918)."""

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools._unionfind import UnionFind
from klayout_tools.extract_graph_ports import PinSite
from klayout_tools.extract_poly_dead_end import _contact_paths
from klayout_tools.extract_poly_endpoint_geometry import metal_components

CUT_A, CUT_B = kdb.Box(0, 0, 200, 200), kdb.Box(500, 0, 700, 200)
PAD_A, PAD_B = kdb.Box(-100, -100, 300, 300), kdb.Box(400, -100, 800, 300)
WIDE_PAD = kdb.Box(-100, -100, 800, 300)
VIA_ON_A = kdb.Box(220, 20, 280, 80)
PIN_ON_A = PinSite("N", "metal0", 100, 250)
UPPER_PIN_ON_A = PinSite("N", "metal1", 100, 250)


def _metal_l2n(metal, via=None):
    layers = {"metal0": kdb.Region(metal), "metal1": kdb.Region(PAD_A)}
    if via is not None:
        layers["via0"] = kdb.Region(via)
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
