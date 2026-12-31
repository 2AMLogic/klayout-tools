"""Installed I/O views are library inputs, independent of placed hard macros."""

import json
from pathlib import Path

import pytest

from klayout_tools import pdk_io_library as io
from klayout_tools.cli import main
from klayout_tools.place_and_route import run_place_and_route
from test_functional_verification_pdk import (
    _make_verilog_view,
    _pdk_request,
    _view,
)
from test_functional_verification_pdk import work as work
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_post_route_sta import _setup_success_env as sta_env

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CORE = "sky130_fd_sc_hd"
_TT = "tt_025C_1v80"


@pytest.mark.parametrize(
    "selector",
    [
        None,
        [],
        {"name": ""},
        {"name": _CORE},
        {"name": "../other"},
        {"name": "pads", "lef": "pad.lef"},
        {"name": "pads", "lib": []},
        {"name": "pads", "lib": {"tt": []}},
        {"name": "pads", "lib": {"tt": "x.lib"}},
        {"name": "pads", "lib": {"tt": ["../x.lib"]}},
    ],
)
def test_invalid_library_selection(selector):
    with pytest.raises(ValueError, match=r"request.pdk.io_library"):
        io.io_library({"cell_library": _CORE, "io_library": selector}, ValueError)


def test_installed_views_and_corner_resolution(tmp_path):
    spec = io.IoLibrary("pads", {"slow": ["pad_ss_1v65_3v3.lib"]})
    info = {"variant": "demo", "assets": {"libs_ref": str(tmp_path)}}
    directory = tmp_path / "pads"
    lef = directory / "lef"
    lef.mkdir(parents=True)
    with pytest.raises(ValueError, match="pads.*LEF"):
        io.physical_views(spec, info, ValueError)
    for name in ["pads__z.lef", "pads__a.lef", "other__a.lef"]:
        (lef / name).touch()
    views = io.physical_views(spec, info, ValueError)
    assert views.lefs == (str(lef / "pads__a.lef"), str(lef / "pads__z.lef"))
    (lef / "pads.lef").touch()
    assert io.physical_views(spec, info, ValueError).lefs == (str(lef / "pads.lef"),)
    with pytest.raises(ValueError, match="pads.*no GDS"):
        views.gds(ValueError)
    (directory / "gds").mkdir()
    (directory / "gds" / "pads.gds").touch()
    assert views.gds(ValueError) == str(directory / "gds" / "pads.gds")
    assert views.liberties("fast", ValueError) == []
    with pytest.raises(ValueError, match="pads.*pad_ss_1v65_3v3.lib.*slow"):
        views.liberties("slow", ValueError)
    lib = directory / "lib"
    lib.mkdir()
    for name in ("pads__fast.lib", "pad_ss_1v65_3v3.lib"):
        (lib / name).touch()
    assert views.liberties("fast", ValueError) == [str(lib / "pads__fast.lib")]
    assert views.liberties("slow", ValueError) == [str(lib / "pad_ss_1v65_3v3.lib")]


@pytest.mark.parametrize(
    ("command", "setup"), [("place-and-route", _setup_success_env), ("sta", sta_env)]
)
def test_missing_physical_library_is_a_named_cli_error(
    tmp_path, monkeypatch, capsys, command, setup
):
    path = setup(
        tmp_path,
        monkeypatch,
        pdk={"cell_library": _CORE, "io_library": {"name": "missing_io"}},
    )
    assert main([command, path, "--format", "json"]) == 1
    assert "missing_io" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_functional_verification_refuses_missing_library(work, capsys):
    tmp, _ = work
    path = _pdk_request(tmp, io_library={"name": "missing_io"})
    assert main(["functional-verification", path, "--format", "json"]) == 1
    assert "missing_io" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_shared_simulator_primitive_is_compiled_once(work):
    from klayout_tools.functional_verification_pdk import (
        merge_pdk_input,
        resolve_pdk_cell_models,
    )

    tmp, _ = work
    core = _view(tmp)
    pads = _make_verilog_view(core.parents[2], "pads", primitives=False)
    (pads / "primitives.v").symlink_to(core / "primitives.v")
    request = json.loads(
        Path(_pdk_request(tmp, io_library={"name": "pads"})).read_text()
    )
    selection = merge_pdk_input(request, str(tmp), None, None)
    models, _ = resolve_pdk_cell_models(selection)
    assert list(map(Path, models)) == [
        core / "primitives.v",
        core / f"{_CORE}.v",
        pads / "pads.v",
    ]


def test_offline_route_reads_io_library_and_keeps_macros_empty(tmp_path, monkeypatch):
    path = _setup_success_env(
        tmp_path,
        monkeypatch,
        post_route_spef=True,
        pdk={
            "cell_library": _CORE,
            "corner": _TT,
            "sweep_corners": [_TT],
            "io_library": {"name": "pads"},
        },
    )
    pads = tmp_path / "install" / "sky130A" / "libs.ref" / "pads"
    (pads / "lef").mkdir(parents=True)
    lef = pads / "lef" / "pads.lef"
    lef.write_text("MACRO p\n CLASS PAD ;\nEND p\nMACRO q\n CLASS PAD ;\nEND q\n")
    (pads / "lib").mkdir()
    lib = pads / "lib" / f"pads__{_TT}.lib"
    lib.write_text("library (pads) { cell (p) {} }")
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    extractions = _stub_run_extract_for_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(path)
    out = Path(report["def_path"]).parent
    fp = (out / "pnr_gcd_floorplan.tcl").read_text()
    assert fp.index(f"read_lef {lef}") < fp.index("link_design")
    assert "place_macro " not in fp
    assert report["macros"] == []
    assert str(lef) in extractions[0]["abstract_cell_lef_paths"]
    assert {"p", "q"} <= set(extractions[0]["abstract_cell_patterns"])
    for stage in ["floorplan", "place", "cts", "route"]:
        assert f"read_liberty {lib}" in (out / f"pnr_gcd_{stage}.tcl").read_text()
    assert (
        f"read_liberty -corner {_TT} {lib}"
        in (out / "pnr_gcd_route_corners.tcl").read_text()
    )


def test_merge_from_def_reads_drawn_io_master(tmp_path, monkeypatch):
    import klayout.db as kdb

    from klayout_tools.place_and_route_merge_only import run_merge_from_def
    from test_place_and_route_from_def import (
        _build_env,
        _write_cell_gds,
        _write_cell_lef,
    )

    request, routed = map(Path, _build_env(tmp_path, monkeypatch))
    pdk_dir = tmp_path / "install/asap7/libs.ref/pads"
    lef = pdk_dir / "lef/pads.lef"
    gds = pdk_dir / "gds/pads.gds"
    lef.parent.mkdir(parents=True)
    gds.parent.mkdir()
    _write_cell_lef(lef, "bond")
    _write_cell_gds(gds, "bond")
    fields = json.loads(request.read_text())
    fields["pdk"]["io_library"] = {"name": "pads"}
    request.write_text(json.dumps(fields))
    routed.write_text(
        routed.read_text()
        .replace("COMPONENTS 1 ;", "COMPONENTS 2 ;")
        .replace(
            "END COMPONENTS", "- io1 bond + FIXED ( 2000 100 ) N ;\nEND COMPONENTS"
        )
    )
    report = run_merge_from_def(str(request), str(routed), pdk_variant="asap7")
    assert report["from_def"]["io_lefs"] == [str(lef)]
    assert report["from_def"]["io_gds"] == str(gds)
    layout = kdb.Layout()
    layout.read(report["gds_path"])
    pad = layout.cell("bond")
    assert pad.dbbox().width() == pytest.approx(0.54)
    assert pad.dbbox().height() == pytest.approx(2.7)
