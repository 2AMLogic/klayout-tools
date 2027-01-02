"""``m4_grid_repair.left_by_class`` through the two CLI paths that report it
(issue #12571): ``klt place-and-route --from-def`` and the route stage with
OpenROAD stubbed, both running the real DEF -> GDS merge.

The install is the asap7-shaped one of
``tests/test_place_and_route_asap7_stream_dbu.py`` with M3-M5 and the V3/V4
cuts added to its layer map and tech LEF. The DEF adds four nets drawn the
way the in-repo routed DEF draws net ``y``
(``tests/fixtures/place_and_route_drcfill/routed.def``): a vertical M3 wire
and a vertical M5 wire joined by ``VIA34`` and ``VIA45`` at one point, with
an M4 patch ``RECT`` and no M4 wire. One point is on an M4 track (12 + 48k
nm); the other three are 36, 24 and 12 nm past one. The unit and deck tiers
are in ``tests/test_place_and_route_m4_grid_left_classes.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools.place_and_route_v3_landing import v3_landing_report
from test_place_and_route import (
    _base_request,
    _stub_openroad_success,
    _write,
    _write_request,
    run_place_and_route,
)
from test_place_and_route_asap7_stream_dbu import (
    _LAYER_MAP,
    _LIBRARY,
    _ROUTED_DEF,
    _build_install,
)
from test_place_and_route_asap7_stream_dbu_flow import _from_def_report

#: M3-M5 and their cuts, in the layer map's own line format.
_UPPER_MAP = (
    "M3\t\tNET\t\t30\t\t0\n"
    "V3\t\tVIA\t\t35\t\t0\n"
    "M4\t\tNET\t\t40\t\t0\n"
    "V4\t\tVIA\t\t45\t\t0\n"
    "M5\t\tNET\t\t50\t\t0\n"
)

#: The two cut layers and the vias a stack places: an 18 nm V3 and a 24 nm
#: V4, each 24 nm high, on a 24 nm-high M4 landing.
_UPPER_LEF = (
    "LAYER V3\n  TYPE CUT ;\nEND V3\n"
    "LAYER V4\n  TYPE CUT ;\nEND V4\n"
    "VIA VIA34 DEFAULT\n"
    "  LAYER M3 ; RECT -0.009 -0.012 0.009 0.012 ;\n"
    "  LAYER V3 ; RECT -0.009 -0.012 0.009 0.012 ;\n"
    "  LAYER M4 ; RECT -0.023 -0.012 0.023 0.012 ;\n"
    "END VIA34\n"
    "VIA VIA45 DEFAULT\n"
    "  LAYER M4 ; RECT -0.023 -0.012 0.023 0.012 ;\n"
    "  LAYER V4 ; RECT -0.012 -0.012 0.012 0.012 ;\n"
    "  LAYER M5 ; RECT -0.012 -0.023 0.012 0.023 ;\n"
    "END VIA45\n"
)

#: Stack centres in DEF units (nm), 300 nm apart in x: on the M4 track at
#: 12 + 44 * 48, then 36, 24 and 12 nm past the tracks at 2124, 2172 and
#: 2220.
_STACK_YS = (2124, 2160, 2196, 2232)

_EXPECTED = {
    "status": "violations",
    "reason": None,
    "patches": 0,
    "targets": 3,
    "repaired": 0,
    "left": 3,
    "left_by_class": {
        "v3_v4_stack": 3,
        "v3_only": 0,
        "neighbour_spacing": 0,
        "other": 0,
    },
    "v3_landing_check": v3_landing_report("clean"),
}


def _stack_net(name: str, x: int, y: int) -> str:
    return (
        f"- {name} + USE SIGNAL\n"
        f"  + ROUTED M5 ( {x} {y - 1000} ) ( * {y} )\n"
        f"    NEW M3 ( {x} {y} ) ( * {y + 1044} )\n"
        f"    NEW M3 ( {x} {y} ) VIA34\n"
        f"    NEW M4 ( {x} {y} ) VIA45\n"
        f"    NEW M4 ( {x} {y} ) RECT ( -61 -12 0 12 ) ;\n"
    )


def _stacked_def() -> str:
    nets = "".join(
        _stack_net(f"s{i}", 2276 + 300 * i, y) for i, y in enumerate(_STACK_YS)
    )
    text = _ROUTED_DEF.replace("NETS 3 ;", f"NETS {3 + len(_STACK_YS)} ;")
    text = text.replace("END NETS\n", nets + "END NETS\n")
    assert text.count("VIA34") == len(_STACK_YS)
    return text


def _install_with_stacks(tmp_path: Path, **build) -> dict[str, object]:
    """The asap7-shaped install with M3-M5 mapped and the stacked DEF in
    place of the fixture's own."""
    kwargs = _build_install(tmp_path, **build)
    tech_lef = Path(kwargs["tech_lef"])
    text = tech_lef.read_text(encoding="utf-8")
    assert text.endswith("END LIBRARY\n")
    tech_lef.write_text(
        text.removesuffix("END LIBRARY\n") + _UPPER_LEF + "END LIBRARY\n",
        encoding="utf-8",
    )
    klayout_dir = Path(kwargs["pdk_info"]["assets"]["klayout"])
    (klayout_dir / "tech" / "asap7.map").write_text(
        _LAYER_MAP + _UPPER_MAP, encoding="utf-8"
    )
    Path(kwargs["def_path"]).write_text(_stacked_def(), encoding="utf-8")
    return kwargs


def test_from_def_reports_the_stacks_it_leaves(tmp_path, monkeypatch, capsys):
    _isolate_pdk(monkeypatch, tmp_path)
    kwargs = _install_with_stacks(tmp_path)
    monkeypatch.setenv("PDK_ROOT", kwargs["pdk_info"]["root"])

    report = _from_def_report(capsys, tmp_path, Path(kwargs["def_path"]), "out")

    assert report["stage_reached"] == "merge"
    assert report["m4_grid_repair"] == _EXPECTED


@pytest.mark.usefixtures("real_build_identity_git")
def test_route_stage_reports_the_stacks_it_leaves(tmp_path, monkeypatch):
    _isolate_pdk(monkeypatch, tmp_path)
    kwargs = _install_with_stacks(tmp_path, with_lib=True)
    monkeypatch.setenv("PDK_ROOT", kwargs["pdk_info"]["root"])
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        hdl_toplevel="top",
        pdk={"cell_library": _LIBRARY, "corner": "TT"},
        io={"layer_h": "M4", "layer_v": "M5"},
        outputs={"dir": "artifacts"},
    )
    request["floorplan"]["site"] = "asap7sc7p5t"
    request["library"] = {
        "cts_buffer": "nfin3cell",
        "route_layers": {"low": "M2", "high": "M5"},
    }
    request_path = _write_request(tmp_path / "request.json", request)
    _stub_openroad_success(monkeypatch, def_text=_stacked_def())

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "route"
    assert report["m4_grid_repair"] == _EXPECTED
