"""Refining the merged GDS to a finer dbu multiplies every stored value, and
KLayout wraps a result past its signed 32-bit range without an error. The
merge refuses instead, before anything is scaled (issue #11211)."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.place_and_route_gds_merge import _refine_dbu
from test_place_and_route_output_dbu import (
    _METAL1,
    PlaceAndRouteError,
    _build_gf180mcu_from_def_env,
    _from_def_report,
    _invoke_from_def,
    _read,
)


def _move_route_to(def_path: Path, x: int) -> None:
    """Drop the via at ``x`` DEF units, inside a die widened to hold it."""
    text = def_path.read_text(encoding="utf-8")
    text = text.replace("( 0 0 ) ( 9200 5440 )", "( -6100000 0 ) ( 6100000 5440 )")
    text = text.replace("( 1000 1000 ) Via1_HH", f"( {x} 1000 ) Via1_HH")
    def_path.write_text(text, encoding="utf-8")


def _via_x_um(gds_path: str) -> float:
    layout = _read(gds_path)
    (via,) = [
        inst
        for inst in layout.cell("top").each_inst()
        if inst.cell.name.startswith("VIA_")
    ]
    return via.trans.disp.x * layout.dbu


@pytest.mark.parametrize("x", [6000000, -6000000])
def test_from_def_refuses_a_refinement_that_overflows_a_coordinate(
    tmp_path, monkeypatch, capsys, x
):
    def_path = _build_gf180mcu_from_def_env(tmp_path, monkeypatch)
    _move_route_to(def_path, x)

    assert _invoke_from_def(tmp_path, def_path, "wrap", output_dbu_um=0.000001) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err[captured.err.rindex("\n{") + 1 :])["error"]
    assert error["command"] == "place-and-route"
    assert "instance of cell 'VIA_Via1_HH' in cell 'top'" in error["message"]
    assert f"coordinate ({x}, 1000) dbu" in error["message"]
    assert "signed 32-bit limit" in error["message"]
    assert not (tmp_path / "wrap" / "top_from_def.gds").exists()


def test_from_def_keeps_a_far_via_in_place_when_the_refinement_fits(
    tmp_path, monkeypatch, capsys
):
    """The control: a factor of 500 puts this via at 2e9, still in range."""
    def_path = _build_gf180mcu_from_def_env(tmp_path, monkeypatch)
    _move_route_to(def_path, 4000000)

    report = _from_def_report(
        capsys, tmp_path, def_path, "fits", output_dbu_um=0.000001
    )

    assert report["gds_dbu_um"] == pytest.approx(0.000001)
    assert _via_x_um(report["gds_path"]) == pytest.approx(2000.0)


def test_refinement_measures_each_cells_own_coordinates():
    """The child's far-off box sits under an opposite displacement: the top
    cell's extent and the displacement both fit, but scaling the child would
    still wrap it."""
    layout = kdb.Layout()
    layout.dbu = 0.0005
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    box = kdb.Box(1_500_000_000, 0, 1_500_000_010, 10)
    child.shapes(layout.layer(*_METAL1)).insert(box)
    offset = kdb.Trans(kdb.Vector(-1_000_000_000, 0))
    top.insert(kdb.CellInstArray(child.cell_index(), offset))

    with pytest.raises(
        PlaceAndRouteError,
        match=r"layer 34/0 in cell 'child' carries coordinate \(1500000000, 0\)",
    ):
        _refine_dbu(layout, top, 2, 0.0005)

    assert layout.dbu == pytest.approx(0.0005)
    assert child.bbox() == box


def test_refinement_keeps_one_master_per_name_across_orientations():
    """A row-flipped master stays one cell (issue #12081): a split into
    ``<name>$VAR<n>`` copies breaks the DEF <-> GDS correspondence."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    layer = layout.layer(*_METAL1)
    child.shapes(layer).insert(kdb.Path([kdb.Point(0, 0), kdb.Point(50, 0)], 18, 3, 5))
    child.shapes(layer).insert(kdb.Text("A", kdb.Trans(kdb.Vector(7, 9)), 11, 0))
    for trans in (kdb.Trans(100, 200), kdb.Trans(kdb.Trans.M0, 100, 800)):
        top.insert(kdb.CellInstArray(child.cell_index(), trans))

    _refine_dbu(layout, top, 4, 0.001)

    assert layout.dbu == pytest.approx(0.00025)
    assert sorted(cell.name for cell in layout.each_cell()) == ["child", "top"]
    assert sorted(str(inst.trans) for inst in top.each_inst()) == sorted(
        str(trans)
        for trans in (kdb.Trans(400, 800), kdb.Trans(kdb.Trans.M0, 400, 3200))
    )
    path, text = sorted(child.shapes(layer).each(), key=lambda shape: shape.is_text())
    assert (path.path.width, path.path.bgn_ext, path.path.end_ext) == (72, 12, 20)
    assert (text.text.x, text.text.y, text.text.size) == (28, 36, 44)


@pytest.mark.parametrize(
    "shape,what",
    [
        (
            kdb.Text("A", kdb.Trans(), 1_500_000_000, 0),
            "a text size",
        ),
        (
            kdb.Path([kdb.Point(0, 0), kdb.Point(0, 0)], 1_500_000_000),
            "a path width or extension",
        ),
    ],
)
def test_refinement_measures_stored_values_no_outline_bounds(shape, what):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    top.shapes(layout.layer(*_METAL1)).insert(shape)

    with pytest.raises(PlaceAndRouteError, match=rf"{what} on layer 34/0 in cell"):
        _refine_dbu(layout, top, 2, 0.001)

    assert layout.dbu == pytest.approx(0.001)


def test_refinement_measures_path_points_outside_the_drawn_outline():
    """A negative end extension puts the stored endpoint past everything the
    path draws: the outline fits under the factor, the endpoint does not."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    points = [kdb.Point(536_870_000, 0), kdb.Point(536_872_000, 0)]
    child.shapes(layout.layer(*_METAL1)).insert(kdb.Path(points, 10, 0, -1200))
    offset = kdb.Trans(kdb.Vector(-536_870_000, 0))
    top.insert(kdb.CellInstArray(child.cell_index(), offset))
    box = child.bbox()
    assert box.right == 536_870_800  # x4 still fits; the endpoint's does not

    with pytest.raises(
        PlaceAndRouteError,
        match=r"a path point on layer 34/0 in cell 'child' carries coordinate "
        r"\(536872000, 0\)",
    ):
        _refine_dbu(layout, top, 4, 0.001)

    assert layout.dbu == pytest.approx(0.001)
    assert child.bbox() == box


# The widest source span a x4 refinement keeps within 2**31 - 1 dbu.
_MAX_X4_SPAN = 536_870_911


def _wide_shape(kind: str, axis: str, span: int):
    """A shape ``span`` dbu long on ``axis``, centred so that each of its
    coordinates is well inside the range a x4 refinement admits."""
    low = -268_435_456
    high = low + span

    def point(along: int, across: int) -> kdb.Point:
        return kdb.Point(along, across) if axis == "x" else kdb.Point(across, along)

    if kind == "path":
        return kdb.Path([point(low, 0), point(high, 0)], 100)
    if kind == "box":
        return kdb.Box(point(low, 0), point(high, 1000))
    outline = [(low, 0), (0, 0), (high, 20_000), (high, 40_000), (0, 100_000)]
    return kdb.Polygon([point(*xy) for xy in outline])


def _layout_with_child(shape):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    child = layout.create_cell("child")
    child.shapes(layout.layer(*_METAL1)).insert(shape)
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    return layout, top, child


def _refined_readback(layout, top, path: Path) -> tuple[kdb.Box, int]:
    """Refine x4, write, and return the bbox and area KLayout reads back."""
    _refine_dbu(layout, top, 4, 0.001)
    layout.write(str(path))
    written = _read(str(path))
    layer = written.layer(*_METAL1)
    region = kdb.Region(written.cell("top").begin_shapes_rec(layer))
    return written.cell("top").bbox_per_layer(layer), region.area()


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("kind", ["polygon", "box", "path"])
def test_refinement_keeps_a_shape_at_the_widest_span_that_fits(tmp_path, kind, axis):
    layout, top, child = _layout_with_child(_wide_shape(kind, axis, _MAX_X4_SPAN))
    source = child.bbox()

    box, area = _refined_readback(layout, top, tmp_path / "fits.gds")

    assert box == source * 4
    assert area > 0


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("kind", ["polygon", "box", "path"])
def test_refinement_refuses_a_shape_too_wide_to_read_back(kind, axis):
    """Every coordinate fits, but the scaled width does not: KLayout reads
    such a polygon back as empty."""
    layout, top, child = _layout_with_child(_wide_shape(kind, axis, _MAX_X4_SPAN + 1))
    source = child.bbox()

    with pytest.raises(
        PlaceAndRouteError, match=r"a shape on layer 34/0 in cell 'child' spans "
    ):
        _refine_dbu(layout, top, 4, 0.001)

    assert layout.dbu == pytest.approx(0.001)
    assert child.bbox() == source


def test_refinement_measures_a_centerline_longer_than_its_outline():
    """Negative end extensions leave the drawn outline within the span limit
    while the stored centerline is not."""
    points = [kdb.Point(-268_435_456, 0), kdb.Point(268_435_456, 0)]
    layout, top, child = _layout_with_child(kdb.Path(points, 10, -1200, -1200))
    assert child.bbox().width() < _MAX_X4_SPAN

    with pytest.raises(PlaceAndRouteError, match=r"a path centerline on layer 34/0"):
        _refine_dbu(layout, top, 4, 0.001)


def test_refinement_admits_the_most_negative_coordinate(tmp_path):
    """-536_870_912 x 4 is exactly -2**31, which a stored value can hold."""
    layout, top, child = _layout_with_child(
        kdb.Box(-536_870_912, 0, -536_869_912, 1000)
    )

    box, area = _refined_readback(layout, top, tmp_path / "edge.gds")

    assert box == kdb.Box(-(2**31), 0, -(2**31) + 4000, 4000)
    assert area == 4000 * 4000


@pytest.mark.parametrize(
    ("left", "right"),
    [(-536_870_913, -536_869_913), (536_869_912, 536_870_912)],
)
def test_refinement_refuses_the_first_coordinate_past_either_bound(left, right):
    layout, top, _child = _layout_with_child(kdb.Box(left, 0, right, 1000))

    with pytest.raises(PlaceAndRouteError, match="signed 32-bit limit"):
        _refine_dbu(layout, top, 4, 0.001)

    assert layout.dbu == pytest.approx(0.001)
