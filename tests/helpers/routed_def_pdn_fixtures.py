"""Fixtures for `klt place-and-route --from-def --gds` and the T1 item-11
evidence it produces (issue #11569).

A synthetic OpenROAD-routed block: a fabricated open_pdks-layout ``asap7``
install (tech LEF with a via, a cell LEF with a standard cell, a tap cell and
a filler, their GDS, a layer map), a routed DEF whose ``SPECIALNETS`` carry a
PDN, and -- built with KLayout directly, independently of klt's merge -- the
GDS a standalone flow would have merged from that DEF. Shared by
``tests/test_place_and_route_from_def_pdn.py`` (the producer) and
``tests/test_signoff_routed_def_pdn_e2e.py`` (the manifest grading).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import _openroad_engine, place_and_route
from klayout_tools.cli import main

kdb = pytest.importorskip("klayout.db")

_CELL = "testcell"
_TAP = "tapcell"
_FILL = "fillcell"
_M1 = (19, 0)
_M2 = (20, 0)

_TECH_LEF = """VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
MANUFACTURINGGRID 0.005 ;
SITE asap7sc7p5t
  SYMMETRY Y ;
  CLASS CORE ;
  SIZE 0.54 BY 2.7 ;
END asap7sc7p5t
LAYER M1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  WIDTH 0.018 ;
END M1
LAYER M2
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  WIDTH 0.018 ;
END M2
LAYER V1
  TYPE CUT ;
END V1
VIA V1 DEFAULT
  LAYER M1 ;
    RECT -0.03 -0.03 0.03 0.03 ;
  LAYER V1 ;
    RECT -0.025 -0.025 0.025 0.025 ;
  LAYER M2 ;
    RECT -0.03 -0.03 0.03 0.03 ;
END V1
END LIBRARY
"""

_CELL_LEF = """VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
MACRO testcell
  CLASS CORE ;
  SITE asap7sc7p5t ;
  SIZE 0.54 BY 2.7 ;
  PIN A
    DIRECTION INPUT ;
    PORT
      LAYER M1 ;
      RECT 0 0 0.1 0.1 ;
    END
  END A
END testcell
MACRO tapcell
  CLASS CORE ;
  SITE asap7sc7p5t ;
  SIZE 0.54 BY 2.7 ;
END tapcell
MACRO fillcell
  CLASS CORE ;
  SITE asap7sc7p5t ;
  SIZE 0.54 BY 2.7 ;
END fillcell
END LIBRARY
"""

_LAYER_MAP = "M1 NET,SPNET,VIA 19 0\nM2 NET,SPNET,VIA 20 0\nV1 NET,SPNET,VIA 21 0\n"


def _def_text(*, taps: bool = True, rails_only: bool = False) -> str:
    """A routed DEF with a PDN: a FOLLOWPIN rail and a STRIPE with a via per
    supply, two standard cells (one mirrored), the tap and a filler."""

    def strap(x: int, y: int) -> str:
        if rails_only:
            return ""
        return (
            f"  NEW M2 100 + SHAPE STRIPE ( {x} 500 ) ( {x} 4900 )\n"
            f"  NEW M2 100 + SHAPE STRIPE ( {x} {y} ) V1\n"
        )

    return (
        'VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\nDESIGN top ;\n'
        "UNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 4000 5400 ) ;\n"
        "ROW ROW_0 asap7sc7p5t 0 0 N DO 7 BY 1 STEP 540 0 ;\n"
        "ROW ROW_1 asap7sc7p5t 0 2700 N DO 7 BY 1 STEP 540 0 ;\n"
        f"COMPONENTS {4 if taps else 3} ;\n"
        "- inst1 testcell + PLACED ( 500 500 ) N ;\n"
        "- inst2 testcell + PLACED ( 1040 500 ) FS ;\n"
        + ("- tap1 tapcell + PLACED ( 0 0 ) N ;\n" if taps else "")
        + "- fill1 fillcell + PLACED ( 3000 0 ) N ;\n"
        "END COMPONENTS\n"
        "NETS 1 ;\n"
        "- n1\n  ( inst1 A )\n  ( inst2 A )\n"
        "  + ROUTED M1 ( 500 500 ) ( 1040 3200 ) ;\n"
        "END NETS\n"
        "SPECIALNETS 2 ;\n"
        "- VPWR\n"
        "  + ROUTED M1 100 + SHAPE FOLLOWPIN ( 0 1350 ) ( 4000 1350 )\n"
        + strap(1000, 1350)
        + "  + USE POWER ;\n"
        "- VGND\n"
        "  + ROUTED M1 100 + SHAPE FOLLOWPIN ( 0 4050 ) ( 4000 4050 )\n"
        + strap(3000, 4050)
        + "  + USE GROUND ;\n"
        "END SPECIALNETS\n"
        "END DESIGN\n"
    )


#: The DEF's components as KLayout's LEF/DEF reader places them -- the
#: ``FS`` cell lands mirrored at the top of its row (``m0`` at ``y = 3200``).
_PLACEMENTS = [
    (_CELL, 0, False, 500, 500),
    (_CELL, 0, True, 1040, 3200),
    (_TAP, 0, False, 0, 0),
    (_FILL, 0, False, 3000, 0),
]


def _library_gds(path: Path) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    for name in (_CELL, _TAP, _FILL):
        layout.create_cell(name).shapes(layout.layer(*_M1)).insert(
            kdb.Box(0, 0, 540, 2700)
        )
    layout.write(str(path))


def _committed_gds(
    path: Path,
    *,
    placements=_PLACEMENTS,
    dbu: float = 0.001,
    top: str = "top",
    straps: bool = True,
) -> None:
    """The GDS a standalone flow merged from the DEF, built independently of
    klt's merge: the same masters, each at its DEF placement, the DEF's two M1
    rails and (``straps``) its two M2 stripes."""
    layout = kdb.Layout()
    layout.dbu = dbu
    for name in (_CELL, _TAP, _FILL):
        layout.create_cell(name).shapes(layout.layer(*_M1)).insert(
            kdb.Box(0, 0, round(540 * 0.001 / dbu), round(2700 * 0.001 / dbu))
        )
    top_cell = layout.create_cell(top)
    scale = 0.001 / dbu
    for name, rot, mirror, x, y in placements:
        top_cell.insert(
            kdb.CellInstArray(
                layout.cell(name).cell_index(),
                kdb.Trans(rot, mirror, round(x * scale), round(y * scale)),
            )
        )
    for y in (1350, 4050):
        rail = (0, y - 50, 4000, y + 50)
        top_cell.shapes(layout.layer(*_M1)).insert(
            kdb.Box(*(round(v * scale) for v in rail))
        )
    for x, y in ((1000, 1350), (3000, 4050)) if straps else ():
        for layer, half in [(_M1, 30), ((21, 0), 25)]:
            top_cell.shapes(layout.layer(*layer)).insert(
                kdb.Box(
                    *(
                        round(v * scale)
                        for v in (x - half, y - half, x + half, y + half)
                    )
                )
            )
        top_cell.shapes(layout.layer(*_M2)).insert(
            kdb.Box(
                round((x - 50) * scale),
                round(500 * scale),
                round((x + 50) * scale),
                round(4900 * scale),
            )
        )
    layout.write(str(path))


def _request(tmp_path: Path, **extra) -> str:
    request: dict = {
        "hdl_toplevel": "top",
        "pdk": {"cell_library": _CELL},
        "outputs": {"dir": "artifacts"},
        "library": {"tapcell": {"master": _TAP, "distance_um": 14}},
        "power": {"power_net": "VPWR", "ground_net": "VGND"},
    }
    request.update(extra)
    for key in [key for key, value in extra.items() if value is None]:
        request.pop(key, None)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


#: The DEF without its tap, as the standalone flow would have merged it.
_NO_TAP_PLACEMENTS = [p for p in _PLACEMENTS if p[0] != _TAP]


def _build_env(
    tmp_path: Path,
    monkeypatch,
    *,
    def_text: str | None = None,
    placements=_PLACEMENTS,
    **request,
):
    """The committed-stream environment: install, request, routed DEF and the
    GDS merged from it (``placements`` -- the DEF's own components). Returns
    ``(request_path, def_path, gds_path)``."""
    _isolate_pdk(monkeypatch, tmp_path)
    lib = tmp_path / "install" / "asap7" / "libs.ref" / _CELL
    for folder in ("techlef", "lef", "gds"):
        (lib / folder).mkdir(parents=True)
    klayout_tech = tmp_path / "install" / "asap7" / "libs.tech" / "klayout" / "tech"
    klayout_tech.mkdir(parents=True)
    (lib / "techlef" / f"{_CELL}__nom.tlef").write_text(_TECH_LEF, encoding="utf-8")
    (lib / "lef" / f"{_CELL}.lef").write_text(_CELL_LEF, encoding="utf-8")
    _library_gds(lib / "gds" / f"{_CELL}.gds")
    (klayout_tech / "asap7.map").write_text(_LAYER_MAP, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    def_path = evidence / "top.def"
    def_path.write_text(
        def_text if def_text is not None else _def_text(), encoding="utf-8"
    )
    (tmp_path / "artifacts").mkdir()
    gds_path = tmp_path / "artifacts" / "top.gds"
    _committed_gds(
        gds_path,
        placements=placements,
        straps="STRIPE" in def_path.read_text(encoding="utf-8"),
    )
    _refuse_openroad(monkeypatch)
    return _request(tmp_path, **request), str(def_path), str(gds_path)


def _refuse_openroad(monkeypatch) -> None:
    """Any OpenROAD launch fails the test -- `--from-def` must run no stage
    and dispatch nothing -- while every other subprocess, the git probes
    `klt signoff` makes when it grades included, runs for real."""

    def _is_openroad(cmd) -> bool:
        return "openroad" in Path(str(cmd[0])).name

    real_run, real_popen = subprocess.run, subprocess.Popen

    def _run(cmd, *args, **kwargs):  # pragma: no cover - fails if reached
        if _is_openroad(cmd):
            raise AssertionError(f"OpenROAD was invoked: {cmd[:2]}")
        return real_run(cmd, *args, **kwargs)

    class _Popen(real_popen):  # type: ignore[misc,valid-type]
        def __init__(self, cmd, *args, **kwargs):  # pragma: no cover
            if _is_openroad(cmd):
                raise AssertionError(f"OpenROAD was invoked: {cmd[:2]}")
            super().__init__(cmd, *args, **kwargs)

    monkeypatch.setattr(place_and_route.subprocess, "run", _run)
    monkeypatch.setattr(_openroad_engine, "Popen", _Popen)


def _run(capsys, request_path: str, def_path: str, *extra: str, fmt: str = "json"):
    code = main(
        [
            "place-and-route",
            request_path,
            "--from-def",
            def_path,
            *extra,
            "--format",
            fmt,
        ]
    )
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _report(capsys, request_path: str, def_path: str, *extra: str) -> dict:
    code, out, err = _run(capsys, request_path, def_path, *extra)
    assert code == 0, err
    return json.loads(out)


#: The supply spec this block's `klt erc` ran with: the sky130 fixture spec
#: widened to the DEF's own strap and rail layers, so its stackup covers the
#: layers the supply is routed on (item 11's own rule).


# --------------------------------------------------------------------------- #
# The electrically real variant: a block `klt erc` and `klt lvs` both pass
# --------------------------------------------------------------------------- #

#: Sky130 GDS layers, so the built-in ``sky130`` LVS deck can read the block.
_ROUTED_LAYER_MAP = (
    "M1 NET,SPNET,VIA 68 20\nM2 NET,SPNET,VIA 69 20\nV1 NET,SPNET,VIA 68 44\n"
)

_ROUTED_PLACEMENTS = ((_TAP, 0), (_CELL, 540), (_CELL, 1080), (_FILL, 1620))


def _routed_def_text() -> str:
    """One row: tap, two connected cells, filler; per supply a rail, an M2
    stripe and the via joining them."""
    components = "".join(
        f"- u{index} {name} + PLACED ( {x} 0 ) N ;\n"
        for index, (name, x) in enumerate(_ROUTED_PLACEMENTS)
    )
    supplies = "".join(
        f"- {net}\n"
        f"  + ROUTED M1 200 + SHAPE FOLLOWPIN ( 0 {y} ) ( 2160 {y} )\n"
        f"  NEW M2 100 + SHAPE STRIPE ( {x} 0 ) ( {x} 2700 )\n"
        f"  NEW M2 100 + SHAPE STRIPE ( {x} {y} ) V1\n"
        f"  + USE {use} ;\n"
        for net, use, x, y in (
            ("VPWR", "POWER", 200, 2600),
            ("VGND", "GROUND", 1900, 100),
        )
    )
    return (
        'VERSION 5.8 ;\nDIVIDERCHAR "/" ;\nBUSBITCHARS "[]" ;\nDESIGN top ;\n'
        "UNITS DISTANCE MICRONS 1000 ;\nDIEAREA ( 0 0 ) ( 2160 2700 ) ;\n"
        "ROW ROW_0 asap7sc7p5t 0 0 N DO 4 BY 1 STEP 540 0 ;\n"
        f"COMPONENTS 4 ;\n{components}END COMPONENTS\n"
        "NETS 1 ;\n- n1 ( u1 A ) ( u2 A )\n"
        "  + ROUTED M1 ( 810 1300 ) ( 1350 1300 ) ;\nEND NETS\n"
        f"SPECIALNETS 2 ;\n{supplies}END SPECIALNETS\nEND DESIGN\n"
    )


def _routed_cells(layout) -> dict:
    """The library cells with labelled rails and pins, and a tapped well."""

    def draw(cell, layer, *box):
        cell.shapes(layout.layer(*layer)).insert(kdb.Box(*box))

    def label(cell, text, x, y):
        cell.shapes(layout.layer(68, 5)).insert(kdb.Text(text, x, y))

    cells = {name: layout.create_cell(name) for name in (_CELL, _TAP, _FILL)}
    for cell in cells.values():
        for y, net in ((0, "VGND"), (2500, "VPWR")):
            draw(cell, (68, 20), 0, y, 540, y + 200)
            label(cell, net, 270, y + 100)
    draw(cells[_CELL], (68, 20), 200, 1200, 340, 1400)
    label(cells[_CELL], "A", 270, 1300)
    tap = cells[_TAP]
    draw(tap, (64, 20), 0, 1600, 540, 2700)  # nwell
    draw(tap, (65, 44), 200, 2500, 340, 2650)  # tap
    draw(tap, (93, 44), 180, 2480, 360, 2670)  # nsdm: marks the tap
    draw(tap, (65, 44), 40, 1700, 120, 1800)  # unmarked, so not a tap
    draw(tap, (67, 20), 200, 2500, 340, 2650)  # li1
    draw(tap, (67, 44), 240, 2540, 300, 2600)  # mcon
    return cells


def _routed_gds(path: Path, *, top: bool) -> None:
    """The library stream, or with ``top`` the committed block merged by a
    standalone flow -- drawn here, independently of klt's merge."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cells = _routed_cells(layout)
    if top:
        block = layout.create_cell("top")
        for name, x in _ROUTED_PLACEMENTS:
            block.insert(kdb.CellInstArray(cells[name].cell_index(), kdb.Trans(x, 0)))

        def draw(layer, *box):
            block.shapes(layout.layer(*layer)).insert(kdb.Box(*box))

        draw((68, 20), 810, 1291, 1350, 1309)
        for x, y in ((200, 2600), (1900, 100)):
            draw((68, 20), 0, y - 100, 2160, y + 100)
            draw((69, 20), x - 50, 0, x + 50, 2700)
            draw((68, 20), x - 30, y - 30, x + 30, y + 30)
            draw((68, 44), x - 25, y - 25, x + 25, y + 25)
    layout.write(str(path))


_ROUTED_VERILOG = """module top ();
  wire n1;
  tapcell u0 ();
  testcell u1 (.A(n1));
  testcell u2 (.A(n1));
  fillcell u3 ();
endmodule
"""

_ROUTED_CDL = """.SUBCKT testcell A VGND VPWR
.ENDS
.SUBCKT tapcell VGND VPWR
.ENDS
.SUBCKT fillcell VGND VPWR
.ENDS
"""

_ROUTED_ERC_SPEC = {
    "common_native_substrate": True,
    "stackup": [
        {"name": "poly", "layer": "66/20", "role": "gate"},
        {"name": "li1", "layer": "67/20"},
        {"name": "M1", "layer": "68/20", "label_layer": "68/5"},
        {"name": "M2", "layer": "69/20"},
    ],
    "vias": [
        {"name": "mcon", "layer": "67/44", "between": ["li1", "M1"]},
        {"name": "V1", "layer": "68/44", "between": ["M1", "M2"]},
    ],
    "nets": [
        {"name": "VPWR", "kind": "supply"},
        {"name": "VGND", "kind": "supply"},
    ],
    "ties": [
        {
            "name": "nwell_tie",
            "well_layer": "64/20",
            "tap_layer": "65/44",
            "tap_requires": ["93/44"],
            "connect_to": "li1",
            "net": "VPWR",
        }
    ],
}


def _build_routed_env(tmp_path: Path, monkeypatch):
    """:func:`_build_env` with the electrically real block, plus the inputs
    of the documented ``klt erc`` and ``klt lvs`` commands. Returns
    ``(request_path, def_path, gds_path, erc_spec_path, lvs_request_path)``."""
    request_path, def_path, gds_path = _build_env(
        tmp_path, monkeypatch, def_text=_routed_def_text()
    )
    install = tmp_path / "install" / "asap7"
    _routed_gds(install / "libs.ref" / _CELL / "gds" / f"{_CELL}.gds", top=False)
    (install / "libs.tech" / "klayout" / "tech" / "asap7.map").write_text(
        _ROUTED_LAYER_MAP, encoding="utf-8"
    )
    _routed_gds(Path(gds_path), top=True)
    artifacts = Path(gds_path).parent
    documents = {
        "erc_supply_spec.json": json.dumps(_ROUTED_ERC_SPEC),
        "golden.v": _ROUTED_VERILOG,
        "cells.cdl": _ROUTED_CDL,
        "lvs_request.json": json.dumps(
            {
                "layout": {
                    "file": "top.gds",
                    "deck": "sky130",
                    "top": "top",
                    "abstract_cells": [_CELL, _TAP, _FILL],
                },
                "reference": {
                    "netlist": "golden.v",
                    "top": "top",
                    "form": "gate-level-verilog",
                    "pin_order_files": ["cells.cdl"],
                },
                "options": {"supply_nets": ["VPWR", "VGND"]},
            }
        ),
    }
    for name, text in documents.items():
        (artifacts / name).write_text(text, encoding="utf-8")
    return (
        request_path,
        def_path,
        gds_path,
        str(artifacts / "erc_supply_spec.json"),
        str(artifacts / "lvs_request.json"),
    )
