"""`FOREIGN` frame alignment in `klt lef-abstract` (issue #9153): a block
whose GDS is not drawn at the origin has every emitted coordinate shifted
into a macro-local frame, and the emitted `FOREIGN <macro> <x0> <y0>` point
must carry that same shift so a LEF/DEF reader lands the GDS content on the
macro's `SIZE` box. Split from `test_lef_abstract.py` to keep that file
under its size ratchet; the PDK fixture helpers are shared, not duplicated."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import klayout.db as kdb

import test_lef_abstract as base
import test_lef_abstract_no_layout as no_layout
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools.cli import main
from klayout_tools.lef_abstract import run_lef_abstract

#: The offset fixtures' outline (um): 20 x 10 with its lower-left corner at
#: (0, -40), not the origin.
_OUTLINE = {"x0": 0.0, "y0": -40.0, "x1": 20.0, "y1": -30.0}

_DEF_TEXT = """\
VERSION 5.8 ;
DIVIDERCHAR "/" ;
BUSBITCHARS "[]" ;
DESIGN top ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 100000 100000 ) ;
COMPONENTS 1 ;
    - u_blk {macro} + PLACED ( 40000 40000 ) N ;
END COMPONENTS
END DESIGN
"""


def _offset_layout() -> kdb.Layout:
    """The issue's block: cell ``blk`` with one met1 strap at
    (0, -40)..(20, -38.5) um over a non-routing fill covering the whole
    outline, so the cell's bbox is the 20 x 10 um outline whose lower-left
    corner is (0, -40) -- not the origin."""
    layout = kdb.Layout()
    layout.dbu = base.DBU_UM
    top = layout.create_cell("blk")
    top.shapes(layout.layer(*base.MET1_NET)).insert(
        base._box_um(0.0, -40.0, 20.0, -38.5)
    )
    top.shapes(layout.layer(*base.NWELL)).insert(
        base._box_um(_OUTLINE["x0"], _OUTLINE["y0"], _OUTLINE["x1"], _OUTLINE["y1"])
    )
    return layout


def _offset_descriptor(**outline: float) -> dict:
    """A socket descriptor for `_offset_layout`'s outline with one `POWER`
    pin labelled over the strap; keyword arguments override outline corners."""
    return {
        "schema": "klt.socket/1",
        "name": "blk",
        "outline": {**_OUTLINE, **outline},
        "pins": [{"name": "VDD", "layer": list(base.MET1_NET), "x": 10.0, "y": -39.25}],
        "reserved_layers": [],
        "budgets": [],
    }


def _install_pdk(tmp_path: Path, monkeypatch) -> Path:
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    base._make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    return install_root


def _emit(
    tmp_path: Path,
    monkeypatch,
    *,
    layout: kdb.Layout,
    descriptor: dict,
    macro_name: str,
) -> SimpleNamespace:
    """Run ``run_lef_abstract`` against the fabricated PDK and return the
    report, the LEF text and the paths a round trip needs."""
    install_root = _install_pdk(tmp_path, monkeypatch)
    gds_path = tmp_path / "block.gds"
    layout.write(str(gds_path))
    socket_path = base._write_socket(descriptor, tmp_path / "socket.json")
    lef_path = tmp_path / "out.lef"
    report = run_lef_abstract(
        str(gds_path),
        socket_path,
        macro_name=macro_name,
        cell_library="sky130_fd_sc_hd",
        output_path=str(lef_path),
    )
    return SimpleNamespace(
        report=report,
        lef=lef_path.read_text(encoding="utf-8"),
        lef_path=lef_path,
        gds_path=gds_path,
        macro=macro_name,
        tech_lef=install_root
        / "sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef",
        layer_map=install_root / "sky130A/libs.tech/klayout/tech/sky130A.map",
    )


def _round_trip(run: SimpleNamespace, tmp_path: Path) -> tuple[kdb.Layout, kdb.Cell]:
    """Read a DEF placing the macro at (40, 40) N through KLayout's LEF/DEF
    reader -- the emitted LEF beside the fixture tech LEF and layer map, the
    way `klt place-and-route`'s DEF-to-GDS merge reads them -- then merge
    the source GDS by cell name. Returns the merged layout and its top
    cell."""
    def_path = tmp_path / "top.def"
    def_path.write_text(_DEF_TEXT.format(macro=run.macro), encoding="utf-8")
    opts = kdb.LoadLayoutOptions()
    opts.lefdef_config.lef_files = [str(run.tech_lef), str(run.lef_path)]
    opts.lefdef_config.map_file = str(run.layer_map)
    opts.lefdef_config.dbu = base.DBU_UM
    layout = kdb.Layout()
    layout.read(str(def_path), opts)
    top = layout.cell("top")
    for cell in layout.each_cell():
        if cell.cell_index() != top.cell_index():
            cell.clear()
    layout.read(str(run.gds_path))
    return layout, top


def _size_box(report: dict) -> kdb.Box:
    """The placed macro's `SIZE` box in dbu: the ``size_um`` footprint at the
    DEF placement point, `ORIGIN 0 0`, orientation `N`."""
    x0, y0 = 40000, 40000
    return kdb.Box(
        x0,
        y0,
        x0 + round(report["size_um"]["width"] / base.DBU_UM),
        y0 + round(report["size_um"]["height"] / base.DBU_UM),
    )


def test_foreign_point_is_the_outline_lower_left_corner(tmp_path, monkeypatch):
    run = _emit(
        tmp_path,
        monkeypatch,
        layout=_offset_layout(),
        descriptor=_offset_descriptor(),
        macro_name="blk",
    )

    assert "  FOREIGN blk 0.0000 -40.0000 ;" in run.lef.splitlines()
    assert "  ORIGIN 0 0 ;" in run.lef.splitlines()
    assert "        RECT 0.0000 0.0000 20.0000 1.5000 ;" in run.lef
    assert run.report["frame_shift_um"] == {"x": 0.0, "y": -40.0}
    assert run.report["schema_version"] == 2
    assert run.report["self_check"]["status"] == "pass"


def test_offset_block_lands_on_its_size_box_after_lef_def_round_trip(
    tmp_path, monkeypatch
):
    run = _emit(
        tmp_path,
        monkeypatch,
        layout=_offset_layout(),
        descriptor=_offset_descriptor(),
        macro_name="blk",
    )
    layout, top = _round_trip(run, tmp_path)

    [inst] = top.each_inst()
    assert inst.bbox() == _size_box(run.report)
    placed_met1 = kdb.Region(top.begin_shapes_rec(layout.layer(*base.MET1_NET)))
    strap = kdb.Region(kdb.Box(40000, 40000, 60000, 41500))
    assert (placed_met1 ^ strap).is_empty()


def test_origin_block_keeps_a_zero_foreign_point_and_lands_on_its_size_box(
    tmp_path, monkeypatch
):
    run = _emit(
        tmp_path,
        monkeypatch,
        layout=base._basic_layout(),
        descriptor=base._basic_descriptor(),
        macro_name="ANALOG_BLOCK",
    )

    assert "  FOREIGN ANALOG_BLOCK 0.0000 0.0000 ;" in run.lef.splitlines()
    assert "-0.0000" not in run.lef
    frame = run.report["frame_shift_um"]
    assert frame == {"x": 0.0, "y": 0.0}
    assert [math.copysign(1, v) for v in frame.values()] == [1, 1]
    layout, top = _round_trip(run, tmp_path)
    [inst] = top.each_inst()
    assert inst.bbox() == _size_box(run.report)


def test_foreign_point_is_snapped_to_the_shift_dbu_grid(tmp_path, monkeypatch):
    run = _emit(
        tmp_path,
        monkeypatch,
        layout=_offset_layout(),
        descriptor=_offset_descriptor(x0=0.0004, y0=-40.0004, x1=20.0004, y1=-30.0004),
        macro_name="blk",
    )

    assert "  FOREIGN blk 0.0000 -40.0000 ;" in run.lef.splitlines()
    assert run.report["frame_shift_um"] == {"x": 0.0, "y": -40.0}
    assert run.report["size_um"] == {"width": 20.0, "height": 10.0}
    assert run.report["pins"][0]["rects_um"] == [[0.0, 0.0, 20.0, 1.5]]


def test_no_layout_mode_writes_the_same_foreign_point(tmp_path, monkeypatch):
    report, lef, _ = no_layout._run_no_layout(
        tmp_path, monkeypatch, descriptor=_offset_descriptor()
    )

    assert "  FOREIGN analog_block 0.0000 -40.0000 ;" in lef.splitlines()
    assert report["frame_shift_um"] == {"x": 0.0, "y": -40.0}
    assert report["self_check"]["status"] == "pass"


def test_cli_json_reports_frame_shift(tmp_path, monkeypatch, capsys):
    _install_pdk(tmp_path, monkeypatch)
    gds_path = tmp_path / "block.gds"
    _offset_layout().write(str(gds_path))
    socket_path = base._write_socket(_offset_descriptor(), tmp_path / "socket.json")
    exit_code = main(
        [
            "lef-abstract",
            str(gds_path),
            "--socket",
            socket_path,
            "--macro-name",
            "blk",
            "--cell-library",
            "sky130_fd_sc_hd",
            "--output",
            str(tmp_path / "out.lef"),
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert payload["frame_shift_um"] == {"x": 0.0, "y": -40.0}
