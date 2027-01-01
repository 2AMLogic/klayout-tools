"""Readback checks for colliding private macro definitions in the DEF/GDS merge."""

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_merge_only import run_merge_from_def
from test_place_and_route_def_drcfill import _write_cell_gds
from test_place_and_route_from_def import _run_cli_json
from test_place_and_route_macro_gds_dedup import (
    _M1,
    _MASTER,
    _macro_env,
    _merge_placed_macros,
    _placed_macro_inputs,
    _reopen,
)

kdb = pytest.importorskip("klayout.db")

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _write_corner_view(tmp_path, name, width, dbu):
    """The master draws a box itself when its private corner cell is empty."""
    source = kdb.Layout()
    source.dbu = dbu
    master = source.create_cell(name)
    corner = source.create_cell("corner")
    layer = source.layer(*_M1)
    if width is None:
        master.shapes(layer).insert(kdb.Box(100, 100, 200, 200))
    else:
        corner.shapes(layer).insert(kdb.Box(0, 0, width, 40))
    master.insert(kdb.CellInstArray(corner.cell_index(), kdb.Trans(10, 10)))
    source.write(str(tmp_path / f"{name}.gds"))


@pytest.mark.parametrize("reverse", [False, True], ids=["empty-first", "drawn-first"])
def test_empty_and_drawn_private_leaves_keep_their_own_geometry(
    tmp_path, monkeypatch, capsys, reverse
):
    _write_corner_view(tmp_path, "WRAP", None, 0.001)
    _write_corner_view(tmp_path, "TILE", 60, 0.001)
    merged = _merge_placed_macros(
        tmp_path, monkeypatch, capsys, ["WRAP", "TILE"], reverse=reverse
    )

    (empty,) = (inst.cell for inst in merged.cell("WRAP").each_inst())
    (drawn,) = (inst.cell for inst in merged.cell("TILE").each_inst())
    assert empty.is_empty() and not empty.is_ghost_cell()
    assert drawn.shapes(merged.layer(*_M1)).size() == 1
    assert {empty.name, drawn.name} == {"corner", "corner$1"}

    for master, box in [
        ("WRAP", kdb.DBox(0.1, 0.1, 0.2, 0.2)),
        ("TILE", kdb.DBox(0.01, 0.01, 0.07, 0.05)),
    ]:
        metal = kdb.Region(merged.cell(master).begin_shapes_rec(merged.layer(*_M1)))
        assert (metal ^ kdb.Region(box.to_itype(merged.dbu))).is_empty()


def test_fine_grid_restores_empty_leaf_when_its_resolved_name_changes(
    tmp_path, monkeypatch, capsys
):
    # A and B share a rounded definition on the LEF grid. On the finer output
    # grid they need separate definitions, shifting the suffixes for C and D.
    widths = {"A": 80, "B": 81, "C": None, "D": 120}
    for name, width in widths.items():
        _write_corner_view(tmp_path, name, width, 0.00025)

    merged = _merge_placed_macros(tmp_path, monkeypatch, capsys, widths)
    assert merged.dbu == pytest.approx(0.00025)
    for name, width in widths.items():
        (corner,) = (inst.cell for inst in merged.cell(name).each_inst())
        if width is None:
            assert corner.is_empty() and not corner.is_ghost_cell()
        else:
            assert corner.bbox() == kdb.Box(0, 0, width, 40)


@pytest.mark.parametrize("ghost_owner", ["testcell", "TILE"])
def test_generated_empty_leaf_name_cannot_fill_an_undefined_reference(
    tmp_path, monkeypatch, ghost_owner
):
    _write_corner_view(tmp_path, "WRAP", None, 0.001)
    tile = tmp_path / "TILE.gds"
    _write_cell_gds(tile, "TILE")
    request, routed_def = _placed_macro_inputs(tmp_path, monkeypatch, ["WRAP", "TILE"])
    library = tmp_path / "install/asap7/libs.ref/testcell/gds/testcell.gds"
    cells = _reopen(library)
    cells.create_cell("corner").shapes(cells.layer(*_M1)).insert(kdb.Box(0, 0, 40, 40))
    cells.write(str(library))
    # WRAP needs an alias for "corner". The literal reference to "corner$1"
    # has no definition in any input, whether it arrives before or after WRAP.
    path = library if ghost_owner == "testcell" else tile
    source = _reopen(path)
    ghost = source.create_cell("corner$1")
    ghost.ghost_cell = True
    source.cell(ghost_owner).insert(kdb.CellInstArray(ghost.cell_index(), kdb.Trans()))
    source.write(str(path))

    with pytest.raises(
        PlaceAndRouteError, match=r"empty \(unmatched\) cells: corner\$1$"
    ):
        run_merge_from_def(request, routed_def)


@pytest.mark.parametrize("declares_gds", [[True, True], [True, False]])
@pytest.mark.parametrize("view_cell", [_MASTER, "unrelated"], ids=["empty", "absent"])
def test_library_private_cell_cannot_fill_an_empty_declared_master(
    tmp_path, monkeypatch, declares_gds, view_cell
):
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, declares_gds)
    macro = kdb.Layout()
    macro.create_cell(view_cell)
    macro.write(str(source))
    library = tmp_path / "install/asap7/libs.ref/testcell/gds/testcell.gds"
    cells = _reopen(library)
    private = cells.create_cell(_MASTER)
    private.shapes(cells.layer(*_M1)).insert(kdb.Box(0, 0, 40, 40))
    cells.cell("testcell").insert(kdb.CellInstArray(private.cell_index(), kdb.Trans()))
    cells.write(str(library))

    with pytest.raises(
        PlaceAndRouteError, match=rf"empty \(unmatched\) cells: {_MASTER} \(not defined"
    ):
        run_merge_from_def(request, routed_def)


def _metal_um(layout, name):
    region = kdb.Region(layout.cell(name).begin_shapes_rec(layout.layer(*_M1)))
    return sorted(str(polygon.to_dtype(layout.dbu)) for polygon in region.each_merged())


@pytest.mark.parametrize("reverse", [False, True], ids=["empty-first", "drawn-first"])
def test_private_macro_leaf_cannot_fill_the_librarys_empty_cell(
    tmp_path, monkeypatch, capsys, reverse
):
    _write_corner_view(tmp_path, "WRAP", None, 0.001)
    _write_corner_view(tmp_path, "TILE", 60, 0.001)
    request, routed_def = _placed_macro_inputs(
        tmp_path, monkeypatch, ["WRAP", "TILE"], reverse=reverse
    )
    library = tmp_path / "install/asap7/libs.ref/testcell/gds/testcell.gds"
    cells = _reopen(library)
    cell = cells.cell("testcell")
    cell.clear()
    cell.shapes(cells.layer(*_M1)).insert(kdb.Box(100, 100, 200, 200))
    corner = cells.create_cell("corner")
    cell.insert(kdb.CellInstArray(corner.cell_index(), kdb.Trans()))
    cells.write(str(library))
    source = _reopen(library)

    merged = _reopen(_run_cli_json(capsys, request, routed_def)["gds_path"])

    assert _metal_um(merged, "testcell") == _metal_um(source, "testcell")
    (kept,) = (inst.cell for inst in merged.cell("testcell").each_inst())
    assert kept.name == "corner" and kept.is_empty() and not kept.is_ghost_cell()
    (drawn,) = (inst.cell for inst in merged.cell("TILE").each_inst())
    assert drawn.name == "corner$1" and not drawn.is_empty()


@pytest.mark.parametrize("view_cell", [_MASTER, "unrelated"], ids=["empty", "absent"])
@pytest.mark.parametrize("bad", [0, 1], ids=["bad-first", "bad-second"])
def test_one_declared_view_cannot_stand_in_for_another(
    tmp_path, monkeypatch, view_cell, bad
):
    request, routed_def, _ = _macro_env(tmp_path, monkeypatch, [True, True])
    macro = kdb.Layout()
    macro.create_cell(view_cell)
    macro.write(str(tmp_path / "bad.gds"))
    fields = json.loads(Path(request).read_text(encoding="utf-8"))
    fields["macros"][bad]["gds"] = "bad.gds"
    Path(request).write_text(json.dumps(fields), encoding="utf-8")

    offender = rf"{_MASTER} \(not defined by declared macro GDS '[^']*bad\.gds'\)"
    with pytest.raises(PlaceAndRouteError, match=rf"cells: {offender}$"):
        run_merge_from_def(request, routed_def)
