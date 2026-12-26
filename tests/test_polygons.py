"""Tests for the ``polygons_report`` library function behind ``klt polygons``
(issue #11108): the report's shape, its area and ordering guarantees, and the
round trip back through ``klt draw``.

Fixtures and expected figures come from ``tests/helpers/polygons_fixture.py``.
``tests/test_polygons_limits.py`` covers ``--region``, layer and cell
selection, the caps and argument validation; ``tests/test_polygons_cli.py``
covers the CLI surface, the response schema and run-to-run determinism.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.polygons_fixture import (
    ARRAY_HULL,
    DBU,
    METAL,
    OVERLAP_HULL,
    POLY,
    RING_HOLE_UM,
    RING_HULL_UM,
    SLANT_HULL,
    SMALL_OVERLAP_HULL,
    VIA,
    area_dbu2,
    area_um2,
    build_fixture,
    build_overlap_fixture,
    build_ring_fixture,
    layer_entry,
    merged_region_of,
    signed_area2,
    stats_merged_area,
)
from klayout_tools import polygons as polygons_module
from klayout_tools.draw import REQUEST_SCHEMA, draw
from klayout_tools.polygons import (
    DEFAULT_MAX_POLYGONS,
    DEFAULT_MAX_VERTICES,
    PolygonsError,
    polygons_report,
)


@pytest.fixture
def fixture(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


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
    stats = stats_merged_area(fixture)
    report = polygons_report(fixture)

    assert set(stats) >= {(e["layer"], e["datatype"]) for e in report["layers"]}
    for entry in report["layers"]:
        pair = (entry["layer"], entry["datatype"])
        from_loops = sum(area_dbu2(polygon) for polygon in entry["polygons"])
        assert from_loops * DBU**2 == stats[pair]
        assert sum(area_um2(p) for p in entry["polygons"]) == pytest.approx(stats[pair])
        assert entry["merged_area_um2"] == stats[pair]


def test_ring_is_one_polygon_with_one_hole(tmp_path):
    path = tmp_path / "ring.gds"
    build_ring_fixture(path)

    entry = layer_entry(polygons_report(str(path)), VIA)

    assert entry["polygon_count"] == 1
    assert entry["vertex_count"] == 8
    assert entry["polygons"] == [{"hull_um": RING_HULL_UM, "holes_um": [RING_HOLE_UM]}]
    assert area_um2(entry["polygons"][0]) == pytest.approx(8.0)
    assert entry["merged_area_um2"] == 8.0


def test_two_overlapping_boxes_are_one_polygon(tmp_path):
    path = tmp_path / "overlap.gds"
    build_overlap_fixture(path)

    entry = layer_entry(polygons_report(str(path)), METAL)

    assert entry["polygon_count"] == 1
    assert entry["polygons"] == [{"hull_um": SMALL_OVERLAP_HULL, "holes_um": []}]
    assert area_um2(entry["polygons"][0]) == pytest.approx(1.75)
    assert entry["merged_area_um2"] == 1.75


def test_merge_is_what_makes_the_boxes_one_polygon(tmp_path, monkeypatch):
    """Negative control: without the merge step the two drawn boxes stay two
    polygons and the loop area no longer agrees with ``klt stats``, so the
    test above fails if ``merged()`` is ever dropped from the merge rule."""
    path = tmp_path / "overlap.gds"
    build_overlap_fixture(path)

    def unmerged(top_cell, layer_index):
        import klayout.db as kdb

        return kdb.Region(top_cell.begin_shapes_rec(layer_index))

    monkeypatch.setattr(polygons_module, "merged_region", unmerged)
    entry = layer_entry(polygons_report(str(path)), METAL)
    stats = stats_merged_area(str(path))
    from_loops = sum(area_um2(p) for p in entry["polygons"])

    assert entry["polygon_count"] == 2
    assert from_loops == pytest.approx(2.0)
    assert stats[METAL] == 1.75
    assert from_loops != stats[METAL]


def test_corner_touching_shapes_are_one_self_touching_polygon(fixture):
    """The documented rule: shapes sharing only a corner are one polygon
    whose hull visits the corner twice, and the area rule still holds."""
    entry = layer_entry(polygons_report(fixture), POLY)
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
    assert area_um2(corner) == pytest.approx(2.0)


def test_hierarchy_and_array_are_flattened_and_merged(fixture):
    report = polygons_report(fixture)
    metal = layer_entry(report, METAL)
    poly = layer_entry(report, POLY)
    hulls = [p["hull_um"] for p in poly["polygons"]]

    assert [p["hull_um"] for p in metal["polygons"]] == [OVERLAP_HULL, ARRAY_HULL]
    assert SLANT_HULL in hulls
    assert [[6.0, 0.0], [8.0, 2.0], [8.0, 0.0]] in hulls


def test_loops_start_at_the_smallest_vertex_and_run_fixed_directions(fixture):
    for entry in polygons_report(fixture)["layers"]:
        for polygon in entry["polygons"]:
            assert polygon["hull_um"][0] == min(polygon["hull_um"])
            assert signed_area2(polygon["hull_um"]) < 0
            assert len(polygon["hull_um"]) >= 3
            for hole in polygon["holes_um"]:
                assert hole[0] == min(hole)
                assert signed_area2(hole) > 0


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


@pytest.mark.parametrize("max_polygons", [DEFAULT_MAX_POLYGONS, 0])
def test_polygons_are_sorted_by_box(tmp_path, max_polygons):
    """The leftmost box comes first even when the rightmost box is lower."""
    path = tmp_path / "boxes.gds"
    layout = kdb.Layout()
    layout.dbu = DBU
    shapes = layout.create_cell("TOP").shapes(layout.layer(*METAL))
    shapes.insert(kdb.Box(5000, 0, 6000, 1000))
    shapes.insert(kdb.Box(0, 5000, 1000, 6000))
    layout.write(str(path))

    entry = layer_entry(polygons_report(str(path), max_polygons=max_polygons), METAL)

    assert [p["hull_um"][0] for p in entry["polygons"]] == [[0.0, 5.0], [5.0, 0.0]]
    assert entry["polygon_count"] == 2
    assert entry["vertex_count"] == 8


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
        source_region = merged_region_of(str(source), "TOP", pair)
        assert (
            source_region ^ merged_region_of(str(output), "REDRAWN", pair)
        ).is_empty()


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


def test_missing_file_raises(tmp_path):
    with pytest.raises(PolygonsError, match="file not found"):
        polygons_report(str(tmp_path / "missing.gds"))
