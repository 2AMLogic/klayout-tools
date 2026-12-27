"""The dbu the merged GDS is written at: ``request.output_dbu_um`` refines it
below the tech LEF's ``DATABASE MICRONS`` (issue #4482), and a family that
declares a required stream dbu gets it by default (issue #11211) -- gf180mcu
reads its DEF at the tech LEF's 0.0005 and is written at 0.001, which its
native deck's ``DBU`` rule demands, exactly or not at all."""

from __future__ import annotations

import json
import math
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route_gds_merge import _output_dbu_step
from klayout_tools.place_and_route_request import _validate_output_dbu_um
from test_place_and_route import (
    _base_request,
    _fake_pdk_info,
    _make_pdk_install,
    _stub_openroad_success,
    _write,
    _write_matching_cell_gds_at_dbu,
    _write_request,
    _write_tiny_cell_lef,
    _write_via_def,
    _write_via_tech_lef,
    run_place_and_route,
)
from test_place_and_route_min_area import _build_fixture

PlaceAndRouteError = place_and_route.PlaceAndRouteError

_CELL = "testcell"
_GF180MCU_VARIANT = "gf180mcuC"
_GF180MCU_CELL_LIBRARY = "gf180mcu_fd_sc_mcu9t5v0"
_METAL1 = (34, 0)

#: The real gf180mcuD tech LEF's own ``Via1_HH``: every coordinate is on the
#: 0.005 um manufacturing grid, so on the family's required stream dbu
#: (0.001) too, unlike the tech LEF's own ``DATABASE MICRONS 2000`` (0.0005).
_VIA1_HH = (
    "VIA Via1_HH  DEFAULT\n"
    "  LAYER Via1 ;\n"
    "    RECT -0.130 -0.130 0.130 0.130 ;\n"
    "  LAYER Metal1 ;\n"
    "    RECT -0.190 -0.130 0.190 0.130 ;\n"
    "  LAYER Metal2 ;\n"
    "    RECT -0.190 -0.140 0.190 0.140 ;\n"
    "END Via1_HH\n"
)


def _fixture(tmp_path: Path, name: str) -> dict[str, object]:
    root = tmp_path / name
    root.mkdir()
    return _build_fixture(root)


def _read(path: str | Path) -> kdb.Layout:
    layout = kdb.Layout()
    layout.read(str(path))
    return layout


def _write_gf180mcu_tech_lef(path: Path) -> None:
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 2000 ;\n"
        "END UNITS\n"
        "MANUFACTURINGGRID 0.005 ;\n"
        "SITE unithd\n"
        "  SYMMETRY Y ;\n"
        "  CLASS CORE ;\n"
        "  SIZE 0.46 BY 2.72 ;\n"
        "END unithd\n"
        "LAYER Metal1\n"
        "  TYPE ROUTING ;\n"
        "  DIRECTION HORIZONTAL ;\n"
        "  WIDTH 0.22 ;\n"
        "  PITCH 0.56 ;\n"
        "END Metal1\n"
        "LAYER Via1\n"
        "  TYPE CUT ;\n"
        "END Via1\n"
        "LAYER Metal2\n"
        "  TYPE ROUTING ;\n"
        "  DIRECTION VERTICAL ;\n"
        "  WIDTH 0.28 ;\n"
        "  PITCH 0.56 ;\n"
        "END Metal2\n" + _VIA1_HH,
        encoding="utf-8",
    )


def _write_gf180mcu_cell_lef(path: Path) -> None:
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 2000 ;\n"
        "END UNITS\n"
        f"MACRO {_CELL}\n"
        "  CLASS CORE ;\n"
        "  SITE unithd ;\n"
        "  SIZE 0.46 BY 2.72 ;\n"
        "  PIN A\n"
        "    DIRECTION INPUT ;\n"
        "    PORT\n"
        "      LAYER Metal1 ; RECT 0 0 0.1 0.1 ;\n"
        "    END\n"
        "  END A\n"
        f"END {_CELL}\n",
        encoding="utf-8",
    )


def _write_gf180mcu_cell_gds(path: Path) -> None:
    """The library view as every real gf180mcu install ships it: 0.001 um."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell(_CELL).shapes(layout.layer(*_METAL1)).insert(
        kdb.Box(0, 0, 100, 100)
    )
    layout.write(str(path))


def _write_gf180mcu_layer_map(path: Path) -> None:
    path.write_text(
        "Metal1 NET,SPNET,VIA 34 0\n"
        "Via1 NET,SPNET,VIA 36 0\n"
        "Metal2 NET,SPNET,VIA 38 0\n",
        encoding="utf-8",
    )


def _write_gf180mcu_def(path: Path) -> None:
    """One placed cell and a route dropping ``Via1_HH`` at (0.5, 0.5) um."""
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        "UNITS DISTANCE MICRONS 2000 ;\n"
        "DIEAREA ( 0 0 ) ( 9200 5440 ) ;\n"
        "ROW ROW_0 unithd 0 0 N DO 10 BY 1 STEP 920 0 ;\n"
        "COMPONENTS 1 ;\n"
        f"- inst1 {_CELL} + PLACED ( 0 0 ) N ;\n"
        "END COMPONENTS\n"
        "NETS 1 ;\n"
        "- net1 ( inst1 A )\n"
        "  + ROUTED Metal1 ( 1000 1000 ) Via1_HH ;\n"
        "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def _build_gf180mcu_fixture(tmp_path: Path, name: str) -> dict[str, object]:
    """A gf180mcu-shaped install -- LEF/DEF at 2000 units/um, the cell GDS
    at 0.001 -- and ``_merge_def_to_gds``'s kwargs. Each fixture gets its
    own directory: KLayout's DEF reader also picks up the ``.lef`` files
    beside the DEF."""
    work = tmp_path / name
    root = work / "install"
    lib = root / _GF180MCU_VARIANT / "libs.ref" / _GF180MCU_CELL_LIBRARY
    (lib / "gds").mkdir(parents=True)
    _write_gf180mcu_cell_gds(lib / "gds" / f"{_GF180MCU_CELL_LIBRARY}.gds")
    klayout_dir = root / _GF180MCU_VARIANT / "libs.tech" / "klayout"
    (klayout_dir / "tech").mkdir(parents=True)
    _write_gf180mcu_layer_map(klayout_dir / "tech" / "gf180mcu.map")

    tech_lef = work / "tech.tlef"
    cell_lef = work / "cells.lef"
    def_path = work / "design.def"
    _write_gf180mcu_tech_lef(tech_lef)
    _write_gf180mcu_cell_lef(cell_lef)
    _write_gf180mcu_def(def_path)

    pdk_info = _fake_pdk_info(root, variant=_GF180MCU_VARIANT)
    pdk_info["assets"]["klayout"] = str(klayout_dir)
    return {
        "def_path": str(def_path),
        "tech_lef": str(tech_lef),
        "cell_lef": str(cell_lef),
        "pdk_info": pdk_info,
        "cell_library": _GF180MCU_CELL_LIBRARY,
        "hdl_toplevel": "top",
        "macros": [],
        "out_path": str(work / "out.gds"),
    }


@pytest.mark.parametrize("value", [True, "0.1", 0, -0.001, float("inf")])
def test_validate_rejects_non_positive_numbers(value):
    with pytest.raises(PlaceAndRouteError, match="output_dbu_um"):
        _validate_output_dbu_um(value)


def test_validate_default_is_none():
    assert _validate_output_dbu_um(None) is None
    assert _validate_output_dbu_um(0.00025) == 0.00025


def test_step_rules():
    assert _output_dbu_step(0.001, None) == 0
    assert _output_dbu_step(0.001, 0.001) == 0
    assert _output_dbu_step(0.001, 0.00025) == 4
    assert _output_dbu_step(0.001, 0.002) == -2
    assert _output_dbu_step(0.0005, 0.001) == -2
    assert _output_dbu_step(0.0005, math.nextafter(0.001, math.inf)) == -2
    assert _output_dbu_step(0.0005, math.nextafter(0.000125, 0.0)) == 4
    for bad in (0.0003, 0.0007):
        with pytest.raises(PlaceAndRouteError, match="whole number"):
            _output_dbu_step(0.001, bad)


def test_merge_refines_dbu_losslessly(tmp_path):
    base_kwargs = _fixture(tmp_path, "base")
    base_info = place_and_route._merge_def_to_gds(**base_kwargs)
    assert base_info["output_dbu_um"] == pytest.approx(0.001)
    base = _read(base_kwargs["out_path"])

    fine_kwargs = _fixture(tmp_path, "fine")
    fine_info = place_and_route._merge_def_to_gds(**fine_kwargs, output_dbu_um=0.00025)
    assert fine_info["output_dbu_um"] == pytest.approx(0.00025)
    fine = _read(fine_kwargs["out_path"])

    assert fine.dbu == pytest.approx(0.00025)
    base_top, fine_top = base.top_cell(), fine.top_cell()
    assert fine_top.dbbox() == base_top.dbbox()
    for index in base.layer_indexes():
        info = base.get_info(index)
        fine_index = fine.find_layer(info.layer, info.datatype)
        base_region = kdb.Region(base_top.begin_shapes_rec(index)).merged()
        fine_region = kdb.Region(fine_top.begin_shapes_rec(fine_index)).merged()
        assert fine_region.area() * fine.dbu**2 == pytest.approx(
            base_region.area() * base.dbu**2
        )


def test_merge_same_dbu_is_noop(tmp_path):
    kwargs = _fixture(tmp_path, "a")
    place_and_route._merge_def_to_gds(**kwargs)
    kwargs2 = _fixture(tmp_path, "b")
    place_and_route._merge_def_to_gds(**kwargs2, output_dbu_um=0.001)
    assert (
        Path(kwargs["out_path"]).read_bytes() == Path(kwargs2["out_path"]).read_bytes()
    )


def test_merge_bad_ratio_writes_nothing(tmp_path):
    kwargs = _build_fixture(tmp_path)
    with pytest.raises(PlaceAndRouteError, match="whole number"):
        place_and_route._merge_def_to_gds(**kwargs, output_dbu_um=0.0003)
    assert not Path(kwargs["out_path"]).exists()


def test_gf180mcu_merge_defaults_to_the_required_stream_dbu(tmp_path):
    """Issue #11211: with no `output_dbu_um` the gf180mcu merge is written at
    the family's required 0.001, and every micron coordinate is the one the
    same merge writes at the tech LEF's native 0.0005 when asked for it."""
    native_kwargs = _build_gf180mcu_fixture(tmp_path, "native")
    native_info = place_and_route._merge_def_to_gds(
        **native_kwargs, output_dbu_um=0.0005
    )
    assert native_info["output_dbu_um"] == pytest.approx(0.0005)
    native = _read(native_kwargs["out_path"])

    kwargs = _build_gf180mcu_fixture(tmp_path, "default")
    info = place_and_route._merge_def_to_gds(**kwargs)
    assert info["output_dbu_um"] == pytest.approx(0.001)
    default = _read(kwargs["out_path"])
    assert default.dbu == pytest.approx(0.001)

    # The coarsened stream is exactly the native one with its stored values
    # halved: the same flattened polygons on every layer.
    for index in native.layer_indexes():
        layer = native.get_info(index)
        native_region = kdb.Region(native.top_cell().begin_shapes_rec(index)).merged()
        default_region = kdb.Region(
            default.top_cell().begin_shapes_rec(
                default.find_layer(layer.layer, layer.datatype)
            )
        ).merged()
        halved = native_region.transformed(kdb.ICplxTrans(0.5))
        assert (default_region ^ halved).is_empty()
        assert default_region.count() == halved.count()
    # The via, on the 0.005 grid, and the library view -- merged at the
    # native dbu and halved back -- are the 0.001 um streams the install
    # itself ships.
    via = default.cell("VIA_Via1_HH")
    assert via is not None
    assert [s.bbox() for s in via.shapes(default.find_layer(36, 0)).each()] == [
        kdb.Box(-130, -130, 130, 130)
    ]
    cell = default.cell(_CELL)
    assert cell is not None
    assert [s.bbox() for s in cell.shapes(default.find_layer(*_METAL1)).each()] == [
        kdb.Box(0, 0, 100, 100)
    ]


def test_gf180mcu_explicit_output_dbu_wins(tmp_path):
    default_kwargs = _build_gf180mcu_fixture(tmp_path, "default")
    place_and_route._merge_def_to_gds(**default_kwargs)

    explicit_kwargs = _build_gf180mcu_fixture(tmp_path, "explicit")
    explicit_info = place_and_route._merge_def_to_gds(
        **explicit_kwargs, output_dbu_um=0.001
    )
    assert explicit_info["output_dbu_um"] == pytest.approx(0.001)
    assert (
        Path(explicit_kwargs["out_path"]).read_bytes()
        == Path(default_kwargs["out_path"]).read_bytes()
    )


def test_gf180mcu_off_grid_geometry_is_refused(tmp_path):
    """A via cut on an odd 0.0005 unit (issue #1032's own fixture) cannot be
    halved: the error names the stored value, no GDS is written, and asking
    for the native dbu keeps it."""
    root = tmp_path / "install"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_via_tech_lef(tech_lef, database_microns=2000)
    _write_tiny_cell_lef(cell_lef, _CELL)
    gds_dir = root / _GF180MCU_VARIANT / "libs.ref" / _GF180MCU_CELL_LIBRARY / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds_at_dbu(
        gds_dir / f"{_GF180MCU_CELL_LIBRARY}.gds", _CELL, dbu=0.001
    )
    def_path = tmp_path / "design.def"
    _write_via_def(def_path, database_microns=2000, cell_name=_CELL)
    kwargs = {
        "def_path": str(def_path),
        "tech_lef": str(tech_lef),
        "cell_lef": str(cell_lef),
        "pdk_info": _fake_pdk_info(root, variant=_GF180MCU_VARIANT),
        "cell_library": _GF180MCU_CELL_LIBRARY,
        "hdl_toplevel": "top",
        "macros": [],
        "out_path": str(tmp_path / "out.gds"),
    }

    with pytest.raises(
        PlaceAndRouteError,
        match=r"cell 'VIA_VIA1_0' carries coordinate \(-141, -141\) dbu",
    ):
        place_and_route._merge_def_to_gds(**kwargs)
    assert not Path(kwargs["out_path"]).exists()

    info = place_and_route._merge_def_to_gds(**kwargs, output_dbu_um=0.0005)
    assert info["output_dbu_um"] == pytest.approx(0.0005)
    assert _read(kwargs["out_path"]).dbu == pytest.approx(0.0005)


def _build_gf180mcu_from_def_env(tmp_path, monkeypatch) -> Path:
    """A resolvable ``gf180mcuC`` install under ``$PDK_ROOT`` and the routed
    DEF: ``klt place-and-route --from-def``'s whole input."""
    _isolate_pdk(monkeypatch, tmp_path)
    root = tmp_path / "install"
    lib = root / _GF180MCU_VARIANT / "libs.ref" / _GF180MCU_CELL_LIBRARY
    for view in ("lef", "techlef", "gds"):
        (lib / view).mkdir(parents=True)
    tech = root / _GF180MCU_VARIANT / "libs.tech" / "klayout" / "tech"
    tech.mkdir(parents=True)
    _write_gf180mcu_tech_lef(lib / "techlef" / f"{_GF180MCU_CELL_LIBRARY}__nom.tlef")
    _write_gf180mcu_cell_lef(lib / "lef" / f"{_GF180MCU_CELL_LIBRARY}.lef")
    _write_gf180mcu_cell_gds(lib / "gds" / f"{_GF180MCU_CELL_LIBRARY}.gds")
    _write_gf180mcu_layer_map(tech / "gf180mcu.map")
    monkeypatch.setenv("PDK_ROOT", str(root))
    def_path = tmp_path / "top.def"
    _write_gf180mcu_def(def_path)
    return def_path


def _invoke_from_def(tmp_path, def_path: Path, name: str, **request) -> int:
    request_path = tmp_path / f"{name}.json"
    request_path.write_text(
        json.dumps(
            {
                "hdl_toplevel": "top",
                "pdk": {"cell_library": _GF180MCU_CELL_LIBRARY},
                "outputs": {"dir": name},
                **request,
            }
        ),
        encoding="utf-8",
    )
    return main(
        ["place-and-route", str(request_path), "--from-def", str(def_path)]
        + ["--format", "json"]
    )


def _from_def_report(capsys, tmp_path, def_path: Path, name: str, **request) -> dict:
    assert _invoke_from_def(tmp_path, def_path, name, **request) == 0
    return json.loads(capsys.readouterr().out)


def test_from_def_reports_the_required_stream_dbu(tmp_path, monkeypatch, capsys):
    """`--from-def` shares the merge, so `gds_dbu_um` reports 0.001 and the
    GDS is written at it; a request `output_dbu_um` still wins."""
    def_path = _build_gf180mcu_from_def_env(tmp_path, monkeypatch)

    report = _from_def_report(capsys, tmp_path, def_path, "default")
    assert report["gds_dbu_um"] == pytest.approx(0.001)
    assert _read(report["gds_path"]).dbu == pytest.approx(0.001)

    report = _from_def_report(
        capsys, tmp_path, def_path, "native", output_dbu_um=0.0005
    )
    assert report["gds_dbu_um"] == pytest.approx(0.0005)


@pytest.mark.parametrize(
    "target", [0.0010000001, 0.00016666667, 1e308, 5e-324, 0.0005 * 2**31]
)
def test_from_def_rejects_invalid_dbu_ratio_before_repairs(
    tmp_path, monkeypatch, capsys, target
):
    def_path = _build_gf180mcu_from_def_env(tmp_path, monkeypatch)
    assert _invoke_from_def(tmp_path, def_path, "bad_dbu", output_dbu_um=target) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err[captured.err.rindex("\n{") + 1 :])["error"]
    assert error["command"] == "place-and-route"
    assert "whole number" in error["message"]
    artifacts = tmp_path / "bad_dbu"
    progress = json.loads(
        (artifacts / "top_from_def_post_route_progress.json").read_text()
    )
    assert progress["status"] == "failed"
    assert progress["current_pass"] == "library_merge"
    assert [entry["pass"] for entry in progress["passes"]] == ["def_read"]
    assert not (artifacts / "top_from_def.gds").exists()


def _gf180mcu_full_flow_env(tmp_path, monkeypatch, **request_fields) -> str:
    """The full flow with a stubbed OpenROAD that commits a real routed
    gf180mcu DEF, over the install above, so the merge is the real one."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        _GF180MCU_VARIANT,
        cell_library=_GF180MCU_CELL_LIBRARY,
        corner="tt_025C_5v00",
    )
    lib = install_root / _GF180MCU_VARIANT / "libs.ref" / _GF180MCU_CELL_LIBRARY
    _write_gf180mcu_tech_lef(lib / "techlef" / f"{_GF180MCU_CELL_LIBRARY}__nom.tlef")
    _write_gf180mcu_cell_lef(lib / "lef" / f"{_GF180MCU_CELL_LIBRARY}.lef")
    _write_gf180mcu_cell_gds(lib / "gds" / f"{_GF180MCU_CELL_LIBRARY}.gds")
    tech = install_root / _GF180MCU_VARIANT / "libs.tech" / "klayout" / "tech"
    tech.mkdir(parents=True)
    _write_gf180mcu_layer_map(tech / "gf180mcu.map")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        hdl_toplevel="top",
        pdk={"cell_library": _GF180MCU_CELL_LIBRARY},
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
        outputs={"dir": "artifacts"},
        **request_fields,
    )
    request["floorplan"]["site"] = "GF018hv5v_green_sc9"
    request_path = _write_request(tmp_path / "request.json", request)
    routed = tmp_path / "routed.def"
    _write_gf180mcu_def(routed)
    _stub_openroad_success(monkeypatch, def_text=routed.read_text(encoding="utf-8"))
    return request_path


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize(
    ("request_fields", "expected_dbu"),
    [({}, 0.001), ({"output_dbu_um": 0.0005}, 0.0005)],
)
def test_full_flow_reports_the_stream_dbu(
    tmp_path, monkeypatch, request_fields, expected_dbu
):
    """The route stage's `gds_dbu_um` is gf180mcu's required 0.001 and its
    `gds_path` is written there; a request `output_dbu_um` still wins."""
    request_path = _gf180mcu_full_flow_env(tmp_path, monkeypatch, **request_fields)

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "route"
    assert report["gds_dbu_um"] == pytest.approx(expected_dbu)
    assert _read(report["gds_path"]).dbu == pytest.approx(expected_dbu)
