"""``klt place-and-route --from-def`` reports the ASAP7 ``V3.M4.AUX.2``
landing check (issue #12601), and the packaged deck agrees with it.

The synthetic install of ``test_place_and_route_from_def.py`` with the
M3/V3/M4/V4/M5 mapping of ``test_place_and_route_power_stack.py``, driven
through the public CLI: a VIA34 + VIA45 pair under a top-level M4 pad, for
the two tall pads of the report, the two 24 nm controls, the single-edge
pad, and all four stacks in one merge. Two tiers:

- the response: the check's counts beside grid accounting that still adds
  up, the warning, the text rendering, and the ``route`` stage carrying
  the same report;
- a **differential oracle** gated on the ``klayout`` binary: the unchanged
  packaged deck over the GDS each run wrote must report the rule's markers
  on exactly the cuts the check counted.

The check's own unit tests are in ``test_place_and_route_v3_landing.py``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_v3_landing import RULE, v3_landing_warnings
from test_place_and_route import _setup_success_env, _stub_openroad_success
from test_place_and_route_def_drcfill import _write_cell_gds, _write_cell_lef
from test_place_and_route_from_def import _build_env as _build_env_without_m4
from test_place_and_route_m4_grid import M4, V3, _Builder
from test_place_and_route_v3_landing import _stack

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None,
    reason="klayout binary is not installed on this machine",
)

_CELL = "testcell"

#: The stack's own cuts and pads, as half extents in nm around the via
#: origin: VIA34 is 18 x 34 on M3, 18 x 24 on V3 and 40 x 24 on M4; VIA45
#: is 46 x 24 on M4, 24 x 24 on V4 and 24 x 46 on M5.
_VIAS = (
    "- VIA34 + RECT M3 ( -9 -17 ) ( 9 17 ) + RECT V3 ( -9 -12 ) ( 9 12 )"
    " + RECT M4 ( -20 -12 ) ( 20 12 ) ;\n"
    "- VIA45 + RECT M4 ( -23 -12 ) ( 23 12 ) + RECT V4 ( -12 -12 ) ( 12 12 )"
    " + RECT M5 ( -12 -23 ) ( 12 23 ) ;\n"
)

#: One stack is ``(x, y, pad)``: the via pair's centre and the top-level M4
#: rectangle drawn over it (``None`` for a bare 24 nm landing), in nm.
_TALL_46 = (972, 1068, (949, 1045, 995, 1091))
_TALL_55 = (972, 1068, (949, 1045, 1004, 1091))
_ON_TRACK = (972, 1068, None)
_OFF_TRACK = (972, 1104, None)
_SINGLE_EDGE = (972, 1068, (949, 1056, 995, 1128))

#: Case -> (stacks, grid ``(targets, repaired, left)``, affected cuts as the
#: nm box of each V3, deck markers). A tall pad keeps both horizontal edges
#: of its V3 inside the M4; the single-edge pad shares the cut's lower edge.
_CASES = {
    "tall_46": ([_TALL_46], (1, 1, 0), [(963, 1056, 981, 1080)], 2),
    "tall_55": ([_TALL_55], (1, 1, 0), [(963, 1056, 981, 1080)], 2),
    "on_track": ([_ON_TRACK], (0, 0, 0), [], 0),
    "off_track": ([_OFF_TRACK], (1, 0, 1), [], 0),
    "single_edge": ([_SINGLE_EDGE], (0, 0, 0), [(963, 1056, 981, 1080)], 1),
    # All four rows of the issue's table 576 nm apart: the markers fall on
    # the two repaired targets, and the off-track control is the one left.
    "mixed": (
        [
            _TALL_46,
            (1548, 1068, (1525, 1045, 1580, 1091)),
            (2124, 1068, None),
            (2700, 1104, None),
        ],
        (3, 2, 1),
        [(963, 1056, 981, 1080), (1539, 1056, 1557, 1080)],
        4,
    ),
}


def _write_tech_lef(path: Path) -> None:
    routing = (
        ("M1", "HORIZONTAL"),
        ("M2", "VERTICAL"),
        ("M3", "VERTICAL"),
        ("M4", "HORIZONTAL"),
        ("M5", "VERTICAL"),
    )
    layers = "".join(
        f"LAYER {name}\n  TYPE ROUTING ;\n  DIRECTION {direction} ;\n"
        f"  WIDTH 0.018 ;\nEND {name}\n"
        for name, direction in routing
    )
    cuts = "".join(f"LAYER {name}\n  TYPE CUT ;\nEND {name}\n" for name in ("V3", "V4"))
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n"
        "MANUFACTURINGGRID 0.001 ;\n"
        "SITE asap7sc7p5t\n  SYMMETRY Y ;\n  CLASS CORE ;\n"
        "  SIZE 0.54 BY 2.7 ;\nEND asap7sc7p5t\n" + layers + cuts + "END LIBRARY\n",
        encoding="utf-8",
    )


def _write_layer_map(path: Path) -> None:
    """The M3/V3/M4/V4/M5 mapping of ``test_place_and_route_power_stack``."""
    path.write_text(
        "M1 NET,SPNET,VIA 19 0\n"
        "M3 NET,SPNET,VIA 30 0\n"
        "V3 NET,SPNET,VIA 35 0\n"
        "M4 NET,SPNET,VIA 40 0\n"
        "V4 NET,SPNET,VIA 45 0\n"
        "M5 NET,SPNET,VIA 50 0\n",
        encoding="utf-8",
    )


def _write_def(path: Path, stacks: list[tuple]) -> None:
    """A power net holding one VIA34 + VIA45 pair per stack, with the
    stack's M4 pad as a top-level rectangle."""
    wiring = "".join(
        f"  {'+ ROUTED' if i == 0 else 'NEW'} M3 18 ( {x} {y} ) VIA34\n"
        f"  NEW M4 24 ( {x} {y} ) VIA45\n"
        for i, (x, y, _pad) in enumerate(stacks)
    )
    pads = "".join(
        f"  + RECT M4 ( {pad[0]} {pad[1]} ) ( {pad[2]} {pad[3]} )\n"
        for _x, _y, pad in stacks
        if pad is not None
    )
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 4000 4000 ) ;\n"
        "ROW ROW_0 asap7sc7p5t 0 0 N DO 10 BY 1 STEP 540 0 ;\n"
        "VIAS 2 ;\n" + _VIAS + "END VIAS\n"
        "COMPONENTS 1 ;\n"
        f"- inst1 {_CELL} + PLACED ( 0 0 ) N ;\n"
        "END COMPONENTS\n"
        "SPECIALNETS 1 ;\n"
        "- VPWR\n" + wiring + pads + "  + USE POWER ;\n"
        "END SPECIALNETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def _build_env(tmp_path: Path, monkeypatch, stacks: list[tuple]) -> tuple[str, str]:
    """The synthetic install of ``test_place_and_route_from_def`` with the
    M3 -> M5 layers mapped, a request, and a DEF holding ``stacks``.

    Returns ``(request_path, def_path)``."""
    _isolate_pdk(monkeypatch, tmp_path)
    root = tmp_path / "install"
    lib = root / "asap7" / "libs.ref" / _CELL
    for view in ("lef", "techlef", "gds"):
        (lib / view).mkdir(parents=True)
    tech = root / "asap7" / "libs.tech" / "klayout" / "tech"
    tech.mkdir(parents=True)
    _write_tech_lef(lib / "techlef" / f"{_CELL}__nom.tlef")
    _write_cell_lef(lib / "lef" / f"{_CELL}.lef", _CELL)
    _write_cell_gds(lib / "gds" / f"{_CELL}.gds", _CELL)
    _write_layer_map(tech / "asap7.map")
    monkeypatch.setenv("PDK_ROOT", str(root))

    def_path = tmp_path / "top.def"
    _write_def(def_path, stacks)
    request_path = tmp_path / "request.json"
    request_path.write_text(
        json.dumps(
            {
                "hdl_toplevel": "top",
                "pdk": {"cell_library": _CELL},
                "outputs": {"dir": "artifacts"},
            }
        ),
        encoding="utf-8",
    )
    return str(request_path), str(def_path)


def _from_def(tmp_path, monkeypatch, capsys, case: str) -> dict:
    request_path, def_path = _build_env(tmp_path, monkeypatch, _CASES[case][0])
    argv = ["place-and-route", request_path, "--from-def", def_path]
    assert main([*argv, "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def _boxes_nm(gds_path: str, layer: tuple[int, int]) -> list[tuple[float, ...]]:
    """The merged polygons of one layer of a written GDS, as nm boxes."""
    layout = kdb.Layout()
    layout.read(gds_path)
    region = kdb.Region(layout.top_cell().begin_shapes_rec(layout.layer(*layer)))
    scale = layout.dbu * 1000.0
    return sorted(
        (b.left * scale, b.bottom * scale, b.right * scale, b.top * scale)
        for b in (polygon.bbox() for polygon in region.merged().each())
    )


def _box_um(box_nm: tuple[float, ...]) -> list[float]:
    return [value / 1000.0 for value in box_nm]


# --------------------------------------------------------------------------- #
# `klt place-and-route --from-def` and the route response
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("case", sorted(_CASES))
def test_from_def_json_counts_each_affected_v3_once(
    case, tmp_path, monkeypatch, capsys
):
    _stacks, grid, cuts, edges = _CASES[case]
    report = _from_def(tmp_path, monkeypatch, capsys, case)

    repair = report["m4_grid_repair"]
    assert (repair["targets"], repair["repaired"], repair["left"]) == grid
    assert repair["targets"] == repair["repaired"] + repair["left"]
    # What is left is the off-track V3/V4 stack (issue #12571); a repaired
    # pad whose cut still fails is in no class of it.
    left_classes = {name: n for name, n in repair["left_by_class"].items() if n}
    assert left_classes == ({"v3_v4_stack": grid[2]} if grid[2] else {})
    assert repair["v3_landing_check"] == {
        "status": "violations" if cuts else "clean",
        "reason": None,
        "rule": "V3.M4.AUX.2",
        "cuts": len(cuts),
        "edges": edges,
        "markers": [{"box_um": _box_um(cut)} for cut in cuts],
        "markers_truncated": False,
    }
    # Both repair reports can read "repaired" for a stack that fails, and
    # the response still says so where every caller looks.
    assert report["power_stack_repair"]["status"] == "repaired"
    flagged = [entry for entry in report["warnings"] if RULE in entry]
    assert len(flagged) == (1 if cuts else 0)
    if cuts:
        unit = "cut fails" if len(cuts) == 1 else "cuts fail"
        assert flagged[0].startswith(f"{len(cuts)} V3 {unit} V3.M4.AUX.2")


def test_repaired_status_does_not_hide_the_failing_landing(
    tmp_path, monkeypatch, capsys
):
    """The reported gap itself: every grid target repaired, and the failing
    V3 named beside that count rather than implied away by it. The written
    stream keeps the cut and both via connections under the banded pad."""
    report = _from_def(tmp_path, monkeypatch, capsys, "tall_46")
    repair = report["m4_grid_repair"]
    assert repair["status"] == "repaired"
    assert repair["patches"] == 2
    assert repair["v3_landing_check"]["status"] == "violations"
    assert _boxes_nm(report["gds_path"], M4) == [(949, 1032, 995, 1104)]
    assert _boxes_nm(report["gds_path"], V3) == [(963, 1056, 981, 1080)]
    assert _boxes_nm(report["gds_path"], (45, 0)) == [(960, 1056, 984, 1080)]


def test_from_def_text_prints_the_check_beside_the_repair(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path = _build_env(tmp_path, monkeypatch, [_TALL_46])
    assert main(["place-and-route", request_path, "--from-def", def_path]) == 0
    out = capsys.readouterr().out
    assert "m4_grid_repair: repaired\n" in out
    assert (
        "m4_grid_repair.v3_landing_check: violations, rule=V3.M4.AUX.2, "
        "cuts=1, edges=2\n" in out
    )


def test_from_def_text_prints_a_skipped_check_with_its_reason(
    tmp_path, monkeypatch, capsys
):
    """An install whose layer map names no M4 skips the pass, and the check
    says it was not measured instead of reading clean."""
    request_path, def_path = _build_env_without_m4(tmp_path, monkeypatch)
    assert main(["place-and-route", request_path, "--from-def", def_path]) == 0
    assert (
        "m4_grid_repair.v3_landing_check: skipped "
        "(no M4 layer in the KLayout layer map)\n" in capsys.readouterr().out
    )


def test_route_response_carries_the_check_and_the_warning(tmp_path, monkeypatch):
    """The ``route`` stage reports the merge's ``m4_grid_repair`` as it is
    and composes the same warning ``--from-def`` does."""
    b = _Builder()
    _stack(b, 949, pad=(1045, 1091))
    repair = b.run()
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)

    def fake_merge(**kwargs):
        Path(kwargs["out_path"]).write_text("fake gds\n")
        return {
            "output_dbu_um": 0.001,
            "path": None,
            "resolution": "none",
            "m4_grid_repair": repair,
        }

    monkeypatch.setattr(place_and_route, "_merge_def_to_gds", fake_merge)
    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "route"
    assert report["m4_grid_repair"]["status"] == "repaired"
    check = report["m4_grid_repair"]["v3_landing_check"]
    assert (check["rule"], check["cuts"], check["edges"]) == ("V3.M4.AUX.2", 1, 2)
    assert [entry for entry in report["warnings"] if RULE in entry] == (
        v3_landing_warnings(repair)
    )


# --------------------------------------------------------------------------- #
# Differential oracle: the unchanged packaged deck on the written GDS
# --------------------------------------------------------------------------- #


@_needs_klayout
@pytest.mark.parametrize("case", sorted(_CASES))
def test_written_gds_fails_the_packaged_deck_on_exactly_the_counted_cuts(
    case, tmp_path, monkeypatch, capsys
):
    """The deck's own ``V3.M4.AUX.2`` markers on the stream the merge wrote:
    as many as ``edges``, every one on a cut the check located, and those
    cuts as many as ``cuts`` -- one per tall pad, two in the mixed merge,
    one for the single edge, none for either 24 nm control."""
    _stacks, _grid, cuts, edges = _CASES[case]
    report = _from_def(tmp_path, monkeypatch, capsys, case)
    check = report["m4_grid_repair"]["v3_landing_check"]

    deck = run_drc_klayout_engine(report["gds_path"], str(DECK_PATH))
    markers = [
        kdb.DBox(box["left"], box["bottom"], box["right"], box["top"]) * deck["dbu_um"]
        for box in (v["bbox"] for v in deck["violations"] if v["rule"] == RULE)
    ]
    assert len(markers) == check["edges"] == edges

    # Every located cut is a V3 of the written stream, and every deck
    # marker lies on exactly one of them.
    written = {tuple(_box_um(box)) for box in _boxes_nm(report["gds_path"], V3)}
    located = [tuple(marker["box_um"]) for marker in check["markers"]]
    assert set(located) <= written
    owners = [
        [box for box in located if kdb.DBox(*box).touches(marker)] for marker in markers
    ]
    assert all(len(found) == 1 for found in owners), owners
    assert len({found[0] for found in owners}) == check["cuts"] == len(cuts)
