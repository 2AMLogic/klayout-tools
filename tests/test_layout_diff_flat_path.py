"""A path outline must not depend on how its layout drew it (issue #9953)."""

from fractions import Fraction
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._layout_diff_placement import (
    Bounds,
    GridPlacement,
    _rotation,
    placed_polygon,
)
from klayout_tools.cli import main
from klayout_tools.layout_diff import diff_report

#: ``(dbu, spine, width, displacement, magnification)`` of one instanced path.
Drawing = tuple[float, list[tuple[int, int]], int, tuple[int, int], float]


def _instanced_path(drawing: Drawing) -> kdb.Layout:
    """``TOP`` places a ``CHILD`` that holds one flush-ended path on layer 1/0."""
    dbu, spine, width, displacement, magnification = drawing
    layout = kdb.Layout()
    layout.dbu = dbu
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(
        kdb.Path([kdb.Point(*point) for point in spine], width, 0, 0)
    )
    layout.create_cell("TOP").insert(
        kdb.CellInstArray(
            child.cell_index(),
            kdb.ICplxTrans(magnification, 0, False, *displacement),
        )
    )
    return layout


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "a, b",
    [
        pytest.param(
            # Both placed centerlines run from (0, 0) to (32.5, 78) nm and are
            # 6.5 nm wide. B starts its child path 50 nm from the child's origin
            # on each axis; the magnification takes that to 65 nm, which the
            # instance displacement cancels exactly.
            (0.001, [(0, 0), (25, 60)], 5, (0, 0), 1.3),
            (0.0025, [(20, 20), (30, 44)], 2, (-26, -26), 1.3),
            id="child-origin-translated",
        ),
        pytest.param(
            # The same placed path with the magnification folded into B's
            # coordinates: 0.5 nm units, (0, 0) to (65, 156), 13 wide.
            (0.001, [(0, 0), (25, 60)], 5, (0, 0), 1.3),
            (0.0005, [(0, 0), (65, 156)], 13, (0, 0), 1.0),
            id="magnification-folded-into-the-coordinates",
        ),
    ],
)
def test_equal_placed_diagonal_paths_agree_however_they_were_drawn(
    tmp_path: Path, reverse: bool, a: Drawing, b: Drawing
) -> None:
    first, second = str(tmp_path / "a.gds"), str(tmp_path / "b.gds")
    _instanced_path(a).write(first)
    _instanced_path(b).write(second)
    if reverse:
        first, second = second, first
    report = diff_report(first, second, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    assert report["bbox"]["equal"] is True
    (layer,) = report["layers"]
    assert layer["xor_polygon_count"] == 0
    assert layer["xor_area_dbu2"] == 0
    assert report["equivalent"] is True
    assert main(["diff", "--flattened", first, second]) == 0


def _placement(
    scale: Fraction, angle: int, mirror: bool, dx: Fraction, dy: Fraction
) -> GridPlacement:
    cosine, sine = _rotation(Fraction(angle))
    return GridPlacement(scale * cosine, scale * sine, mirror, dx, dy, scale)


def _placed(
    spine: list[tuple[int, int]],
    width: int,
    factor: int,
    placement: GridPlacement,
) -> tuple[Bounds, list[tuple[int, int]]]:
    layout = kdb.Layout()
    shapes = layout.create_cell("TOP").shapes(layout.layer(1, 0))
    shape = shapes.insert(kdb.Path([kdb.Point(*p) for p in spine], width, 0, 0))
    result = placed_polygon(shape, placement, factor)
    assert result is not None
    polygon, bounds = result
    assert polygon is not None and bounds is not None
    return bounds, sorted((p.x, p.y) for p in polygon.each_point_hull())


def test_a_half_grid_vertex_of_a_diagonal_path_snaps_alike_in_any_frame() -> None:
    """The lowest placed vertex is at exactly -2.5 grid units in both frames."""
    scale = Fraction(13, 10)
    # 1 nm units: 2 grid units each, and the child's origin is the placed origin
    near = _placed([(0, 0), (25, 60)], 5, 2, _placement(scale, 0, False, 0, 0))
    # 2.5 nm units: 5 grid units each, 50 nm (100 grid units) off the child's
    # origin; the displacement takes the 1.3 x 100 = 130 grid units back
    far = _placed([(20, 20), (30, 44)], 2, 5, _placement(scale, 0, False, -130, -130))
    assert near == far
    assert near[0][1] == -3  # -2.5 rounds half away from zero


@pytest.mark.parametrize(
    "spine, width, factor, scale, angle, mirror, disp, expected",
    [
        # Grid coordinates x in [-12, 0], y in [40, 64]. Rotated by 270 degrees,
        # x' = 4.5 + 1.3 y, so the left edge is exactly 56.5, a tie that 13/10
        # in doubles puts on either side.
        pytest.param(
            [(-6, 26), (0, 26)],
            12,
            2,
            Fraction(13, 10),
            270,
            False,
            (Fraction(9, 2), Fraction(-4)),
            (57, -4, 88, 12),
            id="thirteen-tenths",
        ),
        # Grid coordinates x in [0, 20], y in [-260, -150]. Mirrored and turned
        # by 180 degrees: x' = -1.5 - x/3 spans -8.17 to exactly -1.5, and
        # y' = -11.5 + y/3 spans -98.17 to exactly -61.5.
        pytest.param(
            [(2, -30), (2, -52)],
            4,
            5,
            Fraction(1, 3),
            180,
            True,
            (Fraction(-3, 2), Fraction(-23, 2)),
            (-8, -98, -2, -62),
            id="one-third-mirrored",
        ),
    ],
)
def test_axis_aligned_path_on_a_half_grid_tie_snaps_as_the_exact_value_does(
    spine: list[tuple[int, int]],
    width: int,
    factor: int,
    scale: Fraction,
    angle: int,
    mirror: bool,
    disp: tuple[Fraction, Fraction],
    expected: Bounds,
) -> None:
    """Placement preserves exact half-grid ties for flat-ended paths."""
    bounds, _ = _placed(spine, width, factor, _placement(scale, angle, mirror, *disp))
    assert bounds == expected


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("cap", ["flush", "round", "square"])
def test_standard_gds_caps_use_half_the_resampled_width(
    tmp_path: Path, reverse: bool, cap: str
) -> None:
    files = []
    for name, dbu, length, width in (("a", 0.001, 100, 5), ("b", 0.0025, 40, 2)):
        file = tmp_path / (f"{name}.gds.gz" if name == "a" else f"{name}.gds")
        layout = kdb.Layout()
        layout.dbu = dbu
        extension = 0 if cap == "flush" else width // 2
        path = kdb.Path(
            [kdb.Point(0, 0), kdb.Point(length, 0)],
            width,
            extension,
            extension,
            cap == "round",
        )
        layout.create_cell("TOP").shapes(layout.layer(1, 0)).insert(path)
        layout.write(str(file))
        files.append(str(file))

    if reverse:
        files.reverse()
    report = diff_report(*files, flattened=True)
    assert report["bbox"]["equal"] is True
    assert report["layers"][0]["xor_area_dbu2"] == 0
    assert main(["diff", "--flattened", *files]) == 0


def test_explicit_gds_extension_can_equal_the_rounded_standard_extension(
    tmp_path: Path,
) -> None:
    first, second = tmp_path / "a.gds", tmp_path / "b.gds"
    a = kdb.Layout()
    a.dbu = 0.001
    shapes = a.create_cell("TOP").shapes(a.layer(1, 0))
    shapes.insert(kdb.Path([kdb.Point(0, 0), kdb.Point(100, 0)], 5, 2, 3))
    a.write(str(first))
    # KLayout writes a standard cap when both extensions equal width // 2.
    # Set the explicit ENDEXTN record to 2 DBU without changing its PATHTYPE.
    data = first.read_bytes()
    record = bytes.fromhex("0008310300000003")
    assert data.count(record) == 1
    first.write_bytes(data.replace(record, bytes.fromhex("0008310300000002")))

    b = kdb.Layout()
    b.dbu = 0.0005
    b.create_cell("TOP").shapes(b.layer(1, 0)).insert(kdb.Box(-4, -5, 204, 5))
    b.write(str(second))
    report = diff_report(str(first), str(second), flattened=True)
    assert report["bbox"]["equal"] is True
    assert report["layers"][0]["xor_area_dbu2"] == 0


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("other_shape", ["box", "path", "bent"])
def test_path_snapping_preserves_a_real_half_grid_difference(
    tmp_path: Path, reverse: bool, other_shape: str
) -> None:
    first, second = str(tmp_path / "a.gds"), str(tmp_path / "b.gds")
    almost = 1.249999999
    spine = [(5, 10), (25, 10)]
    if other_shape == "bent":
        spine.append((25, 30))
    _instanced_path((0.001, spine, 10, (0, 0), almost)).write(first)
    b = _instanced_path(
        (
            0.0025,
            [(2, 4), (10, 4)],
            4,
            (0, 0),
            1.25 if other_shape == "path" else almost,
        )
    )
    expected_area = 148 if other_shape == "path" else 0
    if other_shape != "path":
        shapes = b.cell("CHILD").shapes(b.layer(1, 0))
        shapes.clear()
        if other_shape == "box":
            shapes.insert(kdb.Box(2, 2, 10, 6))
        else:
            hull = [(2, 2), (12, 2), (12, 12), (8, 12), (8, 6), (2, 6)]
            shapes.insert(kdb.Polygon([kdb.Point(x, y) for x, y in hull]))
    b.write(second)

    if reverse:
        first, second = second, first
    report = diff_report(first, second, flattened=True)
    assert report["bbox"]["equal"] is (expected_area == 0)
    assert report["layers"][0]["xor_area_dbu2"] == expected_area
    assert main(["diff", "--flattened", first, second]) == (3 if expected_area else 0)
