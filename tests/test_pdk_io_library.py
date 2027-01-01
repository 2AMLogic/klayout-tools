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
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)
from test_post_route_sta import _setup_success_env as sta_env
from test_post_route_sta import _stub_openroad_success as stub_sta_openroad

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CORE = "sky130_fd_sc_hd"
_TT = "tt_025C_1v80"
_SS = "ss_100C_1v60"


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


def _pad_views(tmp_path, files):
    pads = tmp_path / "install" / "sky130A" / "libs.ref" / "pads"
    (pads / "lef").mkdir(parents=True)
    (pads / "lef" / "pads.lef").write_text("MACRO p\n CLASS PAD ;\nEND p\n")
    (pads / "lib").mkdir()
    for name, text in files.items():
        (pads / "lib" / name).write_text(text)
    return pads / "lib"


def test_resume_reruns_route_when_a_sweep_pad_deck_fragment_changes(
    tmp_path, monkeypatch
):
    """Only the sweep reads this deck, and only its included file changes."""
    (tmp_path / ".git").mkdir()
    path = _setup_success_env(
        tmp_path,
        monkeypatch,
        outputs={"dir": "artifacts"},
        pdk={
            "cell_library": _CORE,
            "corner": _TT,
            "sweep_corners": [_TT, _SS],
            "io_library": {"name": "pads", "lib": {_SS: ["pads_ss.lib"]}},
        },
    )
    _make_pdk_install(tmp_path / "install", "sky130A", corner=_SS)
    _pad_views(tmp_path, {"pads_ss.lib": "library (pads) { include_file (c.lib); }"})
    monkeypatch.chdir(tmp_path)
    fragment = tmp_path / "c.lib"
    fragment.write_text("cell (p) {}")
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)
    run_place_and_route(path)
    same = run_place_and_route(path, resume=True)
    assert same["resume"]["resumed_stages"] == ["floorplan", "place", "cts", "route"]
    fragment.write_text("cell (q) {}")
    changed = run_place_and_route(path, resume=True)
    assert changed["resume"]["resumed_stages"] == ["floorplan", "place", "cts"]


def _committed_sta_report(tmp_path, monkeypatch, capsys, *, corners, io_library):
    pdk = {"cell_library": _CORE, "io_library": io_library}
    pdk.update({"corners": corners} if len(corners) > 1 else {"corner": corners[0]})
    path = sta_env(tmp_path, monkeypatch, pdk=pdk)
    for corner in corners[1:]:
        _make_pdk_install(tmp_path / "install", "sky130A", corner=corner)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "c.lib").write_text("cell (p) {}")
    deck = "library (pads) { include_file (c.lib); }"
    lib = _pad_views(tmp_path, {f"pads__{c}.lib": deck for c in corners})
    stub_sta_openroad(monkeypatch)
    assert main(["sta", path, "--format", "json"]) == 0
    committed = tmp_path / "committed.json"
    committed.write_text(capsys.readouterr().out)
    argv = ["sta", path, "--check", str(committed), "--format", "json"]

    def check():
        code = main(argv)
        out, err = capsys.readouterr()
        result = json.loads(out or err)
        drifted = [c["field"] for c in result.get("checks", []) if not c["match"]]
        return code, result, drifted

    return committed, lib, check


@pytest.mark.parametrize("corners", [[_TT], [_TT, _SS]])
@pytest.mark.parametrize("explicit", [True, False])
def test_sta_check_covers_the_pad_liberty(
    tmp_path, monkeypatch, capsys, corners, explicit
):
    selector: dict = {"name": "pads"}
    if explicit:
        selector["lib"] = {c: [f"pads__{c}.lib"] for c in corners}
    committed, lib, check = _committed_sta_report(
        tmp_path, monkeypatch, capsys, corners=corners, io_library=selector
    )
    report = json.loads(committed.read_text())
    entry = report["corners"][-1] if len(corners) > 1 else report
    name = f"pads__{corners[-1]}.lib"
    assert list(entry["io_library"]["liberty_content_hashes"]) == [name]
    prefix = f"corners[{corners[-1]}]." if len(corners) > 1 else ""
    field = f"{prefix}io_library.liberty_content_hashes[{name}]"

    code, result, _ = check()
    assert (code, result["status"]) == (0, "match")
    assert field in [c["field"] for c in result["checks"]]

    (tmp_path / "c.lib").write_text("cell (q) {}")
    code, result, drifted = check()
    assert result["status"] == "drifted" and field in drifted
    (tmp_path / "c.lib").write_text("cell (p) {}")

    (lib / name).rename(lib / "moved.lib")
    code, result, drifted = check()
    assert code != 0
    if explicit:
        assert name in result["error"]["message"]
    else:
        assert result["status"] == "drifted" and drifted == [field]
