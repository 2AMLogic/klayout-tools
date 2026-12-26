"""Tests for the ``polygons_report`` library function behind ``klt polygons``
(issue #11108).

Fixtures come from ``tests/helpers/polygons_fixture.py``; every expected
figure below is hand-computed from the numbers stated there.
``tests/test_polygons_cli.py`` covers the CLI surface, the response schema and
run-to-run determinism.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.polygons_fixture import (
    DBU,
    LABEL,
    METAL,
    OTHER,
    POLY,
    SHARED,
    VIA,
    build_fixture,
    build_many_boxes_fixture,
    build_overlap_fixture,
    build_ring_fixture,
    build_two_top_fixture,
)
from klayout_tools import polygons as polygons_module
from klayout_tools.draw import REQUEST_SCHEMA, draw
from klayout_tools.polygons import (
    DEFAULT_MAX_POLYGONS,
    DEFAULT_MAX_VERTICES,
    PolygonsError,
    polygons_report,
)
from klayout_tools.stats import stats_report

#: The 8-vertex polygon the fixture's two overlapping 2000 x 2000 boxes make,
#: one at the origin and one at (1000, 1000) dbu: clockwise from (0, 0) um.
_OVERLAP_HULL = [
    [0.0, 0.0],
    [0.0, 2.0],
    [1.0, 2.0],
    [1.0, 3.0],
    [3.0, 3.0],
    [3.0, 1.0],
    [2.0, 1.0],
    [2.0, 0.0],
]
#: The same shape for the two 1000 x 1000 overlap-fixture boxes.
_SMALL_OVERLAP_HULL = [
    [0.0, 0.0],
    [0.0, 1.0],
    [0.5, 1.0],
    [0.5, 1.5],
    [1.5, 1.5],
    [1.5, 0.5],
    [1.0, 0.5],
    [1.0, 0.0],
]
_RING_HULL = [[0.0, 0.0], [0.0, 3.0], [3.0, 3.0], [3.0, 0.0]]
_RING_HOLE = [[1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 2.0]]
#: ``SLANT``'s triangle -- (0, 0), (2000, 0), (2000, 2000) dbu -- mirrored about
#: x, turned 90 degrees and moved to (14000, 2000).
_SLANT_HULL = [[14.0, 2.0], [14.0, 4.0], [16.0, 4.0]]
_ARRAY_HULL = [[0.0, 4.0], [0.0, 5.5], [3.5, 5.5], [3.5, 4.0]]


@pytest.fixture
def fixture(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


def _signed_area2(loop: list) -> float:
    """Twice a loop's signed area; negative when clockwise (y up)."""
    return sum(
        x0 * y1 - x1 * y0
        for (x0, y0), (x1, y1) in zip(loop, loop[1:] + loop[:1], strict=True)
    )


def _area_um2(polygon: dict) -> float:
    """A polygon's area by the documented rule: hull minus holes."""
    return (
        -(
            _signed_area2(polygon["hull_um"])
            + sum(_signed_area2(hole) for hole in polygon["holes_um"])
        )
        / 2
    )


def _area_dbu2(polygon: dict) -> int:
    """The same rule on the coordinates rounded back to database units, so
    the comparison with ``klt stats`` is exact integer arithmetic."""

    def dbu(loop):
        return [(round(x / DBU), round(y / DBU)) for x, y in loop]

    return (
        -(
            _signed_area2(dbu(polygon["hull_um"]))
            + sum(_signed_area2(dbu(hole)) for hole in polygon["holes_um"])
        )
        // 2
    )


def _layer(report: dict, pair: tuple[int, int]) -> dict:
    return next(
        entry
        for entry in report["layers"]
        if (entry["layer"], entry["datatype"]) == pair
    )


def _merged_region(path: str, cell: str, pair: tuple[int, int]) -> kdb.Region:
    layout = kdb.Layout()
    layout.read(path)
    return kdb.Region(
        layout.cell(cell).begin_shapes_rec(layout.find_layer(*pair))
    ).merged()


def _stats_merged_area(path: str) -> dict[tuple[int, int], float]:
    return {
        (entry["layer"], entry["datatype"]): entry["merged_area_um2"]
        for entry in stats_report(path, per_layer=True, include_provenance=False)[
            "layers"
        ]
    }


# --- The report and its guarantees -----------------------------------------


def test_report_shape(fixture):
    report = polygons_report(fixture)

    assert report == {
        "schema_version": 1,
        "file": fixture,
        "dbu_um": DBU,
        "top_cell": "TOP",
        "region_um": None,
        "max_polygons": DEFAULT_MAX_POLYGONS,
        "max_vertices": DEFAULT_MAX_VERTICES,
        "truncated": False,
        "layers": report["layers"],
    }
    assert [(e["layer"], e["datatype"]) for e in report["layers"]] == [POLY, METAL, VIA]
    assert [(e["polygon_count"], e["vertex_count"]) for e in report["layers"]] == [
        (3, 14),
        (2, 12),
        (1, 8),
    ]


def test_area_from_hulls_minus_holes_equals_stats_merged_area(fixture):
    """Overlapping shapes, a hierarchy and an array: the area computed from
    the returned hulls minus holes is ``klt stats`` ``merged_area_um2`` for
    every layer, exactly."""
    stats = _stats_merged_area(fixture)
    report = polygons_report(fixture)

    assert set(stats) >= {(e["layer"], e["datatype"]) for e in report["layers"]}
    for entry in report["layers"]:
        pair = (entry["layer"], entry["datatype"])
        from_loops = sum(_area_dbu2(polygon) for polygon in entry["polygons"])
        assert from_loops * DBU**2 == stats[pair]
        assert sum(_area_um2(p) for p in entry["polygons"]) == pytest.approx(
            stats[pair]
        )
        assert entry["merged_area_um2"] == stats[pair]


def test_ring_is_one_polygon_with_one_hole(tmp_path):
    path = tmp_path / "ring.gds"
    build_ring_fixture(path)

    entry = _layer(polygons_report(str(path)), VIA)

    assert entry["polygon_count"] == 1
    assert entry["vertex_count"] == 8
    assert entry["polygons"] == [{"hull_um": _RING_HULL, "holes_um": [_RING_HOLE]}]
    assert _area_um2(entry["polygons"][0]) == pytest.approx(8.0)
    assert entry["merged_area_um2"] == 8.0


def test_two_overlapping_boxes_are_one_polygon(tmp_path):
    path = tmp_path / "overlap.gds"
    build_overlap_fixture(path)

    entry = _layer(polygons_report(str(path)), METAL)

    assert entry["polygon_count"] == 1
    assert entry["polygons"] == [{"hull_um": _SMALL_OVERLAP_HULL, "holes_um": []}]
    assert _area_um2(entry["polygons"][0]) == pytest.approx(1.75)
    assert entry["merged_area_um2"] == 1.75


def test_merge_is_what_makes_the_boxes_one_polygon(tmp_path, monkeypatch):
    """Negative control: without the merge step the two drawn boxes stay two
    polygons and the area no longer agrees with ``klt stats``, so the test
    above fails if ``merged()`` is ever dropped from the merge rule."""
    path = tmp_path / "overlap.gds"
    build_overlap_fixture(path)

    def unmerged(top_cell, layer_index):
        return kdb.Region(top_cell.begin_shapes_rec(layer_index))

    monkeypatch.setattr(polygons_module, "merged_region", unmerged)
    entry = _layer(polygons_report(str(path)), METAL)
    stats = _stats_merged_area(str(path))
    from_loops = sum(_area_um2(p) for p in entry["polygons"])

    assert entry["polygon_count"] == 2
    assert from_loops == pytest.approx(2.0)
    assert stats[METAL] == 1.75
    assert from_loops != stats[METAL]


def test_corner_touching_shapes_are_one_self_touching_polygon(fixture):
    """The documented rule: shapes sharing only a corner are one polygon
    whose hull visits the corner twice, and the area rule still holds."""
    entry = _layer(polygons_report(fixture), POLY)
    corner = next(p for p in entry["polygons"] if p["hull_um"][0] == [10.0, 0.0])

    assert entry["polygon_count"] == 3
    assert corner == {
        "hull_um": [
            [10.0, 0.0],
            [10.0, 1.0],
            [11.0, 1.0],
            [11.0, 2.0],
            [12.0, 2.0],
            [12.0, 1.0],
            [11.0, 1.0],
            [11.0, 0.0],
        ],
        "holes_um": [],
    }
    assert _area_um2(corner) == pytest.approx(2.0)


def test_hierarchy_and_array_are_flattened_and_merged(fixture):
    report = polygons_report(fixture)
    metal = _layer(report, METAL)
    poly = _layer(report, POLY)

    assert [p["hull_um"] for p in metal["polygons"]] == [_OVERLAP_HULL, _ARRAY_HULL]
    assert _SLANT_HULL in [p["hull_um"] for p in poly["polygons"]]
    assert [[6.0, 0.0], [8.0, 2.0], [8.0, 0.0]] in [
        p["hull_um"] for p in poly["polygons"]
    ]


def test_loops_start_at_the_smallest_vertex_and_run_fixed_directions(fixture):
    for entry in polygons_report(fixture)["layers"]:
        for polygon in entry["polygons"]:
            assert polygon["hull_um"][0] == min(polygon["hull_um"])
            assert _signed_area2(polygon["hull_um"]) < 0
            assert len(polygon["hull_um"]) >= 3
            for hole in polygon["holes_um"]:
                assert hole[0] == min(hole)
                assert _signed_area2(hole) > 0


def test_loop_and_rotate_helpers():
    square = [(0, 0), (1, 0), (1, 1), (0, 1)]

    assert polygons_module._rotate([(1, 1), (0, 1), (0, 0), (1, 0)]) == square
    assert polygons_module._loop(square, clockwise=True) == [
        (0, 0),
        (0, 1),
        (1, 1),
        (1, 0),
    ]
    assert polygons_module._loop(square, clockwise=False) == square
    assert polygons_module._loop([(0, 0), (0, 1), (1, 1), (1, 0)], clockwise=False) == (
        square
    )
    # A loop whose smallest vertex appears twice starts on the smaller turn.
    assert polygons_module._rotate([(0, 0), (1, 1), (0, 0), (1, 0)]) == [
        (0, 0),
        (1, 0),
        (0, 0),
        (1, 1),
    ]


def test_polygons_are_sorted_by_box(tmp_path):
    """A row of disjoint boxes stored in reverse comes back left to right."""
    path = tmp_path / "many.gds"
    build_many_boxes_fixture(path, 5)

    entry = _layer(polygons_report(str(path)), METAL)

    assert [p["hull_um"][0] for p in entry["polygons"]] == [
        [0.0, 0.0],
        [2.0, 0.0],
        [4.0, 0.0],
        [6.0, 0.0],
        [8.0, 0.0],
    ]
    assert entry["polygon_count"] == 5
    assert entry["vertex_count"] == 20


# --- --region ----------------------------------------------------------------


def test_region_cuts_a_crossing_shape_at_the_edge(fixture):
    report = polygons_report(fixture, layers=[METAL], region_um=(0.0, 0.0, 2.5, 2.5))
    entry = _layer(report, METAL)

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
    assert sum(_area_dbu2(p) for p in entry["polygons"]) * DBU**2 == 5.25
    for x, y in entry["polygons"][0]["hull_um"]:
        assert 0.0 <= x <= 2.5 and 0.0 <= y <= 2.5


def test_region_through_a_hole_removes_the_hole(tmp_path):
    path = tmp_path / "ring.gds"
    build_ring_fixture(path)

    entry = _layer(polygons_report(str(path), region_um=(0.5, 1.5, 2.5, 2.5)), VIA)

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
    report = polygons_report(
        fixture, layers=[METAL], region_um=(100.0, 100.0, 101.0, 101.0)
    )

    assert _layer(report, METAL) == {
        "layer": METAL[0],
        "datatype": METAL[1],
        "merged_area_um2": 0.0,
        "polygon_count": 0,
        "vertex_count": 0,
        "polygons": [],
    }
    assert (
        polygons_report(fixture, region_um=(100.0, 100.0, 101.0, 101.0))["layers"] == []
    )


def test_region_is_rounded_to_the_database_unit(fixture):
    """A window edge is rounded to the nearest database unit: 3.4996 um
    rounds up to 3.5 um, the layer's right edge, and keeps it whole;
    3.4994 um rounds down to 3.499 um and cuts it."""
    inside = _layer(
        polygons_report(fixture, layers=[METAL], region_um=(0, 0, 3.4996, 6)), METAL
    )
    outside = _layer(
        polygons_report(fixture, layers=[METAL], region_um=(0, 0, 3.4994, 6)), METAL
    )

    assert inside["merged_area_um2"] == 12.25
    assert inside["polygon_count"] == 2
    assert outside["merged_area_um2"] < 12.25
    assert all(
        round(x / DBU) <= 3499 for p in outside["polygons"] for x, _ in p["hull_um"]
    )


# --- Round trip, stream format, storage order -------------------------------


def test_drawn_output_xors_to_zero_against_the_source(tmp_path):
    """Hole-free output drawn again with ``klt draw`` merges back to the
    source's merged layer: the XOR is empty on every hole-free layer."""
    source = tmp_path / "fixture.gds"
    build_fixture(source)
    report = polygons_report(str(source), layers=[POLY, METAL])
    shapes = [
        {"layer": [entry["layer"], entry["datatype"]], "polygon_um": polygon["hull_um"]}
        for entry in report["layers"]
        for polygon in entry["polygons"]
    ]
    assert len(shapes) == 5
    assert all(not p["holes_um"] for e in report["layers"] for p in e["polygons"])

    output = tmp_path / "redrawn.gds"
    draw(
        {
            "schema": REQUEST_SCHEMA,
            "params": {"dbu_um": report["dbu_um"], "shapes": shapes},
            "options": {"cell_name": "REDRAWN", "output": str(output)},
        }
    )

    for entry in report["layers"]:
        pair = (entry["layer"], entry["datatype"])
        source_region = _merged_region(str(source), "TOP", pair)
        assert (source_region ^ _merged_region(str(output), "REDRAWN", pair)).is_empty()


def test_gds_and_oas_copies_report_identical_polygons(tmp_path):
    gds, oas = tmp_path / "same.gds", tmp_path / "same.oas"
    build_fixture(gds)
    build_fixture(oas)

    assert polygons_report(str(gds))["layers"] == polygons_report(str(oas))["layers"]


def test_storage_order_does_not_change_the_report(tmp_path):
    forward, reverse = tmp_path / "forward.gds", tmp_path / "reverse.gds"
    build_fixture(forward)
    build_fixture(reverse, reverse=True)

    assert (
        polygons_report(str(forward))["layers"]
        == (polygons_report(str(reverse))["layers"])
    )


# --- Layer and cell selection -----------------------------------------------


def test_default_lists_only_layers_with_merged_geometry(fixture):
    report = polygons_report(fixture)

    assert [(e["layer"], e["datatype"]) for e in report["layers"]] == [POLY, METAL, VIA]
    assert all(e["polygon_count"] > 0 for e in report["layers"])


def test_known_but_empty_layer_is_reported_empty(fixture):
    report = polygons_report(fixture, layers=[VIA, LABEL])

    assert [(e["layer"], e["datatype"]) for e in report["layers"]] == [LABEL, VIA]
    empty = _layer(report, LABEL)
    assert empty["polygons"] == []
    assert empty["polygon_count"] == 0
    assert empty["vertex_count"] == 0
    assert empty["merged_area_um2"] == 0.0
    assert _layer(report, VIA)["polygon_count"] == 1


def test_carried_layer_outside_the_top_cell_hierarchy_is_empty(tmp_path):
    path = tmp_path / "two.gds"
    build_two_top_fixture(path)

    assert _layer(polygons_report(str(path), top="TOP1", layers=[OTHER]), OTHER) == {
        "layer": OTHER[0],
        "datatype": OTHER[1],
        "merged_area_um2": 0.0,
        "polygon_count": 0,
        "vertex_count": 0,
        "polygons": [],
    }
    assert _layer(polygons_report(str(path), top="TOP1"), SHARED)["polygon_count"] == 1
    assert polygons_report(str(path), top="TOP1")["top_cell"] == "TOP1"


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


def test_missing_file_raises(tmp_path):
    with pytest.raises(PolygonsError, match="file not found"):
        polygons_report(str(tmp_path / "missing.gds"))


# --- Caps ---------------------------------------------------------------------


def test_low_polygon_cap_truncates_without_changing_counts_or_area(fixture):
    full = _layer(polygons_report(fixture, layers=[POLY]), POLY)
    report = polygons_report(fixture, layers=[POLY], max_polygons=1)
    capped = _layer(report, POLY)

    assert report["truncated"] is True
    assert report["max_polygons"] == 1
    assert capped["polygons"] == full["polygons"][:1]
    for field in ("merged_area_um2", "polygon_count", "vertex_count"):
        assert capped[field] == full[field]


def test_low_vertex_cap_leaves_out_big_polygons_whole(fixture):
    full = _layer(polygons_report(fixture, layers=[METAL]), METAL)
    report = polygons_report(fixture, layers=[METAL], max_vertices=5)
    capped = _layer(report, METAL)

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
    entry = _layer(report, METAL)

    assert report["truncated"] is True
    assert [p["hull_um"][0] for p in entry["polygons"]] == [[0.0, 0.0], [2.0, 0.0]]
    assert entry["polygon_count"] == 9


def test_negative_caps_raise(fixture):
    with pytest.raises(PolygonsError, match=r"max_polygons must be >= 0 .* got -1"):
        polygons_report(fixture, max_polygons=-1)
    with pytest.raises(PolygonsError, match=r"max_vertices must be >= 0 .* got -5"):
        polygons_report(fixture, max_vertices=-5)


# --- --region validation ------------------------------------------------------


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
