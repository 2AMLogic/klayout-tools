"""The common comparison grid of ``klt diff --flattened`` (issue #9953)."""

from fractions import Fraction
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._layout_diff_placement import GridPlacement, placed_polygon
from klayout_tools.cli import main
from klayout_tools.layout_diff import diff_report
from klayout_tools.layout_diff_flat import _comparison_grid


def _write(layout: kdb.Layout, path: Path) -> str:
    layout.write(str(path))
    return str(path)


def _on_grid(
    dbu: float, grid_um: float, box: tuple[int, int, int, int], label: tuple[int, int]
) -> kdb.Layout:
    """A ``box`` and a ``NET`` label at ``label``, both given in ``grid_um`` units.

    The same call at two units the grid divides a whole number of times
    draws the same micron geometry.
    """
    steps = round(dbu / grid_um)
    ly = kdb.Layout()
    ly.dbu = dbu
    top = ly.create_cell("TOP")
    top.shapes(ly.layer(34, 0)).insert(kdb.Box(*(c // steps for c in box)))
    top.shapes(ly.layer(34, 10)).insert(
        kdb.Text("NET", label[0] // steps, label[1] // steps)
    )
    return ly


@pytest.mark.parametrize(
    "dbu_a, dbu_b, expected",
    [
        (0.001, 0.001, (0.001, 1, 1)),
        (0.001, 0.0005, (0.0005, 2, 1)),
        (0.0005, 0.001, (0.0005, 1, 2)),
        (0.001, 0.0025, (0.0005, 2, 5)),
        (0.0025, 0.001, (0.0005, 5, 2)),
        (0.003, 0.007, (0.001, 3, 7)),
        (0.007, 0.003, (0.001, 7, 3)),
        # a GDS round trip leaves an ulp of float noise in some units
        (0.024999999999999998, 0.005, (0.005, 5, 1)),
        # a higher-precision unit can differ from a shorter one by many ulps
        (
            0.001000000000000004,
            0.0025,
            (4e-18, 250_000_000_000_001, 625_000_000_000_000),
        ),
    ],
)
def test_comparison_grid_is_the_decimal_gcd(
    dbu_a: float, dbu_b: float, expected: tuple[float, int, int]
) -> None:
    dbu_um, factor_a, factor_b = expected
    assert _comparison_grid(dbu_a, dbu_b) == (Fraction(str(dbu_um)), factor_a, factor_b)


@pytest.mark.parametrize("dbu", [0.0, -0.001, float("inf"), float("nan")])
def test_unit_that_is_no_positive_number_offers_no_grid(dbu: float) -> None:
    assert _comparison_grid(dbu, 0.001) is None
    assert _comparison_grid(dbu, dbu) is None


@pytest.mark.parametrize(
    "coordinate, factor, fits",
    [
        (2**30 - 1, 2, True),  # scaled: 2**31 - 2
        (2**30, 2, False),  # scaled: 2**31
        (-(2**30), 2, True),  # scaled: -2**31
        (-(2**30) - 1, 2, False),  # scaled: -2**31 - 2
        (2**30, 1, True),
    ],
)
def test_scaled_extrema_must_fit_the_signed_32_bit_range(
    coordinate: int, factor: int, fits: bool
) -> None:
    layout = kdb.Layout()
    shapes = layout.create_cell("TOP").shapes(layout.layer(1, 0))
    shape = shapes.insert(kdb.Box(0, 0, coordinate, 10))
    result = placed_polygon(shape, GridPlacement(), factor)
    assert result is not None
    polygon, bounds = result
    assert bounds == (
        min(0, coordinate * factor),
        0,
        max(0, coordinate * factor),
        10 * factor,
    )
    assert (polygon is not None) is fits


@pytest.mark.parametrize("dbu_a, dbu_b", [(0.003, 0.007), (0.007, 0.003)])
def test_units_whose_ratio_has_no_decimal_form_still_share_a_grid(
    tmp_path: Path, dbu_a: float, dbu_b: float
) -> None:
    """7/3 does not terminate, yet 0.003 and 0.007 um meet exactly at 0.001 um."""
    box, label = (0, 0, 2100, 1050), (210, 105)
    a, b = (
        _write(_on_grid(dbu_a, 0.001, box, label), tmp_path / "a.gds"),
        _write(_on_grid(dbu_b, 0.001, box, label), tmp_path / "b.gds"),
    )
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is True
    assert report["comparison_dbu_um"] == 0.001
    assert report["xor_skip_reason"] is None
    assert report["layers"][0]["xor_polygon_count"] == 0
    assert report["bbox"]["equal"] is True
    assert report["labels"]["equal"] is True
    assert main(["diff", "--flattened", a, b]) == 0

    moved = _write(
        _on_grid(dbu_b, 0.001, (21, 0, 2121, 1050), label), tmp_path / "m.gds"
    )
    report = diff_report(a, moved, top="TOP", flattened=True)
    assert report["equivalent"] is False
    assert main(["diff", "--flattened", a, moved]) == 3
    (layer,) = report["layers"]
    # the box moves 0.021 um: two 0.021 x 1.05 um strips
    assert layer["xor_area_um2"] == pytest.approx(0.0441)
    assert layer["xor_area_um2"] == pytest.approx(layer["xor_area_dbu2"] * 0.001**2)


def test_unit_read_back_with_float_noise_keeps_its_grid(tmp_path: Path) -> None:
    """An ulp of GDS round-trip noise in a unit must not split the grid."""
    box, label = (0, 0, 25000, 1000), (250, 2500)
    a, b = (
        _write(_on_grid(0.025, 0.005, box, label), tmp_path / "a.gds"),
        _write(_on_grid(0.005, 0.005, box, label), tmp_path / "b.gds"),
    )
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is True
    assert report["comparison_dbu_um"] == 0.005
    assert report["xor_skip_reason"] is None


@pytest.mark.parametrize("reverse", [False, True])
def test_overlapping_polygons_are_merged_on_the_common_grid(
    tmp_path: Path, reverse: bool
) -> None:
    def overlapping(dbu: float, step: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        shapes = layout.create_cell("TOP").shapes(layout.layer(34, 0))
        shapes.insert(kdb.Box(0, 0, step, 2 * step))
        shapes.insert(
            kdb.Polygon(
                [kdb.Point(x * step, y * step) for x, y in [(0, 0), (4, 0), (4, 2)]]
            )
        )
        return layout

    a = _write(overlapping(0.001, 5), tmp_path / "a.gds")
    b = _write(overlapping(0.0025, 2), tmp_path / "b.gds")
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    (layer,) = report["layers"]
    assert layer["xor_polygon_count"] == 0
    assert layer["xor_area_dbu2"] == 0
    assert report["equivalent"] is True
    assert main(["diff", "--flattened", a, b]) == 0


@pytest.mark.parametrize("width_a, xor_area", [(5, 0), (9, 200)])
@pytest.mark.parametrize("reverse", [False, True])
def test_path_width_is_preserved_on_the_common_grid(
    tmp_path: Path, width_a: int, xor_area: int, reverse: bool
) -> None:
    def flush_path(dbu: float, length: int, width: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        layout.create_cell("TOP").shapes(layout.layer(1, 0)).insert(
            kdb.Path([kdb.Point(0, 0), kdb.Point(length, 0)], width, 0, 0)
        )
        return layout

    a = _write(flush_path(0.001, 50, width_a), tmp_path / "a.gds")
    b = _write(flush_path(0.0025, 20, 2 if width_a == 5 else 4), tmp_path / "b.gds")
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    (layer,) = report["layers"]
    assert layer["xor_area_dbu2"] == xor_area
    assert layer["xor_area_um2"] == pytest.approx(xor_area * 0.0005**2)
    assert layer["xor_polygon_count"] == (2 if xor_area else 0)
    assert report["bbox"]["equal"] is (xor_area == 0)
    assert main(["diff", "--flattened", a, b]) == (3 if xor_area else 0)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_instance_placement_of_shapes_and_labels_rounds_on_the_common_grid(
    tmp_path: Path, reverse: bool, nested: bool
) -> None:
    def placed(dbu: float, step: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell("TOP")
        child = layout.create_cell("CHILD")
        child.shapes(layout.layer(1, 0)).insert(kdb.Box(step, step, 3 * step, 3 * step))
        child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", step, step))
        placed_cell = child
        if nested:
            placed_cell = layout.create_cell("PARENT")
            placed_cell.insert(
                kdb.CellInstArray(child.cell_index(), kdb.Trans(step, -step))
            )
        top.insert(
            kdb.CellInstArray(
                placed_cell.cell_index(), kdb.ICplxTrans(0.5, 0, False, 0, 0)
            )
        )
        return layout

    a = _write(placed(0.001, 5), tmp_path / "a.gds")
    b = _write(placed(0.0025, 2), tmp_path / "b.gds")
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["labels"]["equal"] is True
    assert report["bbox"]["equal"] is True
    assert report["a"]["bbox_um"] == report["b"]["bbox_um"]
    assert report["a"]["bbox_um"]["left"] == (0.005 if nested else 0.0025)
    assert report["a"]["bbox_um"]["right"] == (0.010 if nested else 0.0075)
    assert report["layers"][0]["xor_polygon_count"] == 0
    assert main(["diff", "--flattened", a, b]) == 0


@pytest.mark.parametrize("reverse", [False, True])
def test_magnified_outlines_snap_consistently_at_half_grid(
    tmp_path: Path, reverse: bool
) -> None:
    def placed(dbu: float, step: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell("TOP")
        child = layout.create_cell("CHILD")
        child.shapes(layout.layer(1, 0)).insert(kdb.Box(step, 0, 5 * step, 4 * step))
        child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", step, 0))
        child.shapes(layout.layer(2, 0)).insert(
            kdb.Path([kdb.Point(-5 * step, 0), kdb.Point(-step, 0)], 2 * step, 0, 0)
        )
        top.insert(
            kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(1.15, 0, False, 0, 0))
        )
        return layout

    a = _write(placed(0.001, 5), tmp_path / "a.gds")
    b = _write(placed(0.0025, 2), tmp_path / "b.gds")
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["bbox"]["equal"] is True
    assert report["a"]["bbox_um"]["left"] == -0.029
    assert report["b"]["bbox_um"]["right"] == 0.029
    assert report["labels"]["equal"] is True
    assert [layer["xor_polygon_count"] for layer in report["layers"]] == [0, 0]
    assert [layer["xor_area_dbu2"] for layer in report["layers"]] == [0, 0]
    assert main(["diff", "--flattened", a, b]) == 0


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("overflow", [False, True])
def test_placed_labels_keep_subgrid_positions(
    tmp_path: Path, reverse: bool, overflow: bool
) -> None:
    def placed(dbu: float, x: int, far: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell("TOP")
        child = layout.create_cell("CHILD")
        child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", x, 0))
        top.insert(
            kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(0.125, 0, False, 0, 0))
        )
        if overflow:
            top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, far, round(0.01 / dbu)))
        return layout

    a = _write(placed(0.001, 1, 2_000_000_000), tmp_path / "a.gds")
    b = _write(placed(0.0025, 0, 800_000_000), tmp_path / "b.gds")
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] == (
        "boolean_coordinate_range" if overflow else None
    )
    assert report["labels"]["equal"] is False
    (layer,) = report["labels"]["layers"]
    positions = (0.0, 0.000125) if reverse else (0.000125, 0.0)
    for side, x in zip(("a", "b"), positions, strict=True):
        assert layer[f"only_in_{side}"] == [{"text": "NET", "x": x, "y": 0.0}]
    assert main(["diff", "--flattened", a, b]) == 3


def test_nested_mirrored_array_matches_explicit_geometry(tmp_path: Path) -> None:
    hierarchical = kdb.Layout()
    hierarchical.dbu = 0.001
    top = hierarchical.create_cell("TOP")
    parent = hierarchical.create_cell("PARENT")
    child = hierarchical.create_cell("CHILD")
    child.shapes(hierarchical.layer(1, 0)).insert(kdb.Box(0, 0, 5, 5))
    child.shapes(hierarchical.layer(1, 10)).insert(kdb.Text("NET", 5, 5))
    parent.insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.Trans(kdb.Trans.R90, 5, -5),
            kdb.Vector(10, 0),
            kdb.Vector(0, 0),
            2,
            1,
        )
    )
    top.insert(
        kdb.CellInstArray(parent.cell_index(), kdb.ICplxTrans(0.5, 90, True, 20, 5))
    )

    flat = kdb.Layout()
    flat.dbu = 0.0025
    flat_top = flat.create_cell("TOP")
    for y in (2, 4):
        flat_top.shapes(flat.layer(1, 0)).insert(kdb.Box(7, y, 8, y + 1))
        flat_top.shapes(flat.layer(1, 10)).insert(kdb.Text("NET", 8, y))
    a = _write(hierarchical, tmp_path / "nested.gds")
    b = _write(flat, tmp_path / "flat.gds")
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["a"]["label_count"] == report["b"]["label_count"] == 2
    assert report["labels"]["equal"] is True
    assert report["bbox"]["equal"] is True
    assert report["layers"][0]["xor_polygon_count"] == 0
    assert main(["diff", "--flattened", a, b]) == 0


def test_rotated_labels_match_at_the_same_unsnapped_position(tmp_path: Path) -> None:
    def rotated(dbu: float, x: int, y: int, angle: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell("TOP")
        child = layout.create_cell("CHILD")
        child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", x, y))
        top.insert(
            kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(1, angle, False, 0, 0))
        )
        return layout

    # Both anchors lie 5 nm from the origin in the same diagonal direction.
    a = _write(rotated(0.001, 5, 0, 45), tmp_path / "a.gds")
    b = _write(rotated(0.0025, 0, 2, 315), tmp_path / "b.gds")
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["labels"]["equal"] is True
    assert main(["diff", "--flattened", a, b]) == 0


def test_distinct_unit_survives_gds_round_trip(tmp_path: Path) -> None:
    def square(dbu: float, width: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        layout.create_cell("TOP").shapes(layout.layer(34, 0)).insert(
            kdb.Box(0, 0, width, width)
        )
        return layout

    unit = 0.001000000000004
    a = _write(square(unit, 5), tmp_path / "a.gds")
    b = _write(square(0.0025, 2), tmp_path / "b.gds")
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["a"]["dbu_um"] == unit
    assert report["comparison_dbu_um"] == 4e-15
    assert report["bbox"]["equal"] is False
    assert report["xor_skip_reason"] == "boolean_coordinate_range"
    assert report["layers"][0]["xor_polygon_count"] is None
    assert main(["diff", "--flattened", a, b]) == 3


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("draw_box", [False, True])
def test_labels_one_grid_unit_apart_remain_distinct(
    tmp_path: Path, reverse: bool, draw_box: bool
) -> None:
    def labeled(dbu: float, x: int) -> kdb.Layout:
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell("TOP")
        top.shapes(layout.layer(34, 10)).insert(kdb.Text("NET", x, 0))
        if draw_box:
            top.shapes(layout.layer(34, 0)).insert(kdb.Box(0, 0, 10, 10))
        return layout

    a = _write(labeled(0.00100000099999, 1_000_000), tmp_path / "a.gds")
    b = _write(labeled(0.00099999999999, 1_000_001), tmp_path / "b.gds")
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["comparison_dbu_um"] == 1e-14
    assert report["xor_skip_reason"] == (
        "boolean_coordinate_range" if draw_box else None
    )
    assert report["labels"]["equal"] is False
    (labels,) = report["labels"]["layers"]
    assert labels["only_in_a_count"] == labels["only_in_b_count"] == 1
    # JSON's floats display the same x even though the exact positions differ.
    assert (
        labels["only_in_a"]
        == labels["only_in_b"]
        == [{"text": "NET", "x": 1000.00099999, "y": 0.0}]
    )
    assert main(["diff", "--flattened", a, b]) == 3


@pytest.mark.parametrize("far_in", ["a", "b", "both"])
def test_resampled_extents_beyond_32_bits_skip_the_xor(
    tmp_path: Path, far_in: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """4e9 grid units cannot be resampled into a signed 32-bit coordinate."""
    far, near = (0, 0, 4_000_000_000, 1000), (0, 0, 1000, 1000)
    label = (10, 2000)
    a = _write(
        _on_grid(0.001, 0.0005, far if far_in in ("a", "both") else near, label),
        tmp_path / "a.gds",
    )
    b = _write(
        _on_grid(0.0025, 0.0005, far if far_in in ("b", "both") else near, label),
        tmp_path / "b.gds",
    )
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["equivalent"] is False
    assert report["dbu_equal"] is False
    assert report["comparison_dbu_um"] == 0.0005
    assert report["xor_skip_reason"] == "boolean_coordinate_range"
    (layer,) = report["layers"]
    assert (
        layer["xor_polygon_count"],
        layer["xor_area_dbu2"],
        layer["xor_area_um2"],
    ) == (None, None, None)
    assert report["bbox"]["equal"] is (far_in == "both")
    assert report["labels"]["equal"] is True
    assert main(["diff", "--flattened", a, b]) == 3
    assert "xor skipped (boolean_coordinate_range)" in capsys.readouterr().out

    moved = _write(_on_grid(0.0025, 0.0005, near, (20, 2000)), tmp_path / "m.gds")
    report = diff_report(a, moved, top="TOP", flattened=True)
    (labels,) = report["labels"]["layers"]  # still exact micrometres
    assert labels["only_in_a"] == [{"text": "NET", "x": 0.005, "y": 1.0}]
    assert labels["only_in_b"] == [{"text": "NET", "x": 0.01, "y": 1.0}]


def test_large_extents_that_fit_are_still_resampled(tmp_path: Path) -> None:
    """2e9 grid units fit the signed 32-bit range, so the XOR is taken there."""
    box, label = (0, 0, 2_000_000_000, 1000), (10, 2000)
    a = _write(_on_grid(0.001, 0.0005, box, label), tmp_path / "a.gds")
    b = _write(_on_grid(0.0025, 0.0005, box, label), tmp_path / "b.gds")
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    assert report["equivalent"] is True
    assert report["layers"][0]["xor_polygon_count"] == 0
    assert report["bbox"]["equal"] is True
    assert main(["diff", "--flattened", a, b]) == 0
