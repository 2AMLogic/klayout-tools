"""Place-and-route ``request.macros[]`` ``$PDK_ROOT`` and unset-``$VAR`` tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import pdk as pdk_module
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_macros_pdk_root import (
    _CORNER_SS,
    _CORNER_TT,
    _populate_pdk_macros,
    _token_entry,
    _wire_pdk_mode,
    _write_json,
)
from test_place_and_route import _base_request as _pnr_base_request
from test_place_and_route import _make_pdk_install as _pnr_make_pdk
from test_place_and_route import _stub_merge_def_to_gds
from test_place_and_route import _stub_openroad_success as _pnr_stub_openroad
from test_place_and_route_def_drcfill import (
    _write_cell_gds,
    _write_cell_lef,
    _write_def,
    _write_layer_map,
    _write_tech_lef,
)
from test_place_and_route_from_def import _fail_if_openroad_invoked

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _setup_pnr_env(
    tmp_path: Path,
    monkeypatch,
    macros: list[dict],
    *,
    mode: str,
    target_stage: str = "floorplan",
    rebuild_corners: list[str] | None = None,
):
    _isolate_pdk(monkeypatch, tmp_path)
    pdk_root = tmp_path / "pdk"
    corners = rebuild_corners or [_CORNER_TT]
    for corner in corners:
        _pnr_make_pdk(pdk_root, "sky130A", corner=corner)
    files = _populate_pdk_macros(pdk_root, corners=tuple(corners))
    _wire_pdk_mode(tmp_path, monkeypatch, pdk_root, _pnr_make_pdk, mode)
    (tmp_path / "gcd_synth.v").write_text("// fake mapped netlist\n")
    overrides: dict = {"target_stage": target_stage, "macros": macros}
    if rebuild_corners is not None:
        overrides["pdk"] = {
            "cell_library": "sky130_fd_sc_hd",
            "rebuild_corners": rebuild_corners,
        }
    return (
        _write_json(tmp_path / "request.json", _pnr_base_request(**overrides)),
        pdk_root,
        files,
    )


@pytest.mark.parametrize("mode", ["explicit", "find_pdk_fallback", "conflict"])
@pytest.mark.parametrize("lib_key", ["lib", "liberty"])
def test_place_and_route_resolves_pdk_root_macro_paths(
    tmp_path, monkeypatch, mode, lib_key
):
    entry = _token_entry(
        lib_key=lib_key,
        include_bb=False,
        extra={"instance": "u_sram", "x_um": 5, "y_um": 5},
    )
    req_path, pdk_root, files = _setup_pnr_env(
        tmp_path, monkeypatch, [entry], mode=mode, target_stage="route"
    )
    _pnr_stub_openroad(monkeypatch)
    seen_macros: list[dict] = []

    def fake_merge(**kwargs):
        seen_macros.extend(kwargs["macros"])
        out = Path(kwargs["out_path"])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"\x00")
        return {
            "path": None,
            "resolution": "stub",
            "output_dbu_um": 0.001,
            "def_net_names": {"status": "skipped", "matched": 0},
            "min_area_repair": {"status": "skipped", "repaired": 0},
            "via_pad_trim": {"status": "skipped", "trimmed": 0},
            "power_stack_repair": {"status": "skipped", "repaired": 0},
            "m4_grid_repair": {"status": "skipped", "repaired": 0},
            "pin_conductor": {"status": "skipped"},
        }

    monkeypatch.setattr(place_and_route, "_merge_def_to_gds", fake_merge)

    kwargs = {"pdk_root": str(pdk_root)} if mode in ("explicit", "conflict") else {}
    report = run_place_and_route(req_path, **kwargs)

    m = report["macros"][0]
    assert m["lef"] == str(files["lef"])
    assert m["lib"][_CORNER_TT] == str(files[f"lib:{_CORNER_TT}"])
    assert seen_macros[0]["gds"] == str(files["gds"])


def test_place_and_route_rebuild_corners_resolves_and_fails_once_on_unset_var(
    tmp_path, monkeypatch, capsys
):
    corners = [_CORNER_TT, _CORNER_SS]
    entry = _token_entry(
        corners=tuple(corners),
        include_bb=False,
        extra={"instance": "u_sram", "x_um": 5, "y_um": 5},
    )
    req_path, pdk_root, files = _setup_pnr_env(
        tmp_path, monkeypatch, [entry], mode="explicit", rebuild_corners=corners
    )
    _pnr_stub_openroad(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(req_path, pdk_root=str(pdk_root))
    assert [u["status"] for u in report["corner_runs"]] == ["ok", "ok"]
    assert report["corner_runs"][1]["macros"][0]["lib"][_CORNER_SS] == str(
        files[f"lib:{_CORNER_SS}"]
    )

    monkeypatch.setenv("KLT_EXP_PNR", str(files["gds"].parent))
    mixed = json.loads(Path(req_path).read_text())
    mixed["macros"] = [
        {
            "instance": "u_sram",
            "lef": str(files["lef"].relative_to(tmp_path)),
            "gds": "$KLT_EXP_PNR/sram_8x8.gds",
            "liberty": {"default": str(files[f"lib:{_CORNER_TT}"])},
            "x_um": 5,
            "y_um": 5,
        }
    ]
    _write_json(Path(req_path), mixed)
    mixed_report = run_place_and_route(req_path, pdk_root=str(pdk_root))
    assert [u["status"] for u in mixed_report["corner_runs"]] == ["ok", "ok"]

    monkeypatch.delenv("UNSET_PNR_VAR", raising=False)
    bad = json.loads(Path(req_path).read_text())
    bad["macros"] = [
        {"instance": "u_sram", "lef": "${UNSET_PNR_VAR}/sram.lef", "x_um": 5, "y_um": 5}
    ]
    _write_json(Path(req_path), bad)
    _fail_if_openroad_invoked(monkeypatch)
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.macros\[0\]\.lef.*unset environment variable \$UNSET_PNR_VAR",
    ):
        run_place_and_route(req_path, pdk_root=str(pdk_root))

    cmd = ["place-and-route", req_path, "--pdk-root", str(pdk_root), "--format", "json"]
    # The library calls above print their warnings straight to stderr.
    capsys.readouterr()
    assert main(cmd) == 1
    err = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "request.macros[0].lef" in err
    assert "unset environment variable $UNSET_PNR_VAR" in err


@pytest.mark.parametrize("mode", ["explicit", "find_pdk_fallback", "conflict"])
def test_place_and_route_from_def_resolves_pdk_root_macros(
    tmp_path, monkeypatch, capsys, mode
):
    pytest.importorskip("klayout.db")
    _isolate_pdk(monkeypatch, tmp_path)
    pdk_root = tmp_path / "pdk"
    variant, cell = pdk_root / "asap7", "testcell"
    lib = variant / "libs.ref" / cell
    for sub in ("lef", "techlef", "gds"):
        (lib / sub).mkdir(parents=True)
    klayout_tech = variant / "libs.tech" / "klayout" / "tech"
    klayout_tech.mkdir(parents=True)
    _write_tech_lef(lib / "techlef" / f"{cell}__nom.tlef")
    _write_cell_lef(lib / "lef" / f"{cell}.lef", cell)
    _write_cell_gds(lib / "gds" / f"{cell}.gds", cell)
    _write_layer_map(klayout_tech / "asap7.map")

    macro_dir = variant / "libs.ref" / "macros"
    for sub in ("lef", "gds"):
        (macro_dir / sub).mkdir(parents=True)
    macro_lef = macro_dir / "lef" / "blk.lef"
    macro_gds = macro_dir / "gds" / "blk.gds"
    _write_cell_lef(macro_lef, "blk")
    _write_cell_gds(macro_gds, "blk")

    if mode == "find_pdk_fallback":
        empty = tmp_path / "empty_store"
        (empty / "aaa_empty" / "libs.tech").mkdir(parents=True)
        monkeypatch.setattr(pdk_module, "STORE_DIRS", [str(empty), str(pdk_root)])
    elif mode == "conflict":
        monkeypatch.setenv("PDK_ROOT", str(tmp_path / "wrong_pdk"))

    def_path = tmp_path / "top.def"
    _write_def(def_path, cell)
    def_path.write_text(
        def_path.read_text()
        .replace("COMPONENTS 1 ;", "COMPONENTS 2 ;")
        .replace(
            "END COMPONENTS", "- u_blk blk + PLACED ( 2000 0 ) N ;\nEND COMPONENTS"
        )
    )
    req_path = _write_json(
        tmp_path / "request.json",
        {
            "hdl_toplevel": "top",
            "pdk": {"cell_library": cell},
            "macros": [
                {
                    "instance": "u_blk",
                    "lef": "$PDK_ROOT/asap7/libs.ref/macros/lef/blk.lef",
                    "gds": "${PDK_ROOT}/asap7/libs.ref/macros/gds/blk.gds",
                    "x_um": 2,
                    "y_um": 0,
                }
            ],
        },
    )
    _fail_if_openroad_invoked(monkeypatch)

    cmd = ["place-and-route", req_path, "--from-def", str(def_path), "--format", "json"]
    if mode in ("explicit", "conflict"):
        cmd.extend(["--pdk-root", str(pdk_root)])
    assert main(cmd) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["from_def"]["macro_lefs"] == [str(macro_lef)]
    assert report["from_def"]["macro_gds"] == [str(macro_gds)]

    if mode == "explicit":
        monkeypatch.delenv("UNSET_MERGE_VAR", raising=False)
        bad = json.loads(Path(req_path).read_text())
        bad["macros"][0]["gds"] = "$UNSET_MERGE_VAR/blk.gds"
        _write_json(Path(req_path), bad)
        assert main(cmd) == 1
        err = json.loads(capsys.readouterr().err)["error"]["message"]
        assert "request.macros[0].gds" in err
        assert "unset environment variable $UNSET_MERGE_VAR" in err
