"""Readback and diagnostics for library views on incompatible merge grids."""

import klayout.db as kdb
import pytest

from klayout_tools.gen_compose_dbu import common_dbu_ratio
from klayout_tools.place_and_route_gds_cells import off_grid_view_cells
from test_place_and_route_gds_view_rounding import (
    _CELL,
    _CHILD,
    _GATE,
    _OFF_GRID_TOP,
    _assert_def_geometry,
    _from_def,
    _geometry,
    _read,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_off_grid_library_child_colliding_with_def_via_is_diagnosed(
    tmp_path, monkeypatch, capsys
):
    _, views, message = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.00025},
        child_name="VIA_VIA12",
        child_height=_OFF_GRID_TOP,
        expected_status=1,
    )

    assert _read(views["gds"]).cell("VIA_VIA12").bbox().top == _OFF_GRID_TOP
    assert "VIA_VIA12" in message and "DEF" in message
    assert str(views["gds"]) in message and "0.001 um" in message
    assert list(tmp_path.rglob("*.gds")) == [views["gds"]]


def test_near_integer_dbu_ratio_still_reports_moved_edges(
    tmp_path, monkeypatch, capsys
):
    # Every source coordinate divides by three. A ratio snapped to three
    # would therefore miss the motion of the far edge.
    report, views, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.001},
        dbu=0.0003333333,
        gate_right=6_000_000,
        coordinate_scale=3,
        die_size=7_000_000,
    )

    source, merged = _read(views["gds"]), _read(report["gds_path"])
    assert source.cell(_CELL).bbox().right * source.dbu == pytest.approx(
        5999.9994, abs=1e-8
    )
    assert merged.cell(_CELL).bbox().right * merged.dbu == pytest.approx(
        5999.999, abs=1e-8
    )
    assert report["gds_view_rounding"]["status"] == "rounded"
    (view,) = report["gds_view_rounding"]["views"]
    assert _CELL in view["cells"]
    assert view["preserving_output_dbu_um"] is None


@pytest.mark.parametrize("output_dbu, expected_status", [(0.00025, 0), (0.001, 1)])
def test_library_geometry_that_collapses_on_the_lef_grid(
    tmp_path, monkeypatch, capsys, output_dbu, expected_status
):
    triangle = kdb.Polygon([kdb.Point(4, 4), kdb.Point(5, 4), kdb.Point(5, 5)])
    report, views, message = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": output_dbu},
        child_polygon=triangle,
        expected_status=expected_status,
    )

    if expected_status:
        assert "GATEPIECE" in message and "0.001 um" in message
        assert "collapsed" in message and str(views["gds"]) in message
        assert list(tmp_path.rglob("*.gds")) == [views["gds"]]
    else:
        merged = _read(report["gds_path"])
        assert _geometry(merged, _CHILD) == _geometry(_read(views["gds"]), _CHILD)
        _assert_def_geometry(merged)
        assert report["gds_view_rounding"]["status"] == "exact"


def test_rounding_report_recommends_a_common_grid(tmp_path, monkeypatch, capsys):
    report, _, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.001},
        dbu=0.00015,
        gate_top=899,
    )
    (view,) = report["gds_view_rounding"]["views"]
    preserving = view["preserving_output_dbu_um"]
    assert preserving == pytest.approx(0.00005)

    replay = tmp_path / "preserved"
    replay.mkdir()
    report, views, _ = _from_def(
        replay,
        monkeypatch,
        capsys,
        {"output_dbu_um": preserving},
        dbu=0.00015,
        gate_top=899,
    )
    merged, source = _read(report["gds_path"]), _read(views["gds"])
    assert merged.dbu == pytest.approx(0.00005)
    gate = kdb.Region(merged.cell(_CELL).shapes(merged.find_layer(*_GATE)))
    assert gate.bbox().top * merged.dbu == pytest.approx(0.13485)
    assert _geometry(merged, _CELL) == _geometry(source, _CELL)
    _assert_def_geometry(merged)
    assert report["gds_view_rounding"]["status"] == "exact"


def test_a_grid_without_a_validated_ratio_checks_actual_geometry_values():
    layout = kdb.Layout()
    target_dbu = 0.001
    layout.dbu = target_dbu / (3 + 1e-12)
    assert common_dbu_ratio(layout.dbu, target_dbu) is None
    layer = layout.layer(*_GATE)
    origin = layout.create_cell("origin")
    origin.shapes(layer).insert(kdb.Text("A", kdb.Trans()))
    placed = layout.create_cell("placed")
    placed.insert(kdb.CellInstArray(origin.cell_index(), kdb.Trans(100, 0)))
    path = layout.create_cell("path")
    path.shapes(layer).insert(kdb.Path([kdb.Point(0, 0), kdb.Point(50, 0)], 4))
    polygon = layout.create_cell("polygon")
    polygon.shapes(layer).insert(kdb.Box(0, 0, 2, 3))

    assert {cell.name for cell in off_grid_view_cells(layout, target_dbu)} == {
        "path",
        "placed",
        "polygon",
    }
