"""Library geometry finer than the tech LEF's grid survives the DEF->GDS merge,
or is reported (issue #12174).

asap7's tech LEF declares ``DATABASE MICRONS 1000`` while its standard-cell GDS
is drawn at 0.00025 um, so importing a view onto the LEF grid rounded those
vertices, and refining the finished stream could not bring them back. The
fixtures are a small equivalent: a routed DEF at 1000 units/um and a cell GDS at
0.00025 um whose Gate edge sits at 0.2755 um.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.gen_compose_dbu_grid import off_grid_cells
from klayout_tools.place_and_route_gds_grid import restore_exact_cells
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_openroad_success,
    _write,
    _write_request,
    run_place_and_route,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_LIBRARY = "testcells"
_CELL = "INVX"
_CHILD = "GATEPIECE"
#: The unit every geometry comparison is made in: the fine views' own dbu.
_UNIT_UM = 0.00025
_GATE = (7, 0)
_M1 = (19, 0)
#: 0.2755 um, off the LEF grid, and 0.276 um, where rounding would put it.
_OFF_GRID_TOP = 1102
_ON_GRID_TOP = 1104


def _write_tech_lef(path: Path) -> None:
    layers = "".join(
        f"LAYER {name}\n  TYPE ROUTING ;\n  DIRECTION {direction} ;\n"
        f"  WIDTH 0.018 ;\nEND {name}\n"
        for name, direction in (("M1", "HORIZONTAL"), ("M2", "VERTICAL"))
    )
    cut = "0.009 0.009"
    via = "".join(
        f"  LAYER {name} ; RECT -0.009 -0.009 {cut} ;\n" for name in ("M1", "V1", "M2")
    )
    path.write_text(
        "VERSION 5.7 ;\n"
        "UNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n"
        "SITE asap7sc7p5t\n  CLASS CORE ;\n  SIZE 0.54 BY 2.7 ;\nEND asap7sc7p5t\n"
        f"{layers}LAYER V1\n  TYPE CUT ;\nEND V1\n"
        f"VIA VIA12 DEFAULT\n{via}END VIA12\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )


def _lef_macro(name: str) -> str:
    return (
        f"MACRO {name}\n  CLASS CORE ;\n  ORIGIN 0 0 ;\n  SIZE 0.54 BY 2.7 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n    PORT\n"
        "      LAYER M1 ; RECT 0 0 0.1 0.1 ;\n    END\n  END A\n"
        f"END {name}\n"
    )


def _write_lef(path: Path, name: str) -> None:
    path.write_text(f"VERSION 5.7 ;\n{_lef_macro(name)}END LIBRARY\n", "utf-8")


def _write_view(
    path: Path,
    master: str,
    *,
    gate_top: int,
    child_height: int,
    child_x: int,
    unused_master: bool = False,
    dbu: float = _UNIT_UM,
    child_name: str = _CHILD,
    child_polygon: kdb.Polygon | None = None,
    gate_right: int = 480,
    coordinate_scale: int = 1,
    m1_boxes: tuple[kdb.Box, ...] = (kdb.Box(0, 0, 400, 400),),
    m2_box: kdb.Box | None = None,
    wrapped_root: str | None = None,
) -> None:
    """The master draws a Gate bar and a pin and places a child twice."""
    layout = kdb.Layout()
    layout.dbu = dbu
    gate = layout.layer(*_GATE)
    cell = layout.create_cell(master)
    cell.shapes(gate).insert(kdb.Box(400, 200, gate_right, gate_top))
    for box in m1_boxes:
        cell.shapes(layout.layer(*_M1)).insert(box)
    if m2_box is not None:
        cell.shapes(layout.layer(20, 0)).insert(m2_box)
    if wrapped_root is not None:
        wrapper = layout.create_cell("LIB_WRAPPER")
        root = layout.create_cell(wrapped_root)
        wrapper.insert(kdb.CellInstArray(root.cell_index(), kdb.Trans()))
    child = layout.create_cell(child_name)
    child.shapes(gate).insert(
        kdb.Box(0, 0, 80, child_height) if child_polygon is None else child_polygon
    )
    for trans in (kdb.Trans(child_x, 2000), kdb.Trans(kdb.Trans.M0, 800, 4000)):
        cell.insert(kdb.CellInstArray(child.cell_index(), trans))
    if unused_master:
        spare = layout.create_cell("UNPLACED")
        spare.shapes(gate).insert(kdb.Box(0, 0, 3, 3))
    if coordinate_scale != 1:
        layout.transform(kdb.ICplxTrans(coordinate_scale))
    layout.write(str(path))


def _write_def(path: Path, *, macro: bool = False, die_size: int = 8000) -> None:
    """Two placements of the cell (N and FS) away from the origin, a routed M1
    segment and a via -- optionally a hard macro beside them."""
    placed = f"- u1 {_CELL} + PLACED ( 540 2700 ) N ;\n"
    placed += f"- u2 {_CELL} + PLACED ( 1080 2700 ) FS ;\n"
    if macro:
        placed += "- m1 MAC + PLACED ( 2160 2700 ) N ;\n"
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        f"DIEAREA ( 0 0 ) ( {die_size} {die_size} ) ;\n"
        f"COMPONENTS {3 if macro else 2} ;\n{placed}END COMPONENTS\n"
        "NETS 1 ;\n"
        "- n1 ( u1 A ) ( u2 A )\n"
        "  + ROUTED M1 ( 1000 1500 ) ( 1400 * ) VIA12 ;\n"
        "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def _write_layer_map(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "M1 NET,SPNET,VIA 19 0\nV1 NET,SPNET,VIA 21 0\nM2 NET,SPNET,VIA 20 0\n",
        encoding="utf-8",
    )


def _write_library(variant: Path, **view: object) -> dict[str, Path]:
    lib = variant / "libs.ref" / _LIBRARY
    for name in ("lef", "techlef", "gds"):
        (lib / name).mkdir(parents=True, exist_ok=True)
    _write_tech_lef(lib / "techlef" / f"{_LIBRARY}__nom.tlef")
    _write_lef(lib / "lef" / f"{_LIBRARY}.lef", _CELL)
    gds = lib / "gds" / f"{_LIBRARY}.gds"
    options = {"gate_top": _OFF_GRID_TOP, "child_height": 102, "child_x": 201}
    _write_view(gds, _CELL, **{**options, "unused_master": True, **view})
    _write_layer_map(variant / "libs.tech" / "klayout" / "tech" / "asap7.map")
    return {"gds": gds}


def _from_def(
    tmp_path,
    monkeypatch,
    capsys,
    request=None,
    *,
    macro=None,
    die_size=8000,
    expected_status=0,
    single_pin=False,
    **view,
):
    """Run ``--from-def`` on a fresh install; returns the report, the source
    views and stderr."""
    _isolate_pdk(monkeypatch, tmp_path)
    views = _write_library(tmp_path / "install" / "asap7", **view)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    body = {"hdl_toplevel": "top", "pdk": {"cell_library": _LIBRARY}, **(request or {})}
    if macro is not None:
        _write_lef(tmp_path / "mac.lef", "MAC")
        _write_view(tmp_path / "mac.gds", "MAC", **macro)
        body["macros"] = [
            {
                "instance": "m1",
                "lef": "mac.lef",
                "gds": "mac.gds",
                "x_um": 2.16,
                "y_um": 2.7,
            }
        ]
        views["macro"] = tmp_path / "mac.gds"
    _write_def(tmp_path / "top.def", macro=macro is not None, die_size=die_size)
    if single_pin:
        routed = tmp_path / "top.def"
        text = routed.read_text("utf-8").replace("NETS 1 ;", "NETS 2 ;")
        routed.write_text(text.replace("END NETS", "- n2 ( u1 A ) ;\nEND NETS"))
    request_path = _write_request(tmp_path / "request.json", body)
    args = ["place-and-route", request_path, "--from-def", str(tmp_path / "top.def")]
    status = main([*args, "--format", "json"])
    captured = capsys.readouterr()
    assert status == expected_status, captured.err
    report = json.loads(captured.out) if status == 0 else None
    return report, views, captured.err


def _read(path: str | Path) -> kdb.Layout:
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _geometry(layout: kdb.Layout, name: str) -> tuple:
    """One cell's polygons and placements in units of 0.00025 um."""
    scale = round(layout.dbu / _UNIT_UM, 6)
    cell = layout.cell(name)
    polygons = []
    for index in layout.layer_indexes():
        info = layout.get_info(index)
        for polygon in kdb.Region(cell.shapes(index)).each():
            points = tuple(
                (round(p.x * scale, 3), round(p.y * scale, 3))
                for p in polygon.each_point_hull()
            )
            polygons.append(((info.layer, info.datatype), points))
    placements = [
        (
            layout.cell(inst.cell_index).name.split("$")[0],
            round(inst.trans.disp.x * scale, 3),
            round(inst.trans.disp.y * scale, 3),
            inst.trans.rot,
        )
        for inst in cell.each_inst()
    ]
    return sorted(polygons), sorted(placements)


def _assert_def_geometry(layout: kdb.Layout) -> None:
    """The DEF's own placements, wire and via are where the DEF put them."""
    top = layout.top_cell()
    assert top.name == "top"
    placed = {
        (
            i.cell.name,
            round(i.dtrans.disp.x, 6),
            round(i.dtrans.disp.y, 6),
            i.dtrans.is_mirror(),
        )
        for i in top.each_inst()
    }
    # FS mirrors about x, so its origin is the top of the 2.7 um outline.
    assert {
        (_CELL, 0.54, 2.7, False),
        (_CELL, 1.08, 5.4, True),
        ("VIA_VIA12", 1.4, 1.5, False),
    } <= placed
    wire = kdb.Region(top.shapes(layout.find_layer(*_M1))).bbox().to_dtype(layout.dbu)
    assert str(wire) == str(kdb.DBox(0.991, 1.491, 1.409, 1.509))


@pytest.mark.parametrize(
    "request_fields", [{}, {"output_dbu_um": 0.001}, {"output_dbu_um": 0.00025}]
)
def test_from_def_preserves_or_reports_off_grid_library_geometry(
    tmp_path, monkeypatch, capsys, request_fields
):
    report, views, stderr = _from_def(tmp_path, monkeypatch, capsys, request_fields)

    merged, source = _read(report["gds_path"]), _read(views["gds"])
    assert merged.dbu == pytest.approx(report["gds_dbu_um"])
    _assert_def_geometry(merged)
    preserved = all(
        _geometry(merged, name) == _geometry(source, name) for name in (_CELL, _CHILD)
    )
    rounding = report["gds_view_rounding"]
    assert rounding["status"] == ("exact" if preserved else "rounded")
    if request_fields:
        asked = request_fields["output_dbu_um"]
        assert report["gds_dbu_um"] == pytest.approx(asked)
        assert preserved == (asked == 0.00025)
    if preserved:
        assert rounding["views"] == []
        assert report["warnings"] == []
        # No orientation variants, and no second top cell.
        assert sorted(c.name for c in merged.each_cell()) == sorted(
            [_CHILD, _CELL, "VIA_VIA12", "top"]
        )
    else:
        assert rounding["grid_um"] == pytest.approx(report["gds_dbu_um"])
        (view,) = rounding["views"]
        assert view["gds"] == str(views["gds"])
        # Only what the design places, not the library's unused master.
        assert view["cells"] == [_CHILD, _CELL]
        assert view["cell_count"] == 2
        assert view["preserving_output_dbu_um"] == pytest.approx(0.00025)
        (warning,) = report["warnings"]
        assert _CELL in warning and "output_dbu_um to 0.00025" in warning
        assert warning in stderr


def test_on_grid_view_at_a_finer_dbu_is_not_reported(tmp_path, monkeypatch, capsys):
    """The control: a finer declared view dbu alone rounds nothing."""
    report, views, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.001},
        gate_top=_ON_GRID_TOP,
        child_height=104,
        child_x=200,
        unused_master=False,
    )

    merged, source = _read(report["gds_path"]), _read(views["gds"])
    assert report["gds_dbu_um"] == pytest.approx(0.001)
    assert report["gds_view_rounding"] == {
        "status": "exact",
        "grid_um": 0.001,
        "views": [],
    }
    assert report["warnings"] == []
    for name in (_CELL, _CHILD):
        assert _geometry(merged, name) == _geometry(source, name)


def test_output_grid_that_cannot_hold_the_view_is_reported(
    tmp_path, monkeypatch, capsys
):
    """0.0002 um refines the LEF grid but cannot express 0.2755 um."""
    report, _, _ = _from_def(tmp_path, monkeypatch, capsys, {"output_dbu_um": 0.0002})

    assert _read(report["gds_path"]).dbu == pytest.approx(0.0002)
    rounding = report["gds_view_rounding"]
    assert rounding["status"] == "rounded"
    assert rounding["grid_um"] == pytest.approx(0.0002)
    assert rounding["views"][0]["cells"] == [_CHILD, _CELL]


@pytest.mark.parametrize(("cell_height", "macro_height"), [(102, 104), (104, 102)])
def test_definitions_the_lef_grid_cannot_tell_apart_are_both_kept(
    tmp_path, monkeypatch, capsys, cell_height, macro_height
):
    """Two views' private cells that differ only below the LEF grid were one
    definition after rounding; the fine grid keeps each view's own."""
    shared = {"gate_top": _ON_GRID_TOP, "child_x": 200}
    report, views, _ = _from_def(
        tmp_path,
        monkeypatch,
        capsys,
        {"output_dbu_um": 0.00025},
        macro={**shared, "child_height": macro_height},
        child_height=cell_height,
        **shared,
    )

    merged = _read(report["gds_path"])
    assert report["gds_view_rounding"]["status"] == "exact"
    assert [c.name for c in merged.top_cells()] == ["top"]
    for master, source_path in ((_CELL, views["gds"]), ("MAC", views["macro"])):
        source = _read(source_path)
        assert _geometry(merged, master) == _geometry(source, master)
        for inst in merged.cell(master).each_inst():
            assert _geometry(merged, inst.cell.name) == _geometry(source, _CHILD)


@pytest.mark.parametrize("request_fields", [{}, {"output_dbu_um": 0.00025}])
def test_route_stage_matches_from_def(tmp_path, monkeypatch, capsys, request_fields):
    """The route stage, handed the same routed DEF by an OpenROAD stub, writes
    the same stream and reports the same rounding."""
    from_def, _, _ = _from_def(tmp_path, monkeypatch, capsys, request_fields)

    install = tmp_path / "flow-install"
    _make_pdk_install(install, "asap7", cell_library=_LIBRARY, corner="tt_025C_0v70")
    _write_library(install / "asap7")
    monkeypatch.setenv("PDK_ROOT", str(install))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        hdl_toplevel="top",
        pdk={"cell_library": _LIBRARY, "corner": "tt_025C_0v70"},
        io={"layer_h": "M2", "layer_v": "M3"},
        outputs={"dir": "artifacts"},
        library={
            "cts_buffer": _CELL,
            "route_layers": {"low": "M1", "high": "M2"},
            "antenna_diode": None,
        },
        **request_fields,
    )
    request["floorplan"]["site"] = "asap7sc7p5t"
    request_path = _write_request(tmp_path / "flow.json", request)
    def_text = (tmp_path / "top.def").read_text(encoding="utf-8")
    _stub_openroad_success(monkeypatch, def_text=def_text)

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "route"
    merged = _read(report["gds_path"])
    assert merged.dbu == pytest.approx(report["gds_dbu_um"])
    _assert_def_geometry(merged)
    assert report["gds_dbu_um"] == from_def["gds_dbu_um"]
    for name in (_CELL, _CHILD):
        assert _geometry(merged, name) == _geometry(_read(from_def["gds_path"]), name)
    rounding, expected = report["gds_view_rounding"], from_def["gds_view_rounding"]
    assert rounding["status"] == expected["status"]
    assert [v["cells"] for v in rounding["views"]] == [
        v["cells"] for v in expected["views"]
    ]
    assert [w for w in report["warnings"] if w.startswith("gds_view_rounding")] == [
        w.replace("/install/", "/flow-install/") for w in from_def["warnings"]
    ]


def test_label_anchors_and_paths_count_as_geometry_but_text_size_does_not():
    layout = kdb.Layout()
    layout.dbu = _UNIT_UM
    layer = layout.layer(*_M1)

    def draw(name, shape):
        layout.create_cell(name).shapes(layer).insert(shape)

    def path(width, end):
        return kdb.Path([kdb.Point(0, 0), kdb.Point(end, 0)], width)

    def label(x, size):
        text = kdb.Text("A", kdb.Trans(x, 8))
        text.size = size
        return text

    draw("anchor", label(6, 8))
    draw("size_only", label(8, 3))
    draw("path_point", path(8, 42))
    draw("path_width", path(10, 40))
    draw("on_grid", path(8, 40))

    names = {cell.name for cell in off_grid_cells(layout, 4)}

    assert names == {"anchor", "path_point", "path_width"}


def test_restore_never_leaves_a_second_top_cell():
    """A cell the exact definition no longer places is removed."""
    layout, exact = kdb.Layout(), kdb.Layout()
    for target in (layout, exact):
        target.create_cell("top")
        target.create_cell("LIB")
        target.cell("top").insert(
            kdb.CellInstArray(target.cell("LIB").cell_index(), kdb.Trans())
        )
        target.cell("LIB").shapes(target.layer(*_GATE)).insert(kdb.Box(0, 0, 8, 8))
    stale = layout.create_cell("STALE")
    layout.cell("LIB").insert(kdb.CellInstArray(stale.cell_index(), kdb.Trans()))

    restore_exact_cells(layout, layout.cell("top"), exact, frozenset({"top"}))

    assert sorted(c.name for c in layout.each_cell()) == ["LIB", "top"]


def test_merge_entry_point_exposes_the_report(tmp_path, monkeypatch, capsys):
    """``_merge_def_to_gds`` itself carries the report both callers surface."""
    _, views, _ = _from_def(tmp_path, monkeypatch, capsys)
    variant = tmp_path / "install" / "asap7"
    lib = variant / "libs.ref" / _LIBRARY

    info = place_and_route._merge_def_to_gds(
        def_path=str(tmp_path / "top.def"),
        tech_lef=str(lib / "techlef" / f"{_LIBRARY}__nom.tlef"),
        cell_lef=str(lib / "lef" / f"{_LIBRARY}.lef"),
        pdk_info={
            "variant": "asap7",
            "root": str(tmp_path / "install"),
            "assets": {
                "libs_ref": str(variant / "libs.ref"),
                "klayout": str(variant / "libs.tech" / "klayout"),
            },
        },
        cell_library=_LIBRARY,
        hdl_toplevel="top",
        macros=[],
        out_path=str(tmp_path / "direct.gds"),
        output_dbu_um=0.00025,
    )

    assert info["gds_view_rounding"] == {
        "status": "exact",
        "grid_um": 0.00025,
        "views": [],
    }
