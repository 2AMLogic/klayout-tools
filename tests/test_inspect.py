"""Tests for the ``inspect_report`` library function behind ``klt inspect``
(issue #9529).

Fixtures come from ``tests/helpers/inspect_fixture.py``; every expected
coordinate below is hand-computed from the numbers stated there with the
GDSII transform order (reflect about x, rotate, magnify, translate).
``tests/test_inspect_gdsii.py`` pins the same transforms against the bytes
KLayout writes, and ``tests/test_inspect_cli.py`` covers the CLI surface.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.inspect_fixture import (
    DBU,
    METAL,
    OTHER,
    build_fixture,
    build_two_top_fixture,
)
from klayout_tools.stream_inspect import DEFAULT_MAX_ITEMS, InspectError, inspect_report

_ARRAY_GRID = {
    "columns": 2,
    "column_pitch_um": [0.0, 5.0],
    "rows": 3,
    "row_pitch_um": [3.0, 0.0],
}


@pytest.fixture
def fixture(tmp_path) -> str:
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    return str(path)


def _um(*dbu_values: float) -> list[float]:
    """Database-unit coordinates as the micrometres the report carries."""
    return [value * DBU for value in dbu_values]


def _bbox(left: float, bottom: float, right: float, top: float) -> dict[str, float]:
    return dict(
        zip(
            ("left", "bottom", "right", "top"),
            _um(left, bottom, right, top),
            strict=True,
        )
    )


def _shape_key(shape: dict) -> tuple:
    box = shape["bbox_um"]
    return (
        shape["layer"],
        shape["datatype"],
        box["left"],
        box["bottom"],
        box["right"],
        box["top"],
    )


def _label_key(label: dict) -> tuple:
    return (label["text"], label["x_um"], label["y_um"])


def _placement(cell, x, y, *, angle=0.0, reflect_x=False, magnification=1.0, **extra):
    return {
        "cell": cell,
        "origin_um": _um(x, y),
        "magnification": magnification,
        "angle": angle,
        "reflect_x": reflect_x,
        "mirror_y": reflect_x and angle == 180.0,
        **extra,
    }


def _own_shapes() -> list[tuple]:
    return [
        (METAL[0], METAL[1], *_um(0, 0, 5000, 5000)),
        (METAL[0], METAL[1], *_um(1000, 5750, 4000, 6250)),
        (OTHER[0], OTHER[1], *_um(0, 0, 10000, 10000)),
    ]


def test_default_reports_all_three_arrays_of_the_top_cell(fixture):
    report = inspect_report(fixture)

    assert report["schema_version"] == 1
    assert report["file"] == fixture
    assert report["cell"] == "TOP"
    assert report["flattened"] is False
    assert report["dbu_um"] == DBU
    assert report["layers"] is None
    assert report["window_um"] is None
    assert report["max_items"] == DEFAULT_MAX_ITEMS
    assert report["truncated"] is False
    assert (report["shape_count"], report["label_count"], report["instance_count"]) == (
        3,
        2,
        6,
    )
    assert [_shape_key(shape) for shape in report["shapes"]] == _own_shapes()
    assert report["shapes"][0] == {
        "layer": METAL[0],
        "datatype": METAL[1],
        "bbox_um": _bbox(0, 0, 5000, 5000),
    }
    assert report["labels"] == [
        {
            "layer": 11,
            "datatype": 0,
            "text": "GND",
            "x_um": 3000 * DBU,
            "y_um": 8000 * DBU,
        },
        {
            "layer": 11,
            "datatype": 0,
            "text": "VDD",
            "x_um": 2000 * DBU,
            "y_um": 2000 * DBU,
        },
    ]


def test_own_instances_report_each_record_with_its_gdsii_transform(fixture):
    instances = inspect_report(fixture, labels=False, shapes=False)["instances"]

    assert [entry["cell"] for entry in instances] == [
        "EMPTY",
        "LEAF",
        "LEAF",
        "MAGCHILD",
        "MID",
        "MIRY",
    ]
    empty, leaf, array, mag_child, mid, mir_y = instances
    assert empty == _placement("EMPTY", 60000, 0)
    assert leaf == _placement("LEAF", 10000, 0, angle=90.0, reflect_x=True)
    assert array == _placement("LEAF", 30000, 0, **_ARRAY_GRID)
    assert mag_child == _placement(
        "MAGCHILD", 20000, 0, angle=90.0, reflect_x=True, magnification=2.0
    )
    assert mid == _placement("MID", 50000, 0)
    assert mir_y == _placement("MIRY", 0, 20000, angle=180.0, reflect_x=True)


def test_flattened_reports_the_whole_subtree_in_the_top_cell_frame(fixture):
    report = inspect_report(fixture, flattened=True)

    assert report["flattened"] is True
    assert (report["shape_count"], report["label_count"], report["instance_count"]) == (
        14,
        10,
        12,
    )
    assert [_shape_key(shape) for shape in report["shapes"]] == [
        (10, 0, *_um(-1000, 20000, 0, 22000)),
        (10, 0, *_um(0, 0, 5000, 5000)),
        (10, 0, *_um(1000, 5750, 4000, 6250)),
        (10, 0, *_um(10000, 0, 12000, 1000)),
        (10, 0, *_um(20000, 0, 24000, 2000)),
        (10, 0, *_um(30000, 0, 31000, 2000)),
        (10, 0, *_um(30000, 5000, 31000, 7000)),
        (10, 0, *_um(33000, 0, 34000, 2000)),
        (10, 0, *_um(33000, 5000, 34000, 7000)),
        (10, 0, *_um(36000, 0, 37000, 2000)),
        (10, 0, *_um(36000, 5000, 37000, 7000)),
        (10, 0, *_um(49000, 3000, 50000, 5000)),
        (10, 0, *_um(50000, 0, 51000, 1000)),
        (12, 0, *_um(0, 0, 10000, 10000)),
    ]
    assert [_label_key(label) for label in report["labels"]] == [
        ("GND", *_um(3000, 8000)),
        ("P", *_um(10100, 100)),
        ("P", *_um(30100, 100)),
        ("P", *_um(30100, 5100)),
        ("P", *_um(33100, 100)),
        ("P", *_um(33100, 5100)),
        ("P", *_um(36100, 100)),
        ("P", *_um(36100, 5100)),
        ("P", *_um(49900, 3100)),
        ("VDD", *_um(2000, 2000)),
    ]
    assert report["instances"] == [
        _placement("EMPTY", 60000, 0),
        _placement("LEAF", 10000, 0, angle=90.0, reflect_x=True),
        _placement("LEAF", 30000, 0),
        _placement("LEAF", 30000, 5000),
        _placement("LEAF", 33000, 0),
        _placement("LEAF", 33000, 5000),
        _placement("LEAF", 36000, 0),
        _placement("LEAF", 36000, 5000),
        _placement("LEAF", 50000, 3000, angle=180.0, reflect_x=True),
        _placement("MAGCHILD", 20000, 0, angle=90.0, reflect_x=True, magnification=2.0),
        _placement("MID", 50000, 0),
        _placement("MIRY", 0, 20000, angle=180.0, reflect_x=True),
    ]


def test_flattened_shapes_agree_with_klayouts_recursive_shape_iterator(fixture):
    """The per-instance walk must land every shape where KLayout's own
    hierarchy iterator -- the idiom ``klt layers --flattened`` uses -- does."""
    layout = kdb.Layout()
    layout.read(fixture)
    top = layout.cell("TOP")
    expected = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        it = top.begin_shapes_rec(layer_index)
        while not it.at_end():
            shape = it.shape()
            if not shape.is_text():
                box = shape.bbox().transformed(it.trans())
                expected.append(
                    (
                        info.layer,
                        info.datatype,
                        box.left * DBU,
                        box.bottom * DBU,
                        box.right * DBU,
                        box.top * DBU,
                    )
                )
            it.next()

    shapes = inspect_report(fixture, flattened=True, labels=False, instances=False)
    assert [_shape_key(shape) for shape in shapes["shapes"]] == sorted(expected)


def test_rotated_instance_reports_the_rotated_outline_not_the_rotated_box(tmp_path):
    """A 45 degree turn of the triangle (0,0)-(1000,0)-(500,1000) dbu puts its
    vertices at (0,0), (707.1, 707.1) and (-353.6, 1060.7), so its true box is
    (-354, 0)-(707, 1061) -- where the rotated *bounding box* would span
    (-707, 0)-(707, 1414)."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    tri = layout.create_cell("TRI")
    layer = layout.layer(13, 0)
    tri.shapes(layer).insert(
        kdb.Polygon([kdb.Point(0, 0), kdb.Point(1000, 0), kdb.Point(500, 1000)])
    )
    top.insert(
        kdb.CellInstArray(
            tri.cell_index(), kdb.ICplxTrans(1.0, 45.0, False, kdb.Vector(70000, 0))
        )
    )
    path = tmp_path / "rotated.gds"
    layout.write(str(path))

    report = inspect_report(str(path), flattened=True)
    assert report["shapes"] == [
        {
            "layer": 13,
            "datatype": 0,
            "bbox_um": _bbox(70000 - 354, 0, 70000 + 707, 1061),
        }
    ]
    assert report["instances"] == [_placement("TRI", 70000, 0, angle=45.0)]


def test_cell_describes_any_cell_in_its_own_frame(fixture):
    own = inspect_report(fixture, cell="MID", labels=False, instances=False)
    assert own["cell"] == "MID"
    assert [_shape_key(shape) for shape in own["shapes"]] == [
        (10, 0, *_um(0, 0, 1000, 1000))
    ]

    flat = inspect_report(fixture, cell="MID", flattened=True, labels=False)
    assert flat["cell"] == "MID"
    assert [_shape_key(shape) for shape in flat["shapes"]] == [
        (10, 0, *_um(-1000, 3000, 0, 5000)),
        (10, 0, *_um(0, 0, 1000, 1000)),
    ]
    assert flat["instances"] == [
        _placement("LEAF", 0, 3000, angle=180.0, reflect_x=True)
    ]


def test_layer_filter_keeps_shapes_and_labels_but_never_instances(fixture):
    report = inspect_report(fixture, layers=[(11, 0), (12, 0), (12, 0)])

    assert report["layers"] == [[11, 0], [12, 0]]
    assert report["shape_count"] == 1
    assert report["shapes"][0]["layer"] == 12
    assert report["label_count"] == 2
    assert report["instance_count"] == 6


def test_layer_absent_from_the_stream_errors_but_an_undrawn_layer_is_empty(fixture):
    with pytest.raises(InspectError, match=r"layer 68/99 not found"):
        inspect_report(fixture, layers=[(68, 99)])

    report = inspect_report(
        fixture, layers=[OTHER], cell="MID", labels=False, instances=False
    )
    assert (report["shape_count"], report["shapes"]) == (0, [])


def test_window_keeps_records_whose_box_touches_it(fixture):
    report = inspect_report(fixture, window_um=(0.0, 0.0, 5.0, 5.0))

    assert report["window_um"] == [0.0, 0.0, 5.0, 5.0]
    assert [_shape_key(shape) for shape in report["shapes"]] == [
        (10, 0, *_um(0, 0, 5000, 5000)),
        (12, 0, *_um(0, 0, 10000, 10000)),
    ]
    assert [_label_key(label) for label in report["labels"]] == [
        ("VDD", *_um(2000, 2000))
    ]
    assert (report["instance_count"], report["instances"]) == (0, [])


def test_window_crops_instances_by_the_placed_child_box(fixture):
    report = inspect_report(
        fixture, window_um=(9.0, -1.0, 21.0, 3.0), shapes=False, labels=False
    )

    assert report["instances"] == [
        _placement("LEAF", 10000, 0, angle=90.0, reflect_x=True),
        _placement("MAGCHILD", 20000, 0, angle=90.0, reflect_x=True, magnification=2.0),
    ]


def test_window_edge_contact_counts_as_touching(fixture):
    """LEAF's placed box ends at (12, 1) um; a window starting exactly there
    keeps it, and nothing else does."""
    report = inspect_report(
        fixture, window_um=(12.0, 1.0, 12.5, 1.5), flattened=True, labels=False
    )

    assert [_shape_key(shape) for shape in report["shapes"]] == [
        (10, 0, *_um(10000, 0, 12000, 1000))
    ]
    assert report["instances"] == [
        _placement("LEAF", 10000, 0, angle=90.0, reflect_x=True)
    ]


def test_window_in_flattened_mode_crops_a_nested_label(fixture):
    report = inspect_report(
        fixture,
        window_um=(49.0, 3.0, 49.95, 4.0),
        flattened=True,
        shapes=False,
        instances=False,
    )

    assert [_label_key(label) for label in report["labels"]] == [
        ("P", *_um(49900, 3100))
    ]


@pytest.mark.parametrize(
    "window",
    [
        (5.0, 0.0, 0.0, 5.0),
        (0.0, 5.0, 5.0, 0.0),
        (0.0, 0.0, 5.0),
        5,
        "0,0,5,5",
        (0.0, 0.0, float("nan"), 5.0),
        (0.0, 0.0, float("inf"), 5.0),
    ],
)
def test_degenerate_or_malformed_window_errors(fixture, window):
    with pytest.raises(InspectError, match="--window"):
        inspect_report(fixture, window_um=window)


def test_window_narrower_than_one_database_unit_errors(fixture):
    with pytest.raises(InspectError, match="zero width"):
        inspect_report(fixture, window_um=(0.0, 0.0, 0.0004, 5.0))


def test_output_order_does_not_depend_on_storage_order(tmp_path):
    forward, reverse = tmp_path / "forward.gds", tmp_path / "reverse.gds"
    build_fixture(forward)
    build_fixture(reverse, reverse=True)

    assert inspect_report(str(reverse), flattened=True) == {
        **inspect_report(str(forward), flattened=True),
        "file": str(reverse),
    }


def test_gds_and_oas_inputs_report_the_same_records(tmp_path):
    gds, oas = tmp_path / "fixture.gds", tmp_path / "fixture.oas"
    build_fixture(gds)
    build_fixture(oas)

    for flattened in (False, True):
        assert inspect_report(str(oas), flattened=flattened) == {
            **inspect_report(str(gds), flattened=flattened),
            "file": str(oas),
        }


def test_max_items_bounds_each_array_and_flags_truncation(fixture):
    report = inspect_report(fixture, max_items=2)

    assert (report["max_items"], report["truncated"]) == (2, True)
    assert (report["shape_count"], report["label_count"], report["instance_count"]) == (
        3,
        2,
        6,
    )
    assert [len(report[kind]) for kind in ("shapes", "labels", "instances")] == [
        2,
        2,
        2,
    ]
    assert [entry["cell"] for entry in report["instances"]] == ["EMPTY", "LEAF"]
    assert [shape["bbox_um"]["right"] for shape in report["shapes"]] == _um(5000, 4000)

    uncapped = inspect_report(fixture, max_items=0)
    assert (uncapped["max_items"], uncapped["truncated"]) == (0, False)
    assert len(uncapped["instances"]) == 6

    shapes_only = inspect_report(fixture, max_items=1, labels=False, instances=False)
    assert shapes_only["truncated"] is True
    assert "label_count" not in shapes_only
    assert "instances" not in shapes_only

    with pytest.raises(InspectError, match="max_items must be >= 0"):
        inspect_report(fixture, max_items=-1)


@pytest.mark.parametrize("max_items", [2, 5, 13])
def test_capped_arrays_hold_the_smallest_entries_of_a_deeper_walk(tmp_path, max_items):
    """A cap below, around and above the point where a capped collector
    sorts and cuts its list mid-walk."""
    path = tmp_path / "fixture.gds"
    build_fixture(path)
    every = inspect_report(str(path), flattened=True)
    capped = inspect_report(str(path), flattened=True, max_items=max_items)

    for kind in ("shapes", "labels", "instances"):
        assert capped[kind] == every[kind][:max_items]
    assert capped["truncated"] is True


def test_top_selects_one_of_several_top_cells(tmp_path):
    path = tmp_path / "two.gds"
    build_two_top_fixture(path)

    with pytest.raises(InspectError, match="has 2 top cells"):
        inspect_report(str(path))
    report = inspect_report(str(path), top="TOP2", labels=False, instances=False)
    assert (report["cell"], report["shape_count"]) == ("TOP2", 1)
    with pytest.raises(InspectError, match="cell 'NOPE' not found"):
        inspect_report(str(path), top="NOPE")
    with pytest.raises(InspectError, match="exactly one of top and cell"):
        inspect_report(str(path), top="TOP1", cell="TOP2")


def test_cell_without_records_reports_empty_arrays(fixture):
    report = inspect_report(fixture, cell="EMPTY", flattened=True)

    assert (report["shape_count"], report["label_count"], report["instance_count"]) == (
        0,
        0,
        0,
    )
    assert report["shapes"] == report["labels"] == report["instances"] == []


def test_stream_without_cells_errors(tmp_path):
    path = tmp_path / "empty.gds"
    kdb.Layout().write(str(path))

    with pytest.raises(InspectError, match="has no top cell"):
        inspect_report(str(path))


def test_unknown_cell_missing_file_and_no_selected_kind_error(fixture, tmp_path):
    with pytest.raises(InspectError, match="cell 'NOPE' not found"):
        inspect_report(fixture, cell="NOPE")
    with pytest.raises(InspectError, match="file not found"):
        inspect_report(str(tmp_path / "missing.gds"))
    with pytest.raises(InspectError, match="no record kind"):
        inspect_report(fixture, shapes=False, labels=False, instances=False)


def test_malformed_layers_entries_error(fixture):
    with pytest.raises(InspectError, match="layers entries"):
        inspect_report(fixture, layers=[(68,)])  # type: ignore[list-item]
    with pytest.raises(InspectError, match="layers entries"):
        inspect_report(fixture, layers=[(-1, 0)])  # type: ignore[list-item]
