"""Shared layouts, PDK install and runner for the ``klt lef-abstract
--antenna`` tests (issue #11330).

Every layout here is drawn by hand with sky130's own GDS (layer, datatype)
pairs -- the numbers the ``sky130`` extraction deck reads -- and every
expected area is a hand computation from the rectangles, stated next to the
shape it comes from. The fabricated PDK install is the one
``test_lef_abstract`` builds (no real PDK); the device layers come from the
real deck, so the model is exercised on the same table ``klt extract`` and
``klt erc`` read.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

import test_lef_abstract as base
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools.lef_abstract import run_lef_abstract

# Re-bind the base module's fixtures/helpers so pytest collects them here.
_make_pdk_install = base._make_pdk_install
_write_socket = base._write_socket
DBU_UM = base.DBU_UM

OUTLINE = {"x0": 0.0, "y0": 0.0, "x1": 6.0, "y1": 5.0}

# sky130 GDS pairs, as the extraction deck names them.
MET1, VIA, MET2 = (68, 20), (68, 44), (69, 20)
MCON, LI1, LICON1 = (67, 44), (67, 20), (66, 44)
POLY, DIFF, POLY_RES = (66, 20), (65, 20), (66, 13)

#: The base tech LEF plus ``met2``, so a net can climb two vias.
_TECH_LEF_WITH_MET2 = (
    base._TECH_LEF_TEXT
    + """
LAYER met2
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  PITCH 0.68 ;
  OFFSET 0.34 ;
  WIDTH 0.14 ;
END met2
"""
)
_MAP_WITH_MET2 = base._MAP_FILE_TEXT + "met2    LEFPIN,NET,SPNET,PIN,VIA 69  20\n"

IN_PIN = {"name": "IN", "layer": list(MET1), "x": 0.25, "y": 1.0}
OUT_PIN = {"name": "OUT", "layer": list(MET1), "x": 5.0, "y": 3.0}

#: Hand-computed areas of the two-pin block below, in um^2.
IN_GATE = 0.24  # poly 2.2..2.5 over diff 1.4..2.2: 0.3 * 0.8 (poly alone is 0.63)
IN_LI1 = 0.391  # li1 0.2..2.5 by 0.9..1.07: 2.3 * 0.17
IN_MET1 = 0.5  # the port pad 0.0..0.5 by 0.5..1.5
OUT_DIFF = 0.40  # diff 3.3..3.8 by 2.6..3.4: the contacted side of a 0.64 island
OUT_LI1 = 0.2669  # li1 3.4..4.97 by 2.85..3.02: 1.57 * 0.17
OUT_MET1 = 1.0  # the port pad 4.5..5.5 by 2.5..3.5


def _box(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(
        round(x0 / DBU_UM), round(y0 / DBU_UM), round(x1 / DBU_UM), round(y1 / DBU_UM)
    )


class _Block:
    """A one-top-cell layout built from micrometre rectangles."""

    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = DBU_UM
        self.top = self.layout.create_cell("ANALOG_BLOCK")

    def add(self, layer: tuple[int, int], rect: tuple[float, float, float, float]):
        self.top.shapes(self.layout.layer(*layer)).insert(_box(*rect))

    def child(
        self,
        name: str,
        at: tuple[float, float],
        shapes: list[tuple[tuple[int, int], tuple[float, float, float, float]]],
    ):
        cell = self.layout.create_cell(name)
        for layer, rect in shapes:
            cell.shapes(self.layout.layer(*layer)).insert(_box(*rect))
        self.top.insert(
            kdb.CellInstArray(
                cell.cell_index(),
                kdb.Trans(kdb.Vector(round(at[0] / DBU_UM), round(at[1] / DBU_UM))),
            )
        )


def _two_pin_block() -> _Block:
    """``IN`` reaches one gate through ``mcon``/``li1``/``licon1``; ``OUT``
    reaches the left source/drain of a transistor whose gate connects to
    nothing; a third transistor is reachable from neither."""
    block = _Block()
    for layer, rect in [
        (MET1, (0.0, 0.5, 0.5, 1.5)),  # IN port
        (MCON, (0.2, 0.9, 0.37, 1.07)),  # met1 -> li1
        (LI1, (0.2, 0.9, 2.5, 1.07)),
        (LICON1, (2.26, 0.9, 2.43, 1.07)),  # li1 -> poly, off the diffusion
        (POLY, (2.2, 0.5, 2.5, 2.6)),  # the gate stripe
        (DIFF, (1.4, 1.4, 3.3, 2.2)),
        (MET1, (4.5, 2.5, 5.5, 3.5)),  # OUT port
        (MCON, (4.8, 2.85, 4.97, 3.02)),
        (LI1, (3.4, 2.85, 4.97, 3.02)),
        (LICON1, (3.4, 2.85, 3.57, 3.02)),  # li1 -> the left source/drain
        (DIFF, (3.3, 2.6, 4.3, 3.4)),  # 1.0 x 0.8, split by the gate below
        (POLY, (3.8, 2.4, 3.9, 3.6)),  # gate on nobody's net: 0.1 x 0.8 channel
        (POLY, (0.5, 3.0, 0.8, 3.9)),  # a transistor no pin reaches
        (DIFF, (0.2, 3.2, 1.1, 3.7)),
    ]:
        block.add(layer, rect)
    return block


def _hierarchical_block() -> _Block:
    """``CLK`` on met2 climbs down ``via`` -> met1 -> ``mcon`` -> li1 at the
    top level, then into a child cell's li1 stub, ``licon1`` and gate."""
    block = _Block()
    for layer, rect in [
        (MET2, (0.5, 2.5, 1.5, 3.5)),  # CLK port: 1.0 um^2
        (VIA, (0.9, 2.9, 1.07, 3.07)),
        (MET1, (0.9, 2.9, 2.2, 3.07)),  # 1.3 * 0.17 = 0.221 um^2
        (MCON, (2.0, 2.9, 2.17, 3.07)),
        (LI1, (2.0, 2.9, 3.5, 3.07)),  # overlaps the child's stub: 1.5 * 0.17
    ]:
        block.add(layer, rect)
    block.child(
        "CORE",
        (3.0, 0.0),
        [
            (LI1, (0.0, 2.9, 0.5, 3.07)),  # lands inside the top-level run
            (LICON1, (0.26, 2.9, 0.43, 3.07)),
            (POLY, (0.2, 2.5, 0.5, 4.6)),
            (DIFF, (-0.6, 3.4, 1.3, 4.2)),  # gate 0.3 * 0.8 = 0.24 um^2
        ],
    )
    return block


def _resistor_block() -> _Block:
    """The port reaches the left end of a poly resistor; a gate hangs off
    its right end."""
    block = _Block()
    for layer, rect in [
        (MET1, (0.0, 0.5, 0.5, 1.5)),
        (MCON, (0.2, 0.9, 0.37, 1.07)),
        (LI1, (0.2, 0.9, 3.0, 1.07)),  # 2.8 * 0.17 = 0.476 um^2
        (LICON1, (2.6, 0.9, 2.77, 1.07)),  # onto the resistor's left end
        (POLY, (2.5, 0.9, 4.5, 1.07)),  # both ends and the body
        (POLY_RES, (3.0, 0.85, 4.0, 1.12)),  # marks the body: 3.0..4.0
        (POLY, (4.2, 0.5, 4.5, 2.6)),  # a gate stripe on the far end
        (DIFF, (3.4, 1.4, 5.3, 2.2)),  # its gate: 0.24 um^2, if the body conducted
    ]:
        block.add(layer, rect)
    return block


def _descriptor(*pins: dict) -> dict:
    return {
        "schema": "klt.socket/1",
        "name": "analog_block",
        "outline": OUTLINE,
        "pins": list(pins),
        "reserved_layers": [],
        "budgets": [],
    }


def _install(
    tmp_path: Path,
    monkeypatch,
    *,
    variant: str = "sky130A",
    cell_library: str = "sky130_fd_sc_hd",
    tech_lef: str = _TECH_LEF_WITH_MET2,
    map_text: str = _MAP_WITH_MET2,
) -> None:
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, variant, cell_library)
    (
        install_root
        / variant
        / "libs.ref"
        / cell_library
        / "techlef"
        / f"{cell_library}__nom.tlef"
    ).write_text(tech_lef, encoding="utf-8")
    (
        install_root / variant / "libs.tech" / "klayout" / "tech" / f"{variant}.map"
    ).write_text(map_text, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(install_root))


def _run(
    tmp_path: Path,
    monkeypatch,
    block: _Block,
    descriptor: dict,
    *,
    antenna: bool = True,
    **install,
) -> tuple[dict, str]:
    _install(tmp_path, monkeypatch, **install)
    layout_path = tmp_path / "block.gds"
    block.layout.write(str(layout_path))
    socket_path = _write_socket(descriptor, tmp_path / "socket.json")
    output = tmp_path / "out.lef"
    report = run_lef_abstract(
        str(layout_path),
        socket_path,
        macro_name="analog_block",
        cell_library=install.get("cell_library", "sky130_fd_sc_hd"),
        output_path=str(output),
        antenna=antenna,
    )
    return report, output.read_text(encoding="utf-8")


def _pin(report: dict, name: str) -> dict:
    return next(pin for pin in report["pins"] if pin["name"] == name)


def _assert_block(pin: dict, *, gate: float, diff: float, metal: dict[str, float]):
    block = pin["antenna"]
    assert block["status"] == "computed"
    assert block["gate_area_um2"] == pytest.approx(gate)
    assert block["diff_area_um2"] == pytest.approx(diff)
    assert {
        entry["layer"]: entry["area_um2"] for entry in block["partial_metal_area_um2"]
    } == pytest.approx(metal)
