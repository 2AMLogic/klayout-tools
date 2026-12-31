"""The cross-layer lateral coupling pass of `klt extract --parasitics` on its
own inputs (issue #11237): the `CrossLayerRC` deck row, the pass over
hand-built regions, its fold into the coupled-pair list and the gap report.
The same pass through the real extractor is
`test_extract_cross_layer_coupling`, which also owns the shared constants."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.decks import (
    ParasiticsDeck,
    get_parasitics_deck,
    known_extraction_deck_names,
    sky130,
)
from klayout_tools.decks.parasitics import (
    POLY_ROLE,
    CrossLayerRC,
    cross_layer_role_order,
)
from klayout_tools.extract_parasitics_cross import (
    add_cross_layer_coupling,
    compute_cross_layer_coupling,
)
from klayout_tools.extract_report_checks import (
    _critical_net_coupling_fields,
    _describe_parasitics_cross_layer_gaps,
)
from test_extract_cross_layer_coupling import (
    CROSS_ONLY,
    POLY_LI1,
)

# ---------------------------------------------------------------------------
# The deck row
# ---------------------------------------------------------------------------


def test_cross_layer_row_roles_are_an_unordered_pair():
    """Roles are ``"poly"`` or a ``metals`` index, and a pair is the same
    pair whichever way round it was written: ``"poly"`` sorts first (it is
    the lowest conductor), then ascending metal indices."""
    assert CrossLayerRC("poly", 0, 1.0, 1.0).roles == ("poly", 0)
    assert CrossLayerRC(3, "poly", 1.0, 1.0).roles == ("poly", 3)
    assert CrossLayerRC(4, 1, 1.0, 1.0).roles == (1, 4)
    assert [cross_layer_role_order(r) for r in ("poly", 0, 3)] == [-1, 0, 3]
    assert POLY_ROLE == "poly"


def test_cross_layer_row_rejects_one_role_twice():
    """Coupling between two nets on one layer is what ``metal_sidewalls``
    curates; a cross-layer row must name two different roles."""
    with pytest.raises(ValueError, match="must differ"):
        CrossLayerRC(1, 1, 1.0, 1.0)


def test_cross_layer_sidewalls_is_empty_on_every_built_in_deck():
    """No built-in deck curates the side-by-side term: there is no verified
    public value to transcribe."""
    for name in known_extraction_deck_names():
        assert get_parasitics_deck(name).cross_layer_sidewalls == (), name


# ---------------------------------------------------------------------------
# The pass on hand-built regions
# ---------------------------------------------------------------------------


BAR = ((0, 0, 10000, 200),)
BAR_ABOVE = ((0, 400, 10000, 600),)


def _region(*boxes):
    region = kdb.Region()
    for box in boxes:
        region.insert(kdb.Box(*box))
    return region


def _named(name, cluster_id):
    net = kdb.Net()
    net.name = name
    return net, cluster_id


def _pass(poly_nets, metal_nets, rows, critical):
    """The pass over ``{name: Region}`` per role. Ids follow name order, so
    the first two names pair as ``(1, 2)``. The deck measures poly and one
    metal level."""
    nets: dict[str, tuple[kdb.Net, int]] = {}
    for name in (*poly_nets, *metal_nets):
        nets.setdefault(name, _named(name, len(nets) + 1))
    deck = ParasiticsDeck(
        poly=sky130.PARASITICS.poly,
        metals=(sky130.PARASITICS.metals[0],),
        cross_layer_sidewalls=rows,
    )
    return compute_cross_layer_coupling(
        [{nets[name][0]: region for name, region in metal_nets.items()}],
        {nets[name][0]: region for name, region in poly_nets.items()},
        {net: cid for net, cid in nets.values()},
        {net: net.name for net, _ in nets.values()},
        deck,
        0.001,
        frozenset(critical),
    )


def test_pass_charges_each_facing_pair_naming_a_critical_net():
    """`A`'s poly faces `B`'s and `C`'s li1 across 0.2 um; `D` lies beyond
    the lookback. Only pairs naming the critical net `A` are charged, each
    10 um x the row."""
    cross_ff, cross_pairs = _pass(
        {"A": _region(*BAR)},
        {
            "B": _region(*BAR_ABOVE),
            "C": _region(*BAR_ABOVE),
            "D": _region((0, 900, 10000, 1100)),
        },
        (POLY_LI1,),
        {"A"},
    )
    assert cross_ff == {(1, 2): 0.5, (1, 3): 0.5}
    assert cross_pairs == {(1, 2): [["poly", 0]], (1, 3): [["poly", 0]]}


def test_pass_measures_the_first_roles_side_of_unequal_facing_edges():
    """A poly/metal row's operand order is fixed by its roles (poly first),
    so it keeps measuring that side alone; only the same-layer pass, where
    extraction order picks the sides, averages the two (issue #12311)."""
    short = ((4000, 400, 5000, 600),)  # 1 um of BAR's 10 um, 0.2 um away
    long_poly = _pass({"A": _region(*BAR)}, {"B": _region(*short)}, (POLY_LI1,), {"A"})
    short_poly = _pass({"A": _region(*short)}, {"B": _region(*BAR)}, (POLY_LI1,), {"A"})
    # The long side also counts its Euclidean reach past each end of the
    # short one; the short side is exactly 1 um.
    assert short_poly[0][1, 2] == pytest.approx(0.05)
    assert long_poly[0][1, 2] > short_poly[0][1, 2]


def test_pass_without_critical_nets_or_rows_is_empty():
    poly, metal = {"A": _region(*BAR)}, {"B": _region(*BAR_ABOVE)}
    assert _pass(poly, metal, (POLY_LI1,), set()) == ({}, {})
    assert _pass(poly, metal, (), {"A"}) == ({}, {})
    assert compute_cross_layer_coupling(
        [metal], poly, {}, {}, sky130.PARASITICS, 0.001, None
    ) == ({}, {})


def test_pass_skips_same_net_neither_critical_far_and_overlapping():
    """The four zero cases, straight on the pass's own inputs."""
    same = _region(*BAR)
    assert _pass({"A": same}, {"A": _region(*BAR_ABOVE)}, (POLY_LI1,), {"A"})[0] == {}
    uncritical = _pass(
        {"A": _region(*BAR)}, {"B": _region(*BAR_ABOVE)}, (POLY_LI1,), {"C"}
    )
    assert uncritical[0] == {}
    far = _pass(
        {"A": _region(*BAR)}, {"B": _region((0, 500, 10000, 700))}, (POLY_LI1,), {"A"}
    )
    assert far[0] == {}
    overlap = _pass({"A": _region(*BAR)}, {"B": _region(*BAR)}, (POLY_LI1,), {"A"})
    assert overlap[0] == {}


def test_row_naming_a_role_with_no_measured_geometry_is_inert():
    """A deck row for a role the ground pass did not measure -- poly with
    no coefficient, or a metal level with none -- has nothing to couple."""
    metal = {"B": _region(*BAR_ABOVE)}
    assert _pass({}, metal, (POLY_LI1,), {"A"})[0] == {}
    assert _pass(
        {"A": _region(*BAR)}, metal, (CrossLayerRC("poly", 1, 1.0, 1.0),), {"A"}
    ) == (
        {},
        {},
    )
    uncurated = ParasiticsDeck(
        metals=(None,), cross_layer_sidewalls=(CrossLayerRC(0, 1, 1.0, 1.0),)
    )
    net_b, id_b = _named("B", 2)
    assert compute_cross_layer_coupling(
        [{net_b: _region(*BAR_ABOVE)}],
        {},
        {net_b: id_b},
        {net_b: "B"},
        uncurated,
        0.001,
        frozenset({"B"}),
    ) == ({}, {})


def test_add_cross_layer_coupling_folds_into_the_merged_pairs():
    """A pair the other passes already merged keeps one entry and gains the
    cross-layer charge; a new pair is appended in the list's sort order; an
    empty pass hands the list back untouched."""
    net_a, net_b = _named("A", 1), _named("B", 2)
    net_ids = {net_a[0]: 1, net_b[0]: 2}
    net_names = {net_a[0]: "A", net_b[0]: "B"}
    regions = [{net_b[0]: _region(*BAR_ABOVE)}], {net_a[0]: _region(*BAR)}
    deck = ParasiticsDeck(cross_layer_sidewalls=(POLY_LI1,))
    merged = [
        {
            "net_a": "A",
            "net_b": "B",
            "net_a_id": 1,
            "net_b_id": 2,
            "capacitance_ff": 0.1,
            "levels": [[0, 1]],
            "lateral_levels": [],
        }
    ]
    untouched = add_cross_layer_coupling(
        merged, *regions, net_ids, net_names, deck, 0.001, None
    )
    assert untouched == merged and untouched is merged

    folded = add_cross_layer_coupling(
        merged, *regions, net_ids, net_names, deck, 0.001, frozenset({"A"})
    )
    assert folded == [
        {
            "net_a": "A",
            "net_b": "B",
            "net_a_id": 1,
            "net_b_id": 2,
            "capacitance_ff": 0.6,
            "levels": [[0, 1]],
            "lateral_levels": [],
            "cross_layer_pairs": [["poly", 0]],
        }
    ]
    assert merged[0]["capacitance_ff"] == 0.1
    assert "cross_layer_pairs" not in merged[0]

    fresh = add_cross_layer_coupling(
        [], *regions, net_ids, net_names, deck, 0.001, frozenset({"A"})
    )
    assert fresh == [
        {
            "net_a": "A",
            "net_b": "B",
            "net_a_id": 1,
            "net_b_id": 2,
            "capacitance_ff": 0.5,
            "levels": [],
            "lateral_levels": [],
            "cross_layer_pairs": [["poly", 0]],
        }
    ]


def _gaps(deck):
    return _describe_parasitics_cross_layer_gaps(sky130.EXTRACTION_DECK, deck)


def test_gap_report_lists_every_uncurated_role_pair():
    """Deck-level, like `overlap_pairs_without_coefficient`: one entry per
    pair among poly and the metal levels with a coefficient, `"poly"` first
    and then ascending indices; a curated pair is left out; a level with no
    coefficient is no role at all."""
    gaps = _gaps(sky130.PARASITICS)
    n_metals = len(sky130.PARASITICS.metals)
    assert len(gaps) == (n_metals + 1) * n_metals // 2
    assert [(g["role_a"], g["role_b"]) for g in gaps] == [
        (a, b)
        for a in ["poly", *range(n_metals)]
        for b in ["poly", *range(n_metals)]
        if cross_layer_role_order(a) < cross_layer_role_order(b)
    ]
    assert gaps[0] == {
        "role_a": "poly",
        "role_b": 0,
        "layer_a": 66,
        "datatype_a": 20,
        "layer_b": 67,
        "datatype_b": 20,
    }

    pairs = {(g["role_a"], g["role_b"]) for g in _gaps(CROSS_ONLY)}
    assert ("poly", 0) not in pairs
    assert len(pairs) == len(gaps) - 1

    truncated = ParasiticsDeck(
        poly=sky130.PARASITICS.poly, metals=sky130.PARASITICS.metals[:2]
    )
    assert [(g["role_a"], g["role_b"]) for g in _gaps(truncated)] == [
        ("poly", 0),
        ("poly", 1),
        (0, 1),
    ]
    no_poly = ParasiticsDeck(metals=sky130.PARASITICS.metals[:2])
    assert [(g["role_a"], g["role_b"]) for g in _gaps(no_poly)] == [(0, 1)]


def test_capability_fields_carry_the_gap_list_only_on_request():
    """The block's adapter emits `lateral_coupling` as before and adds the
    cross-layer gap list only for a run that requested critical nets."""
    stock = sky130.PARASITICS
    assert _critical_net_coupling_fields(sky130.EXTRACTION_DECK, stock, False) == {
        "lateral_coupling": None
    }
    assert _critical_net_coupling_fields(sky130.EXTRACTION_DECK, stock, True) == {
        "lateral_coupling": "computed",
        "cross_layer_pairs_without_coefficient": _gaps(stock),
    }
