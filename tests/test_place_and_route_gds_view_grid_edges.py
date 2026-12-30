"""Readback and diagnostics for library views on incompatible merge grids."""

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route_gds_merge
from klayout_tools.gen_compose_dbu_grid import common_dbu_ratio
from klayout_tools.place_and_route_gds_cells import off_grid_view_cells
from klayout_tools.place_and_route_min_area import _candidate_patch
from klayout_tools.place_and_route_via_tip_repair import _extend
from test_place_and_route_gds_view_rounding import (
    _CELL,
    _CHILD,
    _GATE,
    _M1,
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


_SLIVERS = {
    "triangle": kdb.Polygon([kdb.Point(4, 4), kdb.Point(5, 4), kdb.Point(5, 5)]),
    # These two keep a zero-area shape record on the LEF grid.
    "box": kdb.Box(4, 4, 5, 5),
    "path": kdb.Path([kdb.Point(4, 4), kdb.Point(40, 4)], 1),
}


@pytest.mark.parametrize("output_dbu, expected_status", [(0.00025, 0), (0.001, 1)])
@pytest.mark.parametrize("shape", sorted(_SLIVERS))
def test_library_geometry_that_collapses_on_the_lef_grid(
    tmp_path, monkeypatch, capsys, shape, output_dbu, expected_status
):
    report, views, message = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": output_dbu},
        child_polygon=_SLIVERS[shape],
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


def _flat(layout, layer):
    index = layout.find_layer(*layer)
    return kdb.Region(layout.cell("top").begin_shapes_rec(index)).merged()


def test_source_coordinate_past_the_output_grid_range_is_refused(
    tmp_path, monkeypatch, capsys
):
    # The LEF-grid copy rounds this edge down into range; the source does not.
    _, views, message = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 1e-7},
        dbu=0.0001,
        gate_right=2_147_484,
        die_size=220_000,
        expected_status=1,
    )

    assert str(views["gds"]) in message and _CELL in message
    assert "2147484" in message and "32-bit" in message
    assert list(tmp_path.rglob("*.gds")) == [views["gds"]]


def test_pin_marker_must_be_covered_by_the_written_conductor(
    tmp_path, monkeypatch, capsys
):
    # A 0.5 nm gap under the pin centre, which the LEF grid closes.
    report, _, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.00025},
        single_pin=True,
        m1_boxes=(kdb.Box(0, 0, 203, 400), kdb.Box(205, 0, 400, 400)),
    )

    assert report["def_net_names"] == {
        "single_pin_markers": 0,
        "unresolved_single_pin_nets": ["n2"],
    }
    merged = _read(report["gds_path"])
    # u1 sits at (2160, 10800) output dbu; nothing may cover its cell's gap.
    gap = kdb.Region(kdb.Box(2160 + 203, 10_800, 2160 + 205, 11_200))
    assert (_flat(merged, _M1) & gap).is_empty()


def test_pin_marker_keeps_its_lef_grid_size_on_the_fine_grid(
    tmp_path, monkeypatch, capsys
):
    report, _, _ = _from_def(
        tmp_path, monkeypatch, capsys, {"output_dbu_um": 0.00025}, single_pin=True
    )

    assert report["def_net_names"]["single_pin_markers"] == 1
    merged = _read(report["gds_path"])
    shapes = merged.cell("top").shapes(merged.find_layer(*_M1)).each()
    assert [8, 8] in [[s.bbox().width(), s.bbox().height()] for s in shapes]


def test_min_area_patches_attach_to_the_written_library_geometry(
    tmp_path, monkeypatch, capsys
):
    # 18.75 x 20 nm: under M2's area floor, with an edge at 58.75 nm that the
    # LEF grid would move to 59 nm and leave a patch 0.25 nm short of it.
    report, _, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.00025},
        m2_box=kdb.Box(160, 160, 235, 240),
    )

    assert report["min_area_repair"]["remaining"] == 0
    merged = _read(report["gds_path"])
    areas = [p.area() * merged.dbu**2 for p in _flat(merged, (20, 0)).each()]
    assert len(areas) >= 2 and min(areas) >= 0.000504


def test_every_repair_pass_sees_the_library_geometry_written(
    tmp_path, monkeypatch, capsys
):
    seen = {}

    def spy(name):
        real = getattr(place_and_route_gds_merge, name)

        def wrapped(*args, **kwargs):
            layout = kwargs["layout"]
            seen[name] = (layout.dbu, kwargs["lef_step"], _geometry(layout, _CELL))
            return real(*args, **kwargs)

        monkeypatch.setattr(place_and_route_gds_merge, name, wrapped)

    for name in (
        "stamp_single_pin_def_net_names",
        "repair_min_area",
        "trim_via_pads",
    ):
        spy(name)
    _, views, _ = _from_def(tmp_path, monkeypatch, capsys, {"output_dbu_um": 0.00025})

    source = _geometry(_read(views["gds"]), _CELL)
    assert len(seen) == 3
    for dbu, lef_step, geometry in seen.values():
        assert (dbu, lef_step, geometry) == (pytest.approx(0.00025), 4, source)


def test_library_cell_referencing_the_design_name_does_not_prune_the_design(
    tmp_path, monkeypatch, capsys
):
    report, _, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.00025},
        wrapped_root="top",
    )

    merged = _read(report["gds_path"])
    assert [cell.name for cell in merged.top_cells()] == ["top"]
    _assert_def_geometry(merged)


@pytest.mark.parametrize("lef_step, depth", [(1, 6), (4, 24)])
def test_min_area_patch_depth_is_an_even_number_of_lef_dbu(lef_step, depth):
    polygon = kdb.Polygon(kdb.Box(0, 0, 10 * lef_step, 10 * lef_step))
    patch = _candidate_patch(
        kdb,
        polygon=polygon,
        direction=(1, 0),
        shortfall_dbu2=50 * lef_step**2,
        min_width_dbu=lef_step,
        lef_step=lef_step,
    )

    assert patch.width() == depth


@pytest.mark.parametrize("lef_step", [1, 4])
def test_centred_extension_moves_by_whole_lef_dbu(lef_step):
    box = kdb.Box(0, 0, 18 * lef_step, 18 * lef_step)
    extended = _extend(kdb, box, False, 37 * lef_step, 0, lef_step)

    assert extended == kdb.Box(-9 * lef_step, 0, 28 * lef_step, 18 * lef_step)
