"""Direct checks of the non-adjacent-overlap pass itself (issue #10570),
on hand-built regions rather than extracted layouts: the module's inputs are
plain per-net ``Region`` objects, so the exposure rule, the list's minimum
area and the output order can each be pinned on their own."""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract_parasitics_unmodelled_overlap import (
    compute_unmodelled_overlaps,
)
from klayout_tools.extract_report_canonicalize import (
    _canonicalize_extract_report_for_rerun_diff,
)
from test_extract_parasitics_unmodelled_overlap import METAL1, METAL3, PLATE, _plate


def _net_region(name, boxes):
    net = kdb.Net()
    net.name = name
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return net, region


def test_no_drawn_regions_means_no_finding():
    """Without `layout`/`top_cell` the pass has no view of what lies between
    two levels, and says nothing rather than guessing."""
    deck = get_extraction_deck("gf180mcu", None, None)
    assert compute_unmodelled_overlaps([{}, {}, {}], {}, {}, deck, 0.001, {}) == {
        "unmodelled_overlaps": [],
        "unmodelled_overlap_by_layer_pair": {},
    }


def test_overlapping_shapes_of_one_net_count_once():
    """A net's region may hold overlapping fragments; the exposure is their
    merged area under the upper plate, less each intervening level's union."""
    deck = get_extraction_deck("gf180mcu", None, None)
    low, low_region = _net_region(
        "LOW", [kdb.Box(0, 0, 10000, 10000), kdb.Box(5000, 0, 15000, 10000)]
    )
    mid, mid_region = _net_region("MID", [kdb.Box(0, 0, 10000, 5000)])
    high, high_region = _net_region("HIGH", [kdb.Box(0, 0, 15000, 10000)])
    net_ids = {low: 11, mid: 12, high: 13}
    net_names = {low: "LOW", mid: "MID", high: "HIGH"}
    fields = compute_unmodelled_overlaps(
        [{low: low_region}, {mid: mid_region}, {high: high_region}],
        net_ids,
        net_names,
        deck,
        0.001,
        {"metal0": low_region, "metal1": mid_region, "metal2": high_region},
    )
    # LOW's merged 150 um^2 lies under HIGH's 150 um^2; MID shields the
    # lower half of the left 100 um^2, leaving 100 um^2 exposed.
    assert fields == {
        "unmodelled_overlaps": [
            {
                "lower": _plate({"net": "LOW", "net_id": 11}, 0, METAL1),
                "upper": _plate({"net": "HIGH", "net_id": 13}, 2, METAL3),
                "area_um2": 100.0,
            }
        ],
        "unmodelled_overlap_by_layer_pair": {"0/2": {"count": 1, "area_um2": 100.0}},
    }


def test_findings_are_sorted_by_net_name_whatever_the_walk_order():
    """The pass walks each level's nets in the order it was given them; the
    report lists a pair by lower net name first, so a caller never sees the
    layout's cluster order."""
    deck = get_extraction_deck("gf180mcu", None, None)
    # Walked ZED before BEE; listed BEE before ZED.
    zed, zed_region = _net_region("ZED", [kdb.Box(*PLATE)])
    bee, bee_region = _net_region("BEE", [kdb.Box(20000, 0, 30000, 10000)])
    aye, aye_region = _net_region("AYE", [kdb.Box(0, 0, 30000, 10000)])
    net_ids = {zed: 3, bee: 4, aye: 9}
    net_names = {zed: "ZED", bee: "BEE", aye: "AYE"}
    fields = compute_unmodelled_overlaps(
        [{zed: zed_region, bee: bee_region}, {}, {aye: aye_region}],
        net_ids,
        net_names,
        deck,
        0.001,
        {
            "metal0": zed_region + bee_region,
            "metal1": kdb.Region(),
            "metal2": aye_region,
        },
    )
    assert [
        (finding["lower"]["net"], finding["upper"]["net"], finding["area_um2"])
        for finding in fields["unmodelled_overlaps"]
    ] == [("BEE", "AYE", 100.0), ("ZED", "AYE", 100.0)]
    assert fields["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 2, "area_um2": 200.0}
    }


def test_minimum_area_is_inclusive_and_an_anonymous_net_is_escaped():
    """An overlap of exactly the 10 um^2 minimum is listed, one database unit
    row less is only totalled, and an anonymous net carries the report's
    escaped spelling, as in `parasitics.nets[].net`."""
    deck = get_extraction_deck("gf180mcu", None, None)
    at_min, at_region = _net_region("$7", [kdb.Box(0, 0, 5000, 2000)])
    below, below_region = _net_region("BELOW", [kdb.Box(20000, 0, 25000, 1999)])
    high, high_region = _net_region("HIGH", [kdb.Box(0, 0, 25000, 2000)])
    fields = compute_unmodelled_overlaps(
        [{at_min: at_region, below: below_region}, {}, {high: high_region}],
        {at_min: 7, below: 8, high: 9},
        {at_min: "$7", below: "BELOW", high: "HIGH"},
        deck,
        0.001,
        {
            "metal0": at_region + below_region,
            "metal1": kdb.Region(),
            "metal2": high_region,
        },
    )
    assert [
        (finding["lower"]["net"], finding["area_um2"])
        for finding in fields["unmodelled_overlaps"]
    ] == [("\\$7", 10.0)]
    assert fields["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 2, "area_um2": 19.995}
    }


def _pour_level(prefix, side, first_id):
    """One metal level of a ground pour with ``side * side`` cut-outs, one 4 x
    4 um island net in each: ``(regions by net, ids, names)``, pour first."""
    pitch = 10000
    pour = kdb.Region(kdb.Box(0, 0, side * pitch, side * pitch))
    islands = []
    for cell in range(side * side):
        x0, y0 = (cell % side) * pitch, (cell // side) * pitch
        pour -= kdb.Region(kdb.Box(x0 + 2000, y0 + 2000, x0 + 8000, y0 + 8000))
        islands.append(kdb.Box(x0 + 3000, y0 + 3000, x0 + 7000, y0 + 7000))
    regions, ids, names = {}, {}, {}
    for i, shapes in enumerate([pour, *islands]):
        net, region = _net_region(f"{prefix}{i}", [])
        region += shapes if isinstance(shapes, kdb.Region) else kdb.Region(shapes)
        regions[net], ids[net], names[net] = region, first_id + i, f"{prefix}{i}"
    return regions, ids, names


def test_nets_enclosed_by_a_pour_are_not_paired_with_each_other(monkeypatch):
    """Two coincident ground pours with 49 island nets each: the pours' one
    exposed piece has every island of both levels inside its bounding box and
    none inside its outline. The work must follow the number of nets, not
    the product of the two levels' counts, so the region intersections are
    counted rather than timed: at most ten per island, where pairing the
    islands with each other inside the pours' piece takes 5,000."""
    deck = get_extraction_deck("gf180mcu", None, None)
    side = 7
    islands = side * side
    low, low_ids, low_names = _pour_level("L", side, 1)
    high, high_ids, high_names = _pour_level("H", side, 1001)
    drawn = [kdb.Region(), kdb.Region()]
    for union, level in zip(drawn, (low, high), strict=True):
        for region in level.values():
            union += region

    calls = []
    intersect = kdb.Region.__and__

    def counting(self, other, *args):
        calls.append(1)
        return intersect(self, other, *args)

    monkeypatch.setattr(kdb.Region, "__and__", counting)
    fields = compute_unmodelled_overlaps(
        [low, {}, high],
        {**low_ids, **high_ids},
        {**low_names, **high_names},
        deck,
        0.001,
        {"metal0": drawn[0], "metal1": kdb.Region(), "metal2": drawn[1]},
    )
    # Pour over pour is 70 x 70 um less 49 cut-outs of 36 um^2; each island
    # overlaps only the 4 x 4 um island above it.
    assert {
        (finding["lower"]["net"], finding["upper"]["net"]): finding["area_um2"]
        for finding in fields["unmodelled_overlaps"]
    } == {
        ("L0", "H0"): 3136.0,
        **{(f"L{i}", f"H{i}"): 16.0 for i in range(1, islands + 1)},
    }
    assert fields["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": islands + 1, "area_um2": 3920.0}
    }
    assert 0 < len(calls) <= 10 * islands


def test_rerun_canonical_view_re_sorts_findings_by_rewritten_names():
    """`--check --rerun` rewrites an anonymous net's ``\\$<n>`` spelling to its
    structural identity and re-sorts `parasitics.nets[]`; the findings list,
    whose order also starts with the net names, is re-sorted the same way,
    and its `net_id`s are dropped like every other one."""

    def finding(lower_net, lower_id, area_um2):
        return {
            "lower": {
                "net": lower_net,
                "net_id": lower_id,
                "metal_index": 0,
                "layer": 34,
                "datatype": 0,
            },
            "upper": {"net": "\\$7", "net_id": 7, "metal_index": 2},
            "area_um2": area_um2,
        }

    # Raw order is `\$12` then `\$48`; their structural identities invert it.
    report = {
        "devices": [
            {"name": "M_B", "nets": {"D": "\\$12"}},
            {"name": "M_A", "nets": {"D": "\\$48"}},
        ],
        "nets": [{"name": "\\$12"}, {"name": "\\$48"}, {"name": "\\$7"}],
        "parasitics": {
            "unmodelled_overlaps": [
                finding("\\$12", 12, 50.0),
                finding("\\$48", 48, 60.0),
            ]
        },
    }
    canonical = _canonicalize_extract_report_for_rerun_diff(report)
    overlaps = canonical["parasitics"]["unmodelled_overlaps"]
    assert [entry["lower"]["net"] for entry in overlaps] == [
        "$anon<M_A.D>",
        "$anon<M_B.D>",
    ]
    assert "net_id" not in overlaps[0]["lower"]
    assert [entry["area_um2"] for entry in overlaps] == [60.0, 50.0]
    assert report["parasitics"]["unmodelled_overlaps"][0]["lower"]["net"] == "\\$12"
