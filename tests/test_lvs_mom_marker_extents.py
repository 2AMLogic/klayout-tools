"""`cap_cmomi` `w_um`/`l_um` are recognition-marker extents, not the PCell's
`w`/`l` (issue #11789): a `device.property` entry says so. The extents are
reached here through `options.compare_parameters`, and through sizes the
default tile-count compare rejects (see `test_lvs_mom_tile_compare.py`).
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from _lvs_mom_marker_support import (
    _CORE_X,
    _CORE_Y,
    _DECKS,
    _EXTENTS,
    _NX,
    _NY,
    _PCELL,
    _PLAIN_NUMBERS,
    _compare,
    _property_entries,
    _write_cap_gds,
)
from klayout_tools.extract import run_extract
from klayout_tools.extract_base import (
    MOM_FEED_DOUBLE,
    MOM_FEED_NONE,
    MOM_FEED_SAME,
    MOM_FEED_UNMEASURED,
)
from klayout_tools.extract_mom_capacitor_class import mom_marker_axes


@pytest.mark.parametrize("deck", _DECKS)
@pytest.mark.parametrize("feed", sorted(_PCELL))
def test_plain_number_compare_says_the_values_are_marker_extents(tmp_path, deck, feed):
    gds = _write_cap_gds(tmp_path / "cap.gds", deck, *_PCELL[feed])
    (device,) = run_extract(gds, deck)["devices"]
    assert device["feed"] == feed
    w_um, l_um = _EXTENTS[feed]
    assert device["params"]["w_um"] == pytest.approx(w_um)
    assert device["params"]["l_um"] == pytest.approx(l_um)

    report = _compare(
        tmp_path, deck, {"file": gds}, "W=30U L=30U", options=_PLAIN_NUMBERS
    )

    assert report["status"] == "mismatch"
    entries = _property_entries(report)
    # `feed=none` has no width overhang, but 29.37 still is not the requested 30.
    assert set(entries) == {"w_um", "l_um"}
    for name, pcell, tiles in (("w_um", "w", _NY), ("l_um", "l", _NX)):
        entry = entries[name]
        assert entry["severity"] == "error"
        assert entry["property"]["reference"] == pytest.approx(30.0)
        assert (
            f"recognition marker's extent, not the PCell's '{pcell}' (feed={feed}: "
            f"{name} = n*" in entry["description"]
        )
        extent = entry["details"]["marker_extent"]
        assert extent["feed"] == feed
        assert extent["pcell_parameter"] == pcell
        assert extent["layout_tiles"] == tiles
        assert extent["reference_as_pcell_tiles"] == tiles
        assert tiles * extent["tile_um"] + extent["overhang_um"] == pytest.approx(
            entry["property"]["layout"]
        )


def test_reference_one_tile_off_reports_the_differing_tile_count(tmp_path):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])

    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, "W=30U L=29U")

    assert report["status"] == "mismatch"
    extent = _property_entries(report)["l_um"]["details"]["marker_extent"]
    assert (extent["layout_tiles"], extent["reference_as_pcell_tiles"]) == (35, 34)


@pytest.mark.parametrize(
    "card_params, expected_tiles",
    [("W=8.8999999U L=8.3999999U", (10, 10)), ("W=0.89U L=0.42U", (2, 1))],
    ids=["epsilon", "minimum"],
)
def test_pcell_tile_rule_in_mismatch_matches_the_reference_count(
    tmp_path, card_params, expected_tiles
):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])
    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, card_params)

    entries = _property_entries(report)
    for name, rule, tiles in (
        ("w_um", "max(2, floor(w/0.89 + 1e-06))", expected_tiles[0]),
        ("l_um", "max(1, floor(l/0.84 + 1e-06))", expected_tiles[1]),
    ):
        entry = entries[name]
        assert entry["details"]["marker_extent"]["reference_as_pcell_tiles"] == tiles
        assert f"gives n={tiles}" in entry["description"]
        assert f"n = {rule}" in entry["description"]


def test_reference_carrying_the_marker_extents_still_matches(tmp_path):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])

    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, "W=30.01U L=31.2U")

    assert report["status"] == "match"
    assert not _property_entries(report)


def test_pre_extracted_netlist_is_annotated_from_its_feed_token(tmp_path):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", *_PCELL["double"])
    netlist = tmp_path / "cap.spice"
    top = run_extract(gds, "sg13cmos5l", output=str(netlist))["top"]

    layout = {"netlist": str(netlist), "top": top}
    by_tiles = _compare(tmp_path, "sg13cmos5l", layout, "W=30U L=30U")
    off_by_one = _compare(tmp_path, "sg13cmos5l", layout, "W=30U L=29U")

    assert by_tiles["status"] == "match"
    assert off_by_one["status"] == "mismatch"
    extent = _property_entries(off_by_one)["l_um"]["details"]["marker_extent"]
    assert extent["layout_tiles"] == _NX


@pytest.mark.parametrize("pre_extracted", [False, True], ids=["gds", "netlist"])
def test_rotated_marker_with_ambiguous_tile_counts_omits_pcell_relation(
    tmp_path, pre_extracted
):
    deck = "sg13cmos5l"
    # W=2U, L=77U draws 2 rows and 91 columns. With the extents swapped,
    # treating the marker as unrotated would suggest 86 rows and 2 columns.
    core_x, core_y = 91 * 0.84, 2 * 0.89
    gds = _write_cap_gds(
        tmp_path / "rotated.gds",
        deck,
        (-0.05, 0.0, core_x + 0.05, core_y),
        [(1, 0.1, 0.0), (1, core_x - 0.1, core_y)],
        transform=kdb.Trans.R90,
    )
    netlist = tmp_path / "rotated.spice"
    extraction = run_extract(gds, deck, output=str(netlist))
    (device,) = extraction["devices"]
    assert device["feed"] == "none"
    assert device["params"]["w_um"] == pytest.approx(76.54)
    assert device["params"]["l_um"] == pytest.approx(1.78)

    layout = {"file": gds}
    if pre_extracted:
        layout = {"netlist": str(netlist), "top": extraction["top"]}
    report = _compare(tmp_path, deck, layout, "W=2U L=77U")

    assert report["status"] == "mismatch"
    entries = _property_entries(report)
    assert set(entries) == {"w_um", "l_um"}
    for name, entry in entries.items():
        assert entry["description"] == f"matched device parameter '{name}' differs"
        assert "marker_extent" not in (entry.get("details") or {})


@pytest.mark.parametrize(
    "marker, ports, feed",
    [
        # Exact `double` extents, but ports at no PCell position: unmeasured.
        (
            _PCELL["double"][0],
            [(1, -0.6, 2.0), (1, _CORE_X + 0.6, _CORE_Y / 2 + 2.0)],
            None,
        ),
        # Ports read as `double`, but extents the PCell never draws.
        ((0.0, 0.0, 10.0, 4.0), [(1, 0.5, 2.0), (1, 9.5, 2.0)], "double"),
    ],
    ids=["unmeasured-feed", "not-pcell-extents"],
)
def test_hand_drawn_marker_asserts_no_pcell_relation(tmp_path, marker, ports, feed):
    gds = _write_cap_gds(tmp_path / "cap.gds", "sg13cmos5l", marker, ports)
    (device,) = run_extract(gds, "sg13cmos5l")["devices"]
    assert device.get("feed") == feed

    report = _compare(tmp_path, "sg13cmos5l", {"file": gds}, "W=30U L=30U")

    entries = _property_entries(report)
    assert set(entries) == {"w_um", "l_um"}
    for name, entry in entries.items():
        assert entry["description"] == f"matched device parameter '{name}' differs"
        assert "marker_extent" not in (entry.get("details") or {})


@pytest.mark.parametrize(
    "feed, extents",
    [
        (MOM_FEED_UNMEASURED, {"W": 30.01, "L": 31.2}),
        (MOM_FEED_DOUBLE, {"W": 30.01, "L": 31.0}),  # one axis off the tiles
        (MOM_FEED_SAME, {"W": 30.01, "L": 31.2}),  # another variant's extents
        (MOM_FEED_DOUBLE, {"W": 1.53, "L": 31.2}),  # one row: PCell draws two
    ],
)
def test_marker_axes_refuse_what_the_pcell_does_not_draw(feed, extents):
    assert mom_marker_axes(feed, extents) == {}


def test_marker_axes_floor_requests_like_the_pcell():
    axes = mom_marker_axes(MOM_FEED_NONE, {"W": 29.37, "L": 29.5})
    assert (axes["W"].tiles, axes["L"].tiles) == (_NY, _NX)
    # An exact multiple of the tile does not lose a column to float noise.
    assert axes["L"].requested_tiles(8.4) == 10
    assert axes["L"].requested_tiles(8.39) == 9
    # Never fewer than two rows.
    assert axes["W"].requested_tiles(1.0) == 2


def test_marker_axes_reports_the_same_counts_in_both_orientations():
    axes = mom_marker_axes(MOM_FEED_NONE, {"W": 1.78, "L": 1.78})
    assert (axes["W"].tiles, axes["L"].tiles) == (2, 2)
