"""Equivalent instance placements agree in ``klt diff --flattened`` (issue #9953).

KLayout reads a GDS rotation of 30 degrees back as 29.999999999999993, so two
layouts that split the same placement differently across cells carry different
float noise. Composing that noise exactly moves a vertex that sits on a
half-grid boundary to the other side of its rounding. Displacements composed
through different rotated frames carry the noise of every ``cos`` and ``sin``
they pass, so equivalent chains must still agree once they are nested.
"""

import math
from fractions import Fraction
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._layout_diff_placement import _rotation, _settle
from klayout_tools.cli import main
from klayout_tools.layout_diff import diff_report

#: ``(magnification, angle in degrees[, dx in nm, dy in nm])``. The displacement
#: is in the parent's frame, as KLayout stores it.
Placement = tuple[float, ...]


def _chain(dbu: float, edge: int, placements: list[Placement]) -> kdb.Layout:
    """``TOP`` down to ``CHILD``, one instance per placement.

    ``CHILD`` has a layer 1/0 box from ``edge`` to ``5 * edge`` and a ``NET``
    label at ``(edge, 0)``; ``edge`` is 5 nm in ``dbu`` units, so the box
    spans 5 to 25 nm. The placements are listed outermost first.
    """
    layout = kdb.Layout()
    layout.dbu = dbu
    cells = [layout.create_cell("TOP")]
    cells += [layout.create_cell(f"LEVEL{n}") for n in range(len(placements) - 1)]
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(edge, edge, 5 * edge, 5 * edge))
    child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", edge, 0))
    cells.append(child)
    unit_nm = dbu * 1000
    for parent, below, placement in zip(cells[:-1], cells[1:], placements, strict=True):
        mag, angle, dx_nm, dy_nm = (*placement, 0, 0)[:4]
        parent.insert(
            kdb.CellInstArray(
                below.cell_index(),
                kdb.ICplxTrans(
                    mag, angle, False, round(dx_nm / unit_nm), round(dy_nm / unit_nm)
                ),
            )
        )
    return layout


def _pair(
    tmp_path: Path, reverse: bool, a: list[Placement], b: list[Placement]
) -> tuple[str, str]:
    """GDS files for ``a`` at 1 nm and ``b`` at 2.5 nm per unit, in either order."""
    first, second = str(tmp_path / "a.gds"), str(tmp_path / "b.gds")
    _chain(0.001, 5, a).write(first)
    _chain(0.0025, 2, b).write(second)
    return (second, first) if reverse else (first, second)


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "single, split",
    [
        pytest.param([(1.25, 0)], [(1, -30), (1.25, 30)], id="rotations-cancel"),
        pytest.param([(1, 30)], [(1, 15), (1, 15)], id="angles-add-up"),
        pytest.param([(1.25, 45)], [(1, 22.5), (1.25, 22.5)], id="diagonal-halves"),
        pytest.param(
            [(1.25, 0)], [(1, 20), (1, -50), (1.25, 30)], id="three-levels-cancel"
        ),
        pytest.param(
            [(1.25, 0)],
            [(3.75, 0), (0.3333333333333333, 0)],
            id="magnifications-cancel",
        ),
        pytest.param(
            [(1.25, 0)], [(1.5, 0), (0.8333333333333334, 0)], id="magnification-split"
        ),
        # Three 100 nm displacements 120 degrees apart close on the origin, and
        # the rotations total 360. Each is taken in a differently rotated
        # frame, so every cos and sin leaves its own noise in the sum.
        pytest.param(
            [(1.25, 0)],
            [(1, 40), (1, 120, 100, 0), (1, 120, 100, 0), (1.25, 80, 100, 0)],
            id="displacement-triangle-40",
        ),
        pytest.param(
            [(1.25, 0)],
            [(1, 7.5), (1, 120, 100, 0), (1, 120, 100, 0), (1.25, 112.5, 100, 0)],
            id="displacement-triangle-7.5",
        ),
        pytest.param(
            [(1.25, 0)],
            [(1, 25.7), (1, 120, 100, 0), (1, 120, 100, 0), (1.25, 94.3, 100, 0)],
            id="displacement-triangle-25.7",
        ),
    ],
)
def test_equivalent_placements_snap_and_compare_alike(
    tmp_path: Path, reverse: bool, single: list[Placement], split: list[Placement]
) -> None:
    """The box edge lands on a half-grid boundary: 5 nm x 1.25 is 12.5 grid units."""
    a, b = _pair(tmp_path, reverse, single, split)
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["xor_skip_reason"] is None
    assert [layer["xor_polygon_count"] for layer in report["layers"]] == [0]
    assert report["bbox"]["equal"] is True
    assert report["labels"]["equal"] is True
    assert report["equivalent"] is True
    assert main(["diff", "--flattened", a, b]) == 0


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "single, other",
    [
        pytest.param(
            [(1.25, 30)], [(1.25, 30.001)], id="angle-differs-by-a-millidegree"
        ),
        pytest.param([(1, 30)], [(1, 29.9999999999)], id="angle-near-exact-half-sine"),
        pytest.param([(1.25, 0)], [(1.250001, 0)], id="magnification-differs-by-1e-6"),
    ],
)
def test_placements_that_really_differ_stay_distinct(
    tmp_path: Path, reverse: bool, single: list[Placement], other: list[Placement]
) -> None:
    a, b = _pair(tmp_path, reverse, single, other)
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["labels"]["equal"] is False
    assert report["equivalent"] is False
    assert main(["diff", "--flattened", a, b]) == 3


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("smaller", [1.249999999998, math.nextafter(1.25, 0.0)])
def test_distinct_magnifications_snap_to_different_boxes(
    tmp_path: Path, reverse: bool, smaller: float
) -> None:
    a, b = _pair(tmp_path, reverse, [(1.25, 0)], [(smaller, 0)])
    report = diff_report(a, b, top="TOP", flattened=True)
    # On the 0.5 nm grid the two 50 x 50 boxes overlap in a 49 x 49 square.
    (layer,) = report["layers"]
    assert layer["xor_area_dbu2"] == 198
    assert layer["xor_area_um2"] == pytest.approx(0.0000495)
    small, large = (report["a"], report["b"]) if reverse else (report["b"], report["a"])
    assert small["bbox_um"]["left"] == small["bbox_um"]["bottom"] == 0.006
    assert large["bbox_um"]["left"] == large["bbox_um"]["bottom"] == 0.0065
    assert report["labels"]["equal"] is False
    assert main(["diff", "--flattened", a, b]) == 3


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("wrap", [10, 17.5, 33.3, 77])
def test_nested_rotated_and_translated_labels_agree(
    tmp_path: Path, reverse: bool, wrap: float
) -> None:
    """The 30/330 degree anchors of the next test still meet under any rotation.

    The 5 nm label lands at (4.33, 2.5) nm either way: 330 degrees reflects the
    vertical projection and the 5 nm translation moves it back. Wrapping both
    layouts in the same rotation keeps them the same point, but each carries
    the noise of its own sums of rotated terms.
    """
    a, b = _pair(tmp_path, reverse, [(1, wrap), (1, 30)], [(1, wrap), (1, 330, 0, 5)])
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["a"]["label_count"] == report["b"]["label_count"] == 1
    assert report["labels"]["equal"] is True


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("overflow", [False, True])
@pytest.mark.parametrize(
    "angle_a, angle_b, offset",
    [(30, 330, (0, 1)), (60, 120, (1, 0)), (240, 300, (-1, 0))],
)
def test_rotated_and_translated_labels_share_an_anchor(
    tmp_path: Path,
    reverse: bool,
    overflow: bool,
    angle_a: int,
    angle_b: int,
    offset: tuple[int, int],
) -> None:
    def write(name: str, dbu: float, step: int, angle: int, dx: int, dy: int) -> str:
        layout = kdb.Layout()
        layout.dbu = dbu
        top = layout.create_cell("TOP")
        child = layout.create_cell("CHILD")
        child.shapes(layout.layer(1, 10)).insert(kdb.Text("NET", step, 0))
        top.insert(
            kdb.CellInstArray(
                child.cell_index(),
                kdb.ICplxTrans(1, angle, False, dx * step, dy * step),
            )
        )
        if overflow:
            top.shapes(layout.layer(1, 0)).insert(
                kdb.Box(0, 0, 200_000_000 * step, step)
            )
        path = str(tmp_path / name)
        layout.write(path)
        return path

    # The reflected component of the 10 nm anchor is exactly half its length.
    a = write("a.gds", 0.001, 10, angle_a, 0, 0)
    b = write("b.gds", 0.0025, 4, angle_b, *offset)
    if reverse:
        a, b = b, a
    report = diff_report(a, b, top="TOP", flattened=True)
    assert report["a"]["label_count"] == report["b"]["label_count"] == 1
    assert report["labels"]["equal"] is True
    assert report["xor_skip_reason"] == (
        "boolean_coordinate_range" if overflow else None
    )
    assert report["equivalent"] is (not overflow)
    assert main(["diff", "--flattened", a, b]) == (3 if overflow else 0)


def test_rotation_coefficients_are_exact_where_the_value_is_rational() -> None:
    cos30, sin30 = _rotation(Fraction(30))
    assert sin30 == Fraction(1, 2)
    assert abs(cos30 * cos30 - Fraction(3, 4)) < Fraction(1, 10**39)
    assert _rotation(Fraction(60))[0] == Fraction(1, 2)
    assert _rotation(Fraction(330))[1] == Fraction(-1, 2)
    cosine, sine = _rotation(Fraction(45))
    assert cosine == sine
    assert _rotation(Fraction(90)) == (0, 1)
    assert _rotation(Fraction(360)) == (1, 0)


@pytest.mark.parametrize("degrees", ["1", "7.5", "25.7", "44.999", "89.9", "123.4567"])
def test_rotation_coefficients_hold_forty_decimal_places(degrees: str) -> None:
    angle = Fraction(degrees)
    cosine, sine = _rotation(angle)
    assert abs(cosine * cosine + sine * sine - 1) < Fraction(1, 10**39)
    # The coefficients of the next quadrant are these, rotated: no second trig call.
    assert _rotation(angle + 90) == (-sine, cosine)
    assert _rotation(angle + 180) == (-cosine, -sine)
    assert _rotation(angle - 90) == (sine, -cosine)


def test_settling_removes_composition_noise_but_not_a_float_step_of_the_angle() -> None:
    """The quantum sits between ~1e-30 of composed noise and ~1e-16 of a real step."""
    half = Fraction(25, 2)
    assert _settle(half + Fraction(1, 10**30)) == half
    assert _settle(half - Fraction(1, 10**30)) == half
    assert _settle(half + Fraction(1, 10**16)) != half
    assert _settle(7) == 7
