"""``klt place-and-route`` hands a container launcher the directories of
request-supplied inputs outside the working directory (issue #10205).

Layout under test, the one the issue reported::

    work/
      views/sram_8x8.lef, views/sram_8x8_tt_025C_1v80.lib   # the macro views
      layout/sram_8x8.gds                                    # host-side merge only
      route/request.json, route/gcd_synth.v                  # the request

Launched from ``work/route`` the views are under no mount a container
wrapper has, so every OpenROAD launch must name their directory in
``KLT_OPENROAD_INPUT_DIRS``; launched from ``work`` the launches carry the
same value and the wrapper finds it already under ``$PWD``. Native OpenROAD
reads the same paths from either directory, which the stubbed engine here
stands in for.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import _openroad_engine as engine
from klayout_tools import _openroad_input_mounts as mounts
from klayout_tools import place_and_route
from klayout_tools.place_and_route import run_place_and_route
from test_macros import _write_macro_lef, _write_macro_lib
from test_macros_pdk_root import _CORNER_TT, _write_json
from test_place_and_route import _base_request as _pnr_base_request
from test_place_and_route import _make_pdk_install as _pnr_make_pdk
from test_place_and_route import _stub_merge_def_to_gds
from test_place_and_route import _stub_openroad_success as _pnr_stub_openroad

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize("launch_from", ["route", "work"])
def test_macro_views_in_a_sibling_directory_are_handed_to_the_launcher(
    tmp_path, monkeypatch, launch_from
):
    _isolate_pdk(monkeypatch, tmp_path)
    pdk_root = tmp_path / "pdk"
    _pnr_make_pdk(pdk_root, "sky130A", corner=_CORNER_TT)

    work = tmp_path / "work"
    views, layout, route = work / "views", work / "layout", work / "route"
    for directory in (views, layout, route):
        directory.mkdir(parents=True)
    lef = _write_macro_lef(views / "sram_8x8.lef")
    lib = _write_macro_lib(views / f"sram_8x8_{_CORNER_TT}.lib")
    gds = layout / "sram_8x8.gds"
    gds.write_bytes(b"\x00\x06\x00\x02\x02\x58")
    (route / "gcd_synth.v").write_text("// fake mapped netlist\n")
    request = _pnr_base_request(
        target_stage="route",
        macros=[
            {
                "instance": "u_sram",
                "lef": "../views/sram_8x8.lef",
                "gds": "../layout/sram_8x8.gds",
                "lib": {_CORNER_TT: f"../views/sram_8x8_{_CORNER_TT}.lib"},
                "x_um": 5,
                "y_um": 5,
            }
        ],
    )
    request_path = _write_json(route / "request.json", request)

    _pnr_stub_openroad(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    launches: dict[str, list[str]] = {}
    real_popen = engine.Popen

    def popen(argv, **kwargs):
        value = kwargs["env"].get(mounts.INPUT_DIRS_ENV)
        launches[Path(argv[-1]).name] = (value or "").split("\n")
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(engine, "Popen", popen)

    cwd = route if launch_from == "route" else work
    monkeypatch.chdir(cwd)
    report = run_place_and_route(
        os.path.relpath(request_path, cwd), pdk_root=str(pdk_root)
    )

    assert report["macros"][0]["lef"] == str(lef)
    assert report["macros"][0]["lib"] == {_CORNER_TT: str(lib)}
    assert [stage["name"] for stage in report["stages"]] == list(
        place_and_route.STAGE_ORDER
    )

    # Every launch -- four stages, the corner sweep -- names the sibling
    # directory holding the macro LEF and the corner's macro Liberty, and
    # never the GDS directory (the DEF->GDS merge reads it on the host).
    assert len(launches) > len(place_and_route.STAGE_ORDER)
    for name, directories in launches.items():
        assert str(views) in directories, name
        assert str(layout) not in directories, name
    floorplan = launches["pnr_gcd_floorplan.tcl"]
    assert str(route) in floorplan  # the netlist
    assert str(pdk_root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "lef") in (
        floorplan
    )
    # The Tcl names the same absolute paths the launcher is handed.
    script = (route / ".klt" / "place-and-route" / "pnr_gcd_floorplan.tcl").read_text()
    assert f"read_lef {lef}" in script.splitlines()
    assert f"read_liberty {lib}" in script.splitlines()
    assert str(gds) not in script
