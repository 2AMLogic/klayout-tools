"""Tests for what bounds a ``klt polygons`` report (issue #11108): ``--region``,
layer and cell selection, the ``--max-polygons``/``--max-vertices`` caps and
argument validation, on the ``polygons_report`` library function.

Fixtures and expected figures come from ``tests/helpers/polygons_fixture.py``.
``tests/test_polygons.py`` covers the report's area and ordering guarantees.
"""

from __future__ import annotations

import pytest

from helpers.polygons_fixture import (
    DBU,
    LABEL,
    METAL,
    OTHER,
    POLY,
    RING_HOLE_UM,
    SHARED,
    VIA,
    area_dbu2,
    build_fixture,
    build_many_boxes_fixture,
    build_ring_fixture,
    build_two_top_fixture,
    layer_entry,
)
from klayout_tools.polygons import PolygonsError, polygons_report


@pytest.fixture
def fixture(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


# --- --region ----------------------------------------------------------------


def test_region_cuts_a_crossing_shape_at_the_edge(fixture):
    report = polygons_report(fixture, layers=[METAL], region_um=(0.0, 0.0, 2.5, 2.5))
    entry = layer_entry(report, METAL)

    assert report["region_um"] == [0.0, 0.0, 2.5, 2.5]
    assert entry["polygons"] == [
        {
            "hull_um": [
                [0.0, 0.0],
                [0.0, 2.0],
                [1.0, 2.0],
                [1.0, 2.5],
                [2.5, 2.5],
                [2.5, 1.0],
                [2.0, 1.0],
                [2.0, 0.0],
            ],
            "holes_um": [],
        }
    ]
    assert entry["polygon_count"] == 1
    assert entry["merged_area_um2"] == 5.25
    assert sum(area_dbu2(p) for p in entry["polygons"]) * DBU**2 == 5.25
    for x, y in entry["polygons"][0]["hull_um"]:
        assert 0.0 <= x <= 2.5 and 0.0 <= y <= 2.5


def test_region_trimming_a_ring_preserves_its_enclosed_hole(fixture):
    report = polygons_report(
        fixture, layers=[VIA], region_um=(0.5, 0.5, 2.5, 2.5), max_vertices=8
    )
    entry = layer_entry(report, VIA)

    assert entry["merged_area_um2"] == 3.0
    assert entry["polygon_count"] == 1
    assert entry["vertex_count"] == 8
    assert report["truncated"] is False
    assert entry["polygons"] == [
        {
            "hull_um": [[0.5, 0.5], [0.5, 2.5], [2.5, 2.5], [2.5, 0.5]],
            "holes_um": [RING_HOLE_UM],
        }
    ]


def test_region_through_a_hole_removes_the_hole(tmp_path):
    path = tmp_path / "ring.gds"
    build_ring_fixture(path)

    entry = layer_entry(polygons_report(str(path), region_um=(0.5, 1.5, 2.5, 2.5)), VIA)

    assert entry["polygon_count"] == 1
    assert entry["merged_area_um2"] == 1.5
    assert entry["polygons"] == [
        {
            "hull_um": [
                [0.5, 1.5],
                [0.5, 2.5],
                [2.5, 2.5],
                [2.5, 1.5],
                [2.0, 1.5],
                [2.0, 2.0],
                [1.0, 2.0],
                [1.0, 1.5],
            ],
            "holes_um": [],
        }
    ]


def test_region_matching_nothing_gives_empty_lists(fixture):
    nowhere = (100.0, 100.0, 101.0, 101.0)

    empty = layer_entry(
        polygons_report(fixture, layers=[METAL], region_um=nowhere), METAL
    )
    assert empty == {
        "layer": METAL[0],
        "datatype": METAL[1],
        "merged_area_um2": 0.0,
        "polygon_count": 0,
        "vertex_count": 0,
        "polygons": [],
    }
    assert polygons_report(fixture, region_um=nowhere)["layers"] == []


def test_region_is_rounded_to_the_database_unit(fixture):
    """A window edge is rounded to the nearest database unit: 3.4996 um
    rounds up to 3.5 um, the layer's right edge, and keeps it whole;
    3.4994 um rounds down to 3.499 um and cuts it."""
    inside = layer_entry(
        polygons_report(fixture, layers=[METAL], region_um=(0, 0, 3.4996, 6)), METAL
    )
    outside = layer_entry(
        polygons_report(fixture, layers=[METAL], region_um=(0, 0, 3.4994, 6)), METAL
    )

    assert inside["merged_area_um2"] == 12.25
    assert inside["polygon_count"] == 2
    assert outside["merged_area_um2"] < 12.25
    assert all(
        round(x / DBU) <= 3499 for p in outside["polygons"] for x, _ in p["hull_um"]
    )


# --- Layer and cell selection -----------------------------------------------


def test_default_lists_only_layers_with_merged_geometry(fixture):
    report = polygons_report(fixture)

    assert [(e["layer"], e["datatype"]) for e in report["layers"]] == [POLY, METAL, VIA]
    assert all(e["polygon_count"] > 0 for e in report["layers"])


def test_known_but_empty_layer_is_reported_empty(fixture):
    report = polygons_report(fixture, layers=[VIA, LABEL])

    assert [(e["layer"], e["datatype"]) for e in report["layers"]] == [LABEL, VIA]
    empty = layer_entry(report, LABEL)
    assert empty["polygons"] == []
    assert empty["polygon_count"] == 0
    assert empty["vertex_count"] == 0
    assert empty["merged_area_um2"] == 0.0
    assert layer_entry(report, VIA)["polygon_count"] == 1


def test_carried_layer_outside_the_top_cell_hierarchy_is_empty(tmp_path):
    path = tmp_path / "two.gds"
    build_two_top_fixture(path)

    assert layer_entry(
        polygons_report(str(path), top="TOP1", layers=[OTHER]), OTHER
    ) == {
        "layer": OTHER[0],
        "datatype": OTHER[1],
        "merged_area_um2": 0.0,
        "polygon_count": 0,
        "vertex_count": 0,
        "polygons": [],
    }
    assert (
        layer_entry(polygons_report(str(path), top="TOP1"), SHARED)["polygon_count"]
        == 1
    )
    assert polygons_report(str(path), top="TOP1")["top_cell"] == "TOP1"


def test_explicit_layers_are_sorted_and_deduplicated(fixture):
    report = polygons_report(fixture, layers=[VIA, POLY, VIA])

    assert [(e["layer"], e["datatype"]) for e in report["layers"]] == [POLY, VIA]


def test_unknown_layer_raises(fixture):
    with pytest.raises(
        PolygonsError, match=r"layer 99/0 not found in '.*fixture\.gds'"
    ):
        polygons_report(fixture, layers=[(99, 0)])
    with pytest.raises(PolygonsError, match=r"layer 99/0 not found"):
        polygons_report(fixture, layers=[METAL, (99, 0)])


def test_malformed_layers_raise(fixture):
    for bad in ([(68,)], [("68", 20)], [(-1, 0)], [True, 20], "68/20"):
        with pytest.raises(PolygonsError, match="layers entries must be"):
            polygons_report(fixture, layers=bad)


def test_ambiguous_or_unknown_top_cell_raises(tmp_path):
    path = tmp_path / "two.gds"
    build_two_top_fixture(path)

    with pytest.raises(
        PolygonsError, match=r"has 2 top cells \(TOP1, TOP2\); pass --top to select one"
    ):
        polygons_report(str(path))
    with pytest.raises(PolygonsError, match=r"cell 'TOP3' not found in '.*two\.gds'"):
        polygons_report(str(path), top="TOP3")


# --- Caps ---------------------------------------------------------------------


def test_low_polygon_cap_truncates_without_changing_counts_or_area(fixture):
    full = layer_entry(polygons_report(fixture, layers=[POLY]), POLY)
    report = polygons_report(fixture, layers=[POLY], max_polygons=1)
    capped = layer_entry(report, POLY)

    assert report["truncated"] is True
    assert report["max_polygons"] == 1
    assert capped["polygons"] == full["polygons"][:1]
    for field in ("merged_area_um2", "polygon_count", "vertex_count"):
        assert capped[field] == full[field]


def test_low_vertex_cap_leaves_out_big_polygons_whole(fixture):
    full = layer_entry(polygons_report(fixture, layers=[METAL]), METAL)
    report = polygons_report(fixture, layers=[METAL], max_vertices=5)
    capped = layer_entry(report, METAL)

    assert report["truncated"] is True
    assert report["max_vertices"] == 5
    assert capped["polygons"] == full["polygons"][1:]
    assert len(capped["polygons"][0]["hull_um"]) == 4
    for field in ("merged_area_um2", "polygon_count", "vertex_count"):
        assert capped[field] == full[field]


def test_zero_lifts_both_caps(fixture):
    report = polygons_report(fixture, max_polygons=0, max_vertices=0)

    assert report["truncated"] is False
    assert all(len(e["polygons"]) == e["polygon_count"] for e in report["layers"])


def test_polygon_cap_prunes_while_collecting(tmp_path):
    """Nine polygons against a cap of two pass the collector's four-times
    pruning threshold; the answer is still the two smallest."""
    path = tmp_path / "many.gds"
    build_many_boxes_fixture(path, 9)

    report = polygons_report(str(path), max_polygons=2)
    entry = layer_entry(report, METAL)

    assert report["truncated"] is True
    assert [p["hull_um"][0] for p in entry["polygons"]] == [[0.0, 0.0], [2.0, 0.0]]
    assert entry["polygon_count"] == 9


def test_negative_caps_raise(fixture):
    with pytest.raises(PolygonsError, match=r"max_polygons must be >= 0 .* got -1"):
        polygons_report(fixture, max_polygons=-1)
    with pytest.raises(PolygonsError, match=r"max_vertices must be >= 0 .* got -5"):
        polygons_report(fixture, max_vertices=-5)


# --- Argument validation ------------------------------------------------------


def test_degenerate_region_raises(fixture):
    for region in ((0.0, 0.0, 0.0, 5.0), (5.0, 0.0, 0.0, 5.0)):
        with pytest.raises(PolygonsError, match="right > left and top > bottom"):
            polygons_report(fixture, region_um=region)
    for region in (
        (0.0, 0.0, float("nan"), 5.0),
        (0.0, 0.0, 1.0),
        "0,0,1,1",
        7,
    ):
        with pytest.raises(PolygonsError, match="four finite numbers"):
            polygons_report(fixture, region_um=region)


def test_region_narrower_than_the_database_unit_raises(tmp_path):
    path = tmp_path / "coarse.gds"
    build_fixture(path, dbu=0.01)

    with pytest.raises(
        PolygonsError, match=r"rounds to zero width or height at .*dbu=0.01"
    ):
        polygons_report(str(path), region_um=(0.0, 0.0, 0.004, 1.0))


def test_arguments_are_validated_before_the_file_is_read(tmp_path):
    missing = str(tmp_path / "missing.gds")
    with pytest.raises(PolygonsError, match="layers entries must be"):
        polygons_report(missing, layers=[(68,)])
    with pytest.raises(PolygonsError, match="four finite numbers"):
        polygons_report(missing, region_um=(0.0, 0.0, 1.0))
    with pytest.raises(PolygonsError, match="max_polygons must be >= 0"):
        polygons_report(missing, max_polygons=-1)
    with pytest.raises(PolygonsError, match="max_vertices must be >= 0"):
        polygons_report(missing, max_vertices=-1)
