"""Repeated macro ``gds`` declarations are imported once (issue #9682).

``_merge_library_views`` used to import every non-null ``macro["gds"]``, so
eight placements of one hard macro that each named the same GDS copied the
master's geometry eight times into the shared cell. The emitted stream still
held the right number of top-level instances with the right bounding boxes,
so only a direct per-cell shape count shows the duplicates. These tests drive
the public ``--from-def`` path with real KLayout readers and re-open the
emitted GDS to count shapes in the master and in its leaf.

Kept out of ``test_place_and_route_from_def.py``, which sits near the
500-line file-size cap.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools import place_and_route_gds_merge as merge
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_merge_only import run_merge_from_def
from test_place_and_route_def_drcfill import _write_cell_gds, _write_cell_lef
from test_place_and_route_from_def import (
    _build_env,
    _fail_if_openroad_invoked,
    _run_cli_json,
)

kdb = pytest.importorskip("klayout.db")

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_MASTER = "HARDMAC"
_LEAF = "HARDMAC_LEAF"
_M1, _M2 = (19, 0), (20, 0)
_LEAF_REFS = 2
# Direct shapes per layer in each source cell. The counts differ per cell and
# per layer so a duplicated import cannot hide behind a coincidental total.
_SOURCE_SHAPES = {
    _MASTER: {_M1: 3, _M2: 2},
    _LEAF: {_M1: 4, _M2: 1},
}


def _write_macro_gds(path: Path) -> None:
    """A hierarchical macro: a master with direct shapes and two references to
    a leaf cell that has direct shapes of its own. Everything stays inside the
    macro's 0.54 x 2.7 um LEF outline."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    master = layout.create_cell(_MASTER)
    leaf = layout.create_cell(_LEAF)
    for cell, shapes in (
        (master, _SOURCE_SHAPES[_MASTER]),
        (leaf, _SOURCE_SHAPES[_LEAF]),
    ):
        for (layer, datatype), count in shapes.items():
            index = layout.layer(layer, datatype)
            for n in range(count):
                x = 10 + 60 * n
                cell.shapes(index).insert(kdb.Box(x, 10, x + 40, 50))
    for x in (100, 300):
        master.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(x, 1000)))
    layout.write(str(path))


def _direct_shapes(layout, cell_name: str) -> dict[tuple[int, int], int]:
    cell = layout.cell(cell_name)
    assert cell is not None, f"{cell_name} missing from the stream"
    counts: dict[tuple[int, int], int] = {}
    for index in layout.layer_indexes():
        size = cell.shapes(index).size()
        if size:
            info = layout.get_info(index)
            counts[(info.layer, info.datatype)] = size
    return counts


def _reopen(path) -> object:
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _macro_env(tmp_path, monkeypatch, declares_gds: list[bool]):
    """Place ``_MASTER`` twice in the committed-stream fixture, with one
    ``request.macros`` entry per placement, each naming the shared GDS only
    when ``declares_gds`` says so. Returns ``(request, def, source_gds)``."""
    request, routed_def = _build_env(tmp_path, monkeypatch)
    _write_cell_lef(tmp_path / "hardmac.lef", _MASTER)
    source = tmp_path / "macro.gds"
    _write_macro_gds(source)

    fields = json.loads(Path(request).read_text(encoding="utf-8"))
    fields["macros"] = [
        {
            "instance": instance,
            "lef": "hardmac.lef",
            "x_um": x_um,
            "y_um": 0,
            "orientation": orientation,
            **({"gds": "macro.gds"} if declared else {}),
        }
        for instance, x_um, orientation, declared in zip(
            ("u_a", "u_b"), (1.5, 2.5), ("R0", "MX"), declares_gds, strict=True
        )
    ]
    Path(request).write_text(json.dumps(fields), encoding="utf-8")

    def_file = Path(routed_def)
    def_file.write_text(
        def_file.read_text(encoding="utf-8")
        .replace("COMPONENTS 1 ;", "COMPONENTS 3 ;")
        .replace(
            "END COMPONENTS",
            f"- u_a {_MASTER} + PLACED ( 1500 0 ) N ;\n"
            f"- u_b {_MASTER} + PLACED ( 2500 0 ) FS ;\n"
            "END COMPONENTS",
        ),
        encoding="utf-8",
    )
    return request, routed_def, source


@pytest.mark.parametrize(
    "declares_gds",
    [[True, True], [True, False]],
    ids=["both_placements_name_the_gds", "only_the_first_names_the_gds"],
)
def test_shared_master_geometry_matches_the_source_once(
    tmp_path, monkeypatch, capsys, declares_gds
):
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, declares_gds)
    _fail_if_openroad_invoked(monkeypatch)

    report = _run_cli_json(capsys, request, routed_def)
    assert report["status"] == "ok"

    # Guard the fixture itself: the source holds exactly the intended shapes.
    source_layout = _reopen(source)
    assert _direct_shapes(source_layout, _MASTER) == _SOURCE_SHAPES[_MASTER]
    assert _direct_shapes(source_layout, _LEAF) == _SOURCE_SHAPES[_LEAF]

    merged = _reopen(report["gds_path"])
    top = merged.cell("top")

    # Both placements survive, at the transforms the DEF asked for: N at the
    # lower-left corner, and FS (mirrored about x) whose corner sits at the
    # top of the 2.7 um outline once mirrored.
    # Compared in um: the stream is finer than the views' 0.001.
    placements = sorted(
        str(inst.dtrans) for inst in top.each_inst() if inst.cell.name == _MASTER
    )
    assert placements == sorted(
        [str(kdb.DTrans(1.5, 0.0)), str(kdb.DTrans(kdb.DTrans.M0, 2.5, 2.7))]
    )

    # The shared cells carry the source's geometry exactly once.
    assert _direct_shapes(merged, _MASTER) == _direct_shapes(source_layout, _MASTER)
    assert _direct_shapes(merged, _LEAF) == _direct_shapes(source_layout, _LEAF)
    master = merged.cell(_MASTER)
    assert master.child_instances() == _LEAF_REFS
    assert merged.cell(_LEAF).parent_cells() == 1


def _add_empty_leaf(source: Path, name: str, *, ghost: bool = False) -> None:
    macro = _reopen(source)
    leaf = macro.create_cell(name)
    leaf.ghost_cell = ghost  # GDS omits the definition for a ghost cell.
    macro.cell(_LEAF).insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    macro.write(str(source))


@pytest.mark.parametrize(
    ("leaf_name", "merged_name"),
    [("empty_corner", "empty_corner"), ("testcell", "testcell$1")],
)
def test_defined_empty_leaf_survives_macro_merge(
    tmp_path, monkeypatch, leaf_name, merged_name
):
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, [True, True])
    _add_empty_leaf(source, leaf_name)

    report = run_merge_from_def(request, routed_def)
    merged = _reopen(report["gds_path"])
    master = merged.cell(_MASTER)
    assert master.cell_index() in merged.top_cell().each_child_cell()
    assert _direct_shapes(merged, _MASTER) == _SOURCE_SHAPES[_MASTER]
    branch = merged.cell(_LEAF)
    assert list(master.each_child_cell()) == [branch.cell_index()]
    leaf = merged.cell(merged_name)
    assert list(branch.each_child_cell()) == [leaf.cell_index()]
    assert leaf.is_empty() and not leaf.is_ghost_cell()


def test_undefined_macro_leaf_is_still_missing(tmp_path, monkeypatch):
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, [True, True])
    _add_empty_leaf(source, "missing_corner", ghost=True)

    with pytest.raises(
        PlaceAndRouteError, match=r"empty \(unmatched\) cells: missing_corner"
    ):
        run_merge_from_def(request, routed_def)


def test_empty_macro_leaf_cannot_satisfy_a_placed_master(tmp_path, monkeypatch):
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, [True, True])
    _add_empty_leaf(source, "testcell")
    library = tmp_path / "install/asap7/libs.ref/testcell/gds/testcell.gds"
    _write_cell_gds(library, "some_other_cell")

    with pytest.raises(
        PlaceAndRouteError, match=r"empty \(unmatched\) cells: testcell"
    ):
        run_merge_from_def(request, routed_def)


@pytest.mark.parametrize("with_child", [False, True])
def test_declared_macro_view_must_fill_the_placed_master(
    tmp_path, monkeypatch, with_child
):
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, [True, False])
    macro = kdb.Layout()
    master = macro.create_cell(_MASTER)
    if with_child:
        leaf = macro.create_cell("empty_corner")
        master.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    macro.write(str(source))

    with pytest.raises(
        PlaceAndRouteError, match=rf"empty \(unmatched\) cells: {_MASTER}"
    ):
        run_merge_from_def(request, routed_def)


def test_a_library_cell_the_macro_carries_is_not_laid_over_the_library_copy(
    tmp_path, monkeypatch, capsys
):
    """A routed block used as a hard macro (issue #11290) carries the library
    masters it placed. Each is already in the stream from the standard-cell
    view, so the macro's copy must add nothing to it -- while the master's
    own instances of it stay."""
    request, routed_def, source = _macro_env(tmp_path, monkeypatch, [True, False])
    macro = kdb.Layout()
    macro.read(str(source))
    # The library master as the install's own GDS view draws it.
    shared = macro.create_cell("testcell")
    shared.shapes(macro.layer(*_M1)).insert(kdb.Box(0, 0, 540, 2700))
    macro.cell(_MASTER).insert(kdb.CellInstArray(shared.cell_index(), kdb.Trans(0, 0)))
    macro.write(str(source))
    _fail_if_openroad_invoked(monkeypatch)

    report = _run_cli_json(capsys, request, routed_def)
    assert report["status"] == "ok"

    merged = _reopen(report["gds_path"])
    assert _direct_shapes(merged, "testcell") == {_M1: 1}
    master = merged.cell(_MASTER)
    assert master.child_instances() == _LEAF_REFS + 1
    # Both users of the one master: the DEF's own placement and the macro's.
    assert {
        merged.cell(i).name for i in merged.cell("testcell").each_parent_cell()
    } == {
        "top",
        _MASTER,
    }


def _write_boxed(path: Path, master: str, private: str, width: int) -> None:
    """A macro view whose ``master`` places its own ``private`` cell, one box
    ``width`` dbu wide."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, leaf = layout.create_cell(master), layout.create_cell(private)
    leaf.shapes(layout.layer(*_M1)).insert(kdb.Box(0, 0, width, 40))
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(10, 10)))
    layout.write(str(path))


def _width_nm(cell) -> int:
    """``cell``'s width in nm, whatever dbu its stream is written at."""
    return round(cell.dbbox().width() * 1000)


def _widths(layout, master: str) -> dict[str, int]:
    """``{child name: width in nm}`` of every cell ``master`` places."""
    return {
        inst.cell.name: _width_nm(inst.cell) for inst in layout.cell(master).each_inst()
    }


def test_private_cells_that_share_a_name_keep_their_own_definitions(tmp_path):
    """Two macros with different ``via_local`` cells, plus a third agreeing
    with the second: neither geometry is bound to the other's instances."""
    cells = tmp_path / "cells.gds"
    _write_cell_gds(cells, "testcell")
    macros = []
    for name, width in (("A", 20), ("B", 60), ("C", 60)):
        path = tmp_path / f"{name}.gds"
        _write_boxed(path, name, "via_local", width)
        macros.append({"gds": str(path), "cell_name": name})
    layout = kdb.Layout()
    layout.dbu = 0.001

    merge._merge_library_views(kdb, layout, str(cells), macros)

    assert _widths(layout, "A") == {"via_local": 20}
    assert _widths(layout, "B") == {"via_local$1": 60}
    assert _widths(layout, "C") == {"via_local$1": 60}
    assert layout.cell("via_local$2") is None


def test_two_definitions_of_one_placed_macro_are_refused(tmp_path):
    cells, first, second = (tmp_path / n for n in ("cells.gds", "1.gds", "2.gds"))
    _write_cell_gds(cells, "testcell")
    _write_boxed(first, "A", "leaf", 20)
    _write_boxed(second, "A", "leaf", 60)
    layout = kdb.Layout()
    layout.dbu = 0.001

    with pytest.raises(PlaceAndRouteError) as excinfo:
        merge._merge_library_views(
            kdb,
            layout,
            str(cells),
            [{"gds": str(path), "cell_name": "A"} for path in (first, second)],
        )

    for part in ("macro cell 'A'", str(first), str(second)):
        assert part in str(excinfo.value)


def test_each_distinct_macro_gds_is_imported_once_in_declaration_order(
    tmp_path, monkeypatch
):
    first, second = tmp_path / "first.gds", tmp_path / "second.gds"
    first.write_bytes(b"")
    second.write_bytes(b"")
    alias = tmp_path / "alias.gds"
    alias.symlink_to(first)
    monkeypatch.chdir(tmp_path)

    imported: list[str] = []
    monkeypatch.setattr(
        merge,
        "_merge_gds_view",
        lambda _kdb, _layout, path, **_options: imported.append(path),
    )
    macros = [
        {"gds": "first.gds"},  # request-relative spelling, first declaration
        {"gds": None},  # omitted: skipped
        {"gds": "second.gds"},
        {"gds": str(first)},  # same file, absolute spelling
        {"gds": str(alias)},  # same file through a symlink
        {"gds": str(second)},
    ]

    merge._merge_library_views(kdb, kdb.Layout(), "cells.gds", macros)

    # The standard-cell view goes first; each distinct macro view follows in
    # first-declaration order, imported under the first declaration's path.
    assert imported == ["cells.gds", "first.gds", "second.gds"]


def test_corrupt_distinct_macro_view_still_names_the_macro_gds(tmp_path):
    cells, good, bad = (tmp_path / n for n in ("cells.gds", "good.gds", "bad.gds"))
    _write_cell_gds(cells, "testcell")
    _write_macro_gds(good)
    bad.write_bytes(b"not a gds stream")

    layout = kdb.Layout()
    layout.dbu = 0.001
    with pytest.raises(PlaceAndRouteError) as excinfo:
        merge._merge_library_views(
            kdb,
            layout,
            str(cells),
            [{"gds": str(good)}, {"gds": str(good)}, {"gds": str(bad)}],
        )

    assert re.match(
        rf"could not read macro GDS view '{re.escape(str(bad))}' for GDS merge: ",
        str(excinfo.value),
    )


def _write_cell(layout, name: str, width: int):
    cell = layout.create_cell(name)
    cell.shapes(layout.layer(*_M1)).insert(kdb.Box(0, 0, width, 40))
    return cell


def _write_wrapper(path: Path, inner: str, width: int) -> None:
    """A view of ``WRAP`` placing its own cell named ``inner``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("WRAP")
    leaf = _write_cell(layout, inner, width)
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans(10, 10)))
    layout.write(str(path))


def _wrap_and_tile(tmp_path, monkeypatch, capsys, tile_width: int | None, order: str):
    """``--from-def`` with two placed macros: ``WRAP``, whose private cell is
    named ``TILE`` (20 wide), and ``TILE`` itself, ``tile_width`` wide, or
    LEF-only for ``None``. Returns the reopened merged GDS."""
    _write_wrapper(tmp_path / "WRAP.gds", "TILE", 20)
    if tile_width is not None:
        source = kdb.Layout()
        source.dbu = 0.001
        _write_cell(source, "TILE", tile_width)
        source.write(str(tmp_path / "TILE.gds"))
    return _merge_placed_macros(
        tmp_path, monkeypatch, capsys, ["WRAP", "TILE"], reverse=order == "tile-first"
    )


def _merge_placed_macros(tmp_path, monkeypatch, capsys, names, *, reverse=False):
    request, routed_def = _placed_macro_inputs(
        tmp_path, monkeypatch, names, reverse=reverse
    )
    report = _run_cli_json(capsys, request, routed_def)
    assert report["status"] == "ok"
    return _reopen(report["gds_path"])


def _placed_macro_inputs(tmp_path, monkeypatch, names, *, reverse=False):
    """Place each master and load its <name>.gds when supplied."""
    request, routed_def = _build_env(tmp_path, monkeypatch)
    macros = []
    components = []
    for i, name in enumerate(names, start=1):
        x = 750 * i
        components.append(f"- u_{name} {name} + PLACED ( {x} 0 ) N ;\n")
        path = tmp_path / f"{name}.gds"
        _write_cell_lef(tmp_path / f"{name}.lef", name)
        macros.append(
            {
                "instance": f"u_{name}",
                "lef": f"{name}.lef",
                "x_um": x / 1000,
                "y_um": 0,
                "orientation": "R0",
                **({"gds": path.name} if path.exists() else {}),
            }
        )
    fields = json.loads(Path(request).read_text(encoding="utf-8"))
    fields["macros"] = macros[::-1] if reverse else macros
    Path(request).write_text(json.dumps(fields), encoding="utf-8")
    def_file = Path(routed_def)
    def_file.write_text(
        def_file.read_text(encoding="utf-8")
        .replace("COMPONENTS 1 ;", f"COMPONENTS {1 + len(macros)} ;")
        .replace("END COMPONENTS", "".join(components) + "END COMPONENTS"),
        encoding="utf-8",
    )
    _fail_if_openroad_invoked(monkeypatch)
    return request, routed_def


@pytest.mark.parametrize("order", ["wrap-first", "tile-first"])
def test_a_private_cell_never_fills_a_lef_only_master(
    tmp_path, monkeypatch, capsys, order
):
    merged = _wrap_and_tile(tmp_path, monkeypatch, capsys, None, order)

    assert _widths(merged, "WRAP") == {"TILE$1": 20}
    assert merged.cell("TILE").bbox().empty()


@pytest.mark.parametrize("order", ["wrap-first", "tile-first"])
def test_a_private_cell_never_takes_another_views_master(
    tmp_path, monkeypatch, capsys, order
):
    merged = _wrap_and_tile(tmp_path, monkeypatch, capsys, 60, order)

    assert _widths(merged, "WRAP") == {"TILE$1": 20}
    assert _width_nm(merged.cell("TILE")) == 60


@pytest.mark.parametrize("order", ["wrap-first", "tile-first"])
def test_an_identical_copy_of_another_views_master_is_reused(
    tmp_path, monkeypatch, capsys, order
):
    # What `WRAP`'s own `TILE` holds, so the two definitions agree.
    merged = _wrap_and_tile(tmp_path, monkeypatch, capsys, 20, order)

    assert _widths(merged, "WRAP") == {"TILE": 20}
    assert merged.cell("TILE$1") is None
