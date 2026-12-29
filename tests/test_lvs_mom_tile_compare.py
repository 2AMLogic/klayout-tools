"""`klt lvs` compares `cap_cmomi` size by the PCell tile counts each side
draws, not by the recognition marker's extents (issue #11832)."""

from __future__ import annotations

import copy
import json

import pytest

from _lvs_mom_marker_support import (
    _CORE_X,
    _CORE_Y,
    _DECKS,
    _PCELL,
    _compare,
    _entries,
    _pcell,
    _property_entries,
    _tile_entries,
    _write_cap_gds,
)
from klayout_tools import evidence_canonicalize as ec
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize("feed", sorted(_PCELL))
def test_cell_instantiated_with_the_schematic_parameters_matches(tmp_path, deck, feed):
    # Issue #11832's own case: `w=10u l=10u` draws 11 columns by 11 rows.
    gds = _write_cap_gds(tmp_path / "cap.gds", deck, *_pcell(feed, 11, 11))

    report = _compare(
        tmp_path,
        deck,
        {"file": gds},
        f"W=10U L=10U MMIN=1 MMAX=4 FEED={feed}",
    )

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    entries = _tile_entries(report)
    assert set(entries) == {"w_um", "l_um"}
    for name, pcell in (("w_um", "w"), ("l_um", "l")):
        entry = entries[name]
        assert entry["severity"] == "warning"
        assert entry["property"]["reference"] == pytest.approx(10.0)
        extent = entry["details"]["marker_extent"]
        assert (extent["feed"], extent["pcell_parameter"]) == (feed, pcell)
        assert extent["layout_tiles"] == 11
        assert extent["tile_um"] * 11 + extent["overhang_um"] == pytest.approx(
            entry["property"]["layout"]
        )


@pytest.mark.parametrize("feed", sorted(_PCELL))
@pytest.mark.parametrize(
    "card_params, differing",
    [
        ("W=29U L=30U", "w_um"),  # 32 rows, the layout has 33
        ("W=30.3U L=30U", "w_um"),  # 34 rows
        ("W=30U L=29U", "l_um"),  # 34 columns, the layout has 35
        ("W=30U L=31U", "l_um"),  # 36 columns
    ],
)
def test_reference_drawing_another_tile_count_mismatches_on_that_axis(
    tmp_path, feed, card_params, differing
):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL[feed])

    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, card_params)

    assert report["status"] == "mismatch"
    assert set(_property_entries(report)) == {differing}
    assert not _tile_entries(report)


@pytest.mark.parametrize("feed", sorted(_PCELL))
def test_extracted_netlist_compared_back_matches_on_equal_values(tmp_path, feed):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL[feed])
    netlist = tmp_path / "cap.spice"
    top = run_extract(gds, "sg13cmos5l", output=str(netlist))["top"]

    report = run_lvs(
        json.dumps(
            {
                "layout": {"deck": "sg13cmos5l", "file": gds},
                "reference": {
                    "netlist": str(netlist),
                    "top": top,
                    "deck": "sg13cmos5l",
                },
            }
        )
    )

    assert report["status"] == "match"
    assert not _tile_entries(report)


def test_each_axis_may_be_stated_either_way(tmp_path):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])

    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, "W=30.01U L=30U")

    assert report["status"] == "match"
    assert set(_tile_entries(report)) == {"l_um"}


def test_sizes_stay_with_their_own_capacitor(tmp_path):
    gds = _write_cap_gds(
        tmp_path / "cap.gds",
        "sg13cmos5l",
        *_PCELL["double"],
        more=(_pcell("double", 11, 11),),
    )

    # The two capacitors are otherwise interchangeable, so anchor the pins.
    def compare(*cards: str) -> dict:
        options = {"anchor_top_level_pins": True}
        return _compare(tmp_path, "sg13cmos5l", {"file": gds}, *cards, options=options)

    right = compare("W=30U L=30U", "W=10U L=10U")
    swapped = compare("W=10U L=10U", "W=30U L=30U")
    both_large = compare("W=30U L=30U", "W=30U L=30U")

    assert right["status"] == "match"
    assert right["counts"]["devices"]["matched"] == 2
    assert swapped["status"] == "mismatch"
    assert both_large["status"] == "mismatch"


def test_feed_variants_of_one_size_both_match_without_a_stated_feed(tmp_path):
    gds = _write_cap_gds(
        tmp_path / "cap.gds",
        "sg13cmos5l",
        *_PCELL["double"],
        more=(_PCELL["none"],),
    )

    report = _compare(
        tmp_path, "sg13cmos5l", {"file": gds}, "W=30U L=30U", "W=30U L=30U"
    )

    assert report["status"] == "match"
    assert report["counts"]["devices"]["matched"] == 2


@pytest.mark.parametrize("card_params", ["", "W=0U L=0U"], ids=["omitted", "zero"])
def test_reference_stating_no_size_is_not_read_as_the_smallest_cell(
    tmp_path, card_params
):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_pcell("double", 1, 2))

    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, card_params)

    assert report["status"] == "mismatch"


def test_marker_the_pcell_does_not_draw_matches_only_its_own_extents(tmp_path):
    # One PCell marker beside a hand-drawn 10 x 4 um one, in the same class.
    hand_drawn = ((0.0, 0.0, 10.0, 4.0), [(1, 0.5, 2.0), (1, 9.5, 2.0)])
    gds = _write_cap_gds(
        tmp_path / "cap.gds",
        "sg13cmos5l",
        *_PCELL["double"],
        more=(hand_drawn,),
    )

    own_extents = _compare(
        tmp_path, "sg13cmos5l", {"file": gds}, "W=30U L=30U", "W=4U L=10U"
    )
    # `w=4 l=10` as PCell parameters would be 4 rows by 11 columns, and so
    # would `w=4.2`: neither relation is asserted for the hand-drawn marker.
    same_tiles = _compare(
        tmp_path, "sg13cmos5l", {"file": gds}, "W=30U L=30U", "W=4.2U L=10U"
    )

    assert own_extents["status"] == "match"
    assert set(_tile_entries(own_extents)) == {"w_um", "l_um"}
    assert same_tiles["status"] == "mismatch"
    assert set(_property_entries(same_tiles)) == {"w_um"}


def test_tolerance_is_not_vetoed_by_an_axis_that_agrees_by_tiles(tmp_path):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])

    # W=29 draws one row fewer (3.4% off the extent); L=30 draws the same
    # columns although it is 3.8% off the extent, over the tolerance.
    report = _compare(
        tmp_path,
        "sg13cmos5l",
        {"file": gds},
        "W=29U L=30U",
        options={"parameter_tolerance": 0.035},
    )

    assert report["status"] == "match"
    assert set(_entries(report, "device.parameter_tolerated")) == {"w_um"}


def test_compare_parameters_topology_only_still_overrides(tmp_path):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])

    report = _compare(
        tmp_path,
        "sg13cmos5l",
        {"file": gds},
        "W=2U L=2U",
        options={"compare_parameters": {"cap_cmomi": []}},
    )

    assert report["status"] == "match"
    assert not _tile_entries(report)
    assert report["category_counts"]["device.parameter_excluded"] == 2


@pytest.mark.parametrize(
    "card_params, status",
    [("W=29.37U L=29.4U", "match"), ("W=30U L=30U", "mismatch")],
)
def test_cap_cmomf_is_still_compared_by_value(tmp_path, card_params, status):
    # Its PCell draws the marker as exactly `l` x `w`.
    gds = _write_cap_gds(
        tmp_path / "cap.gds",
        "sg13cmos5l",
        (0.0, 0.0, _CORE_X, _CORE_Y),
        [(1, 0.1, _CORE_Y / 2), (1, _CORE_X - 0.1, _CORE_Y / 2)],
        marker_layer=(99, 40),  # Recog.momf
    )

    report = _compare(
        tmp_path, "sg13cmos5l", {"file": gds}, card_params, model="cap_cmomf"
    )

    assert report["status"] == status
    assert not _tile_entries(report)


def test_rerun_view_ignores_a_renumbered_layout_handle(tmp_path):
    # The unnamed layout device reports KLayout's per-run counter (issue #8736).
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])
    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, "W=30U L=30U")
    entries = _tile_entries(report)
    assert {entry["device"]["layout"] for entry in entries.values()} == {"\\$1"}

    renumbered = copy.deepcopy(report)
    for entry in _tile_entries(renumbered).values():
        entry["device"]["layout"] = "\\$70"

    result = ec.rerun_result_for("lvs", "r.json", committed=renumbered, fresh=report)
    assert result["drift"] == []
    assert ec.canonicalize(renumbered, "lvs") == ec.canonicalize(report, "lvs")
