"""`klt lef-abstract --antenna` (issue #11330): the per-PIN ``ANTENNA*``
statements, the areas behind them, and the report that says what was written
or why nothing was.

Every layout here is drawn by hand with sky130's own GDS (layer, datatype)
pairs -- the numbers the ``sky130`` extraction deck reads -- and every
expected area is a hand computation from the rectangles, stated next to the
shape it comes from. The fabricated PDK install is the one
``test_lef_abstract`` builds (no real PDK); the device layers come from the
real deck, so the model is exercised on the same table ``klt extract`` and
``klt erc`` read.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lef_abstract as base
from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import lef_abstract as lef_abstract_module
from klayout_tools import lef_abstract_antenna
from klayout_tools.cli import main
from klayout_tools.decks import UnknownExtractionDeckError
from klayout_tools.lef_abstract import (
    LefAbstractError,
    check_lef_structure,
    run_lef_abstract,
)
from klayout_tools.lef_abstract_antenna import (
    read_back_antenna_statements,
    resolve_antenna_deck,
)
from klayout_tools.lef_abstract_write import antenna_statements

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


# --------------------------------------------------------------------------- #
# the areas: hand-computed sky130 fixtures
# --------------------------------------------------------------------------- #


def test_gate_area_is_poly_over_diff_reached_through_a_via(tmp_path, monkeypatch):
    """``IN``: met1 -> mcon -> li1 -> licon1 -> poly. ``ANTENNAGATEAREA`` is
    the ``poly ∩ diff`` area (0.24), not the whole poly stripe (0.63)."""
    report, lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, OUT_PIN)
    )
    pin = _pin(report, "IN")
    _assert_block(pin, gate=IN_GATE, diff=0.0, metal={"li1": IN_LI1, "met1": IN_MET1})
    assert pin["antenna"]["lef_statements"] == [
        "ANTENNAGATEAREA 0.240000",
        "ANTENNAPARTIALMETALAREA 0.391000 LAYER li1",
        "ANTENNAPARTIALMETALAREA 0.500000 LAYER met1",
    ]
    pin_block = lef.split("  PIN IN\n", 1)[1].split("  END IN", 1)[0]
    assert pin_block.splitlines()[:6] == [
        "    DIRECTION INOUT ;",
        "    USE ANALOG ;",
        "    ANTENNAGATEAREA 0.240000 ;",
        "    ANTENNAPARTIALMETALAREA 0.391000 LAYER li1 ;",
        "    ANTENNAPARTIALMETALAREA 0.500000 LAYER met1 ;",
        "    PORT",
    ]
    # The additive change: one new key per pin entry, nothing else moved.
    assert set(pin) == {
        "name",
        "direction",
        "use",
        "layer",
        "gds_layer",
        "geometry_source",
        "rects_um",
        "antenna",
    }


def test_diff_area_is_the_contacted_diffusion_excluding_the_channel(
    tmp_path, monkeypatch
):
    """``OUT``: the left source/drain only (0.40) -- not the whole island
    (0.64), and the gate stripe crossing it, which connects to nothing,
    contributes no gate area. The right source/drain (0.32) is another net."""
    report, lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, OUT_PIN)
    )
    pin = _pin(report, "OUT")
    _assert_block(
        pin, gate=0.0, diff=OUT_DIFF, metal={"li1": OUT_LI1, "met1": OUT_MET1}
    )
    assert pin["antenna"]["lef_statements"] == [
        "ANTENNADIFFAREA 0.400000",
        "ANTENNAPARTIALMETALAREA 0.266900 LAYER li1",
        "ANTENNAPARTIALMETALAREA 1.000000 LAYER met1",
    ]
    assert (
        "ANTENNAGATEAREA" not in lef.split("  PIN OUT\n", 1)[1].split("  END OUT", 1)[0]
    )
    # No pin picked up the transistor nobody reaches (gate 0.15 um^2).
    assert sum(p["antenna"]["gate_area_um2"] for p in report["pins"]) == pytest.approx(
        IN_GATE
    )


def test_self_check_passes_and_klayout_db_reads_the_lef(tmp_path, monkeypatch):
    report, _lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, OUT_PIN)
    )
    assert report["self_check"]["status"] == "pass"
    assert report["warnings"] == []
    read = kdb.Layout()
    read.read(report["output"])
    assert [cell.name for cell in read.each_cell()] == ["analog_block"]


def test_pin_with_no_device_reports_computed_zeroes(tmp_path, monkeypatch):
    """A computed zero is ``status: "computed"`` with ``0.0``, never the
    ``not_computed`` a missing trace reports; it writes no area statement."""
    block = _Block()
    block.add(MET1, (0.0, 0.5, 0.5, 1.5))  # a bare pad, nothing under it
    report, lef = _run(tmp_path, monkeypatch, block, _descriptor(IN_PIN))
    pin = _pin(report, "IN")
    _assert_block(pin, gate=0.0, diff=0.0, metal={"met1": IN_MET1})
    assert pin["antenna"]["lef_statements"] == [
        "ANTENNAPARTIALMETALAREA 0.500000 LAYER met1"
    ]
    assert "ANTENNAGATEAREA" not in lef and "ANTENNADIFFAREA" not in lef


def test_same_name_socket_entries_get_one_set_of_values(tmp_path, monkeypatch):
    """``IN`` declared on met1 and on li1: one LEF ``PIN`` with two PORTs,
    one set of values, the shared net counted once (0.24, not 0.48)."""
    on_li1 = {"name": "IN", "layer": list(LI1), "x": 1.0, "y": 0.98}
    report, lef = _run(
        tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN, on_li1)
    )
    assert [p["name"] for p in report["pins"]] == ["IN", "IN"]
    for entry in report["pins"]:
        _assert_block(
            entry, gate=IN_GATE, diff=0.0, metal={"li1": IN_LI1, "met1": IN_MET1}
        )
    assert lef.count("  PIN IN\n") == 1
    assert lef.count("    PORT\n") == 2
    assert lef.count("ANTENNAGATEAREA 0.240000 ;") == 1


def test_net_is_traced_through_child_cells_and_several_metals(tmp_path, monkeypatch):
    clk = {"name": "CLK", "layer": list(MET2), "x": 1.0, "y": 3.0}
    report, _lef = _run(tmp_path, monkeypatch, _hierarchical_block(), _descriptor(clk))
    # li1: the top run 2.0..3.5 merged with the child's stub 3.0..3.5.
    _assert_block(
        _pin(report, "CLK"),
        gate=0.24,
        diff=0.0,
        metal={"li1": 0.255, "met1": 0.221, "met2": 1.0},
    )


def test_poly_resistor_body_joins_no_net(tmp_path, monkeypatch):
    """The gate past the resistor body (0.24 um^2) is not on the port's
    net: the body the deck's ``res_generic_po`` marker selects is cut out
    of poly, as ``klt extract`` cuts it."""
    report, _lef = _run(tmp_path, monkeypatch, _resistor_block(), _descriptor(IN_PIN))
    _assert_block(
        _pin(report, "IN"), gate=0.0, diff=0.0, metal={"li1": 0.476, "met1": IN_MET1}
    )


def test_metal_resistor_body_joins_no_net(tmp_path, monkeypatch):
    """A met1 resistor (``res_generic_m1``) is cut the same way: the port
    keeps the pad (0.5) and the 0.2 um of metal before the body (0.034) and
    never reaches the gate beyond it."""
    met1_res = (68, 13)
    block = _Block()
    for layer, rect in [
        (MET1, (0.0, 0.5, 0.5, 1.5)),  # the port
        (MET1, (0.5, 0.9, 2.0, 1.07)),  # the resistor's ends and body
        (met1_res, (0.7, 0.85, 1.3, 1.12)),  # marks the body: 0.7..1.3
        (MCON, (1.5, 0.9, 1.67, 1.07)),
        (LI1, (1.5, 0.9, 3.0, 1.07)),
        (LICON1, (2.76, 0.9, 2.93, 1.07)),
        (POLY, (2.7, 0.5, 3.0, 2.6)),
        (DIFF, (1.9, 1.4, 3.8, 2.2)),  # gate 0.24 um^2, if the body conducted
    ]:
        block.add(layer, rect)
    report, _lef = _run(tmp_path, monkeypatch, block, _descriptor(IN_PIN))
    _assert_block(_pin(report, "IN"), gate=0.0, diff=0.0, metal={"met1": 0.534})


def test_pin_on_a_routing_layer_the_deck_does_not_stack_is_no_net(
    tmp_path, monkeypatch
):
    """A drawn PORT on a routing LEF layer no deck metal maps to probes no
    net: ``no_net``, with a ``warnings[]`` entry."""
    met9 = (90, 20)
    block = _Block()
    block.add(met9, (0.0, 0.5, 0.5, 1.5))
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor({"name": "IN", "layer": list(met9), "x": 0.25, "y": 1.0}),
        tech_lef=_TECH_LEF_WITH_MET2.replace(
            "END met2\n", "END met2\n\nLAYER met9\n  TYPE ROUTING ;\nEND met9\n"
        ),
        map_text=_MAP_WITH_MET2 + "met9    NET                      90  20\n",
    )
    assert _pin(report, "IN")["geometry_source"] == "drawn"
    assert _pin(report, "IN")["antenna"] == {
        "status": "not_computed",
        "reason": "no_net",
    }
    assert any("probed no net" in w for w in report["warnings"])
    assert "ANTENNA" not in lef


def test_pin_without_drawn_geometry_on_a_single_datatype_layer(tmp_path, monkeypatch):
    """A synthesized PORT on a LEF layer with one GDS datatype: the warning
    names that layer alone, and the pin is ``port_synthesized``."""
    met9 = (90, 20)
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _Block(),
        _descriptor({"name": "IN", "layer": list(met9), "x": 0.25, "y": 1.0}),
        tech_lef=_TECH_LEF_WITH_MET2.replace(
            "END met2\n", "END met2\n\nLAYER met9\n  TYPE ROUTING ;\nEND met9\n"
        ),
        map_text=_MAP_WITH_MET2 + "met9    NET                      90  20\n",
    )
    pin = _pin(report, "IN")
    assert pin["geometry_source"] == "synthesized"
    assert any(
        "no drawn geometry found on layer 90/20" in w for w in report["warnings"]
    )
    assert pin["antenna"] == {
        "status": "not_computed",
        "reason": "port_synthesized",
    }
    assert "ANTENNA" not in lef


@pytest.mark.parametrize(
    "text",
    [
        "VERSION 1 ;\nMACRO\n  CLASS CORE ;\nEND LIBRARY\n",
        "VERSION 1 ;\nMACRO m\n  PIN\n  END m\nEND LIBRARY\n",
    ],
)
def test_self_check_reports_a_block_with_no_name(text):
    findings = check_lef_structure(text, {"m": []})["findings"]
    assert "missing_name" in {finding["code"] for finding in findings}


def test_invalid_symmetry_is_an_application_error(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    layout_path = tmp_path / "block.gds"
    _two_pin_block().layout.write(str(layout_path))
    socket_path = _write_socket(_descriptor(IN_PIN), tmp_path / "socket.json")
    with pytest.raises(LefAbstractError, match="symmetry must be a list"):
        run_lef_abstract(
            str(layout_path),
            socket_path,
            macro_name="analog_block",
            cell_library="sky130_fd_sc_hd",
            output_path=str(tmp_path / "out.lef"),
            symmetry=[""],
        )


def test_unregistered_checked_deck_is_unsupported(tmp_path, monkeypatch):
    def missing(_name):
        raise UnknownExtractionDeckError("unknown deck 'sky130'")

    monkeypatch.setattr(lef_abstract_antenna, "get_extraction_deck", missing)
    assert resolve_antenna_deck("sky130A") is None


def test_extraction_failure_is_an_application_error(tmp_path, monkeypatch):
    def fail(self):
        raise RuntimeError("boom")

    monkeypatch.setattr(kdb.LayoutToNetlist, "extract_netlist", fail)
    with pytest.raises(
        LefAbstractError, match="antenna connectivity extraction failed"
    ):
        _run(tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN))


# --------------------------------------------------------------------------- #
# why nothing was computed
# --------------------------------------------------------------------------- #


def test_without_the_opt_in_no_antenna_statement_is_written(tmp_path, monkeypatch):
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor(IN_PIN, OUT_PIN),
        antenna=False,
    )
    assert "ANTENNA" not in lef
    for pin in report["pins"]:
        assert pin["antenna"] == {"status": "not_computed", "reason": "opt_in_off"}
    assert report["warnings"] == []


def test_synthesized_and_missing_ports_are_not_computed(tmp_path, monkeypatch):
    synthesized = {"name": "SYNTH", "layer": list(MET1), "x": 5.5, "y": 4.5}
    missing = {"name": "NOPORT", "layer": [99, 99], "x": 1.0, "y": 1.0}
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor(synthesized, missing),
    )
    assert _pin(report, "SYNTH")["geometry_source"] == "synthesized"
    assert _pin(report, "SYNTH")["antenna"] == {
        "status": "not_computed",
        "reason": "port_synthesized",
    }
    assert _pin(report, "NOPORT")["geometry_source"] == "none"
    assert _pin(report, "NOPORT")["antenna"] == {
        "status": "not_computed",
        "reason": "port_missing",
    }
    assert "ANTENNA" not in lef


def test_same_name_group_is_computed_from_its_drawn_entry(tmp_path, monkeypatch):
    """One ``MIX`` entry is drawn on the gate's net, the other synthesizes a
    placeholder: the PIN reports the drawn entry's net."""
    placeholder = {"name": "MIX", "layer": list(MET1), "x": 5.5, "y": 4.5}
    report, _lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor({**IN_PIN, "name": "MIX"}, placeholder),
    )
    for entry in report["pins"]:
        _assert_block(
            entry, gate=IN_GATE, diff=0.0, metal={"li1": IN_LI1, "met1": IN_MET1}
        )


def test_unsupported_pdk_reports_the_reason_and_a_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(lef_abstract_antenna, "ANTENNA_DECKS", frozenset())
    report, lef = _run(tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN))
    for pin in report["pins"]:
        assert pin["antenna"] == {
            "status": "not_computed",
            "reason": "unsupported_pdk",
        }
    assert any(
        "antenna areas not computed" in w and "sky130A" in w for w in report["warnings"]
    )
    assert "ANTENNA" not in lef


def test_supported_decks_are_the_checked_families():
    assert resolve_antenna_deck("sky130A").poly == POLY  # type: ignore[union-attr]
    assert resolve_antenna_deck("gf180mcuC").active == (22, 0)  # type: ignore[union-attr]
    # sg13g2 has a deck but no recorded comparison against its shipped LEFs.
    assert resolve_antenna_deck("ihp-sg13g2") is None
    assert resolve_antenna_deck(None) is None


def test_gf180mcu_deck_traces_cont_to_poly_and_comp(tmp_path, monkeypatch):
    """The same model off the gf180mcu deck: COMP/POLY share ``CONT``,
    which lands on MET1 directly. Gate = POLY 0.2..0.5 over COMP 1.3..2.1."""
    gf_met1, gf_cont, gf_poly, gf_comp = (34, 0), (33, 0), (30, 0), (22, 0)
    block = _Block()
    for layer, rect in [
        (gf_met1, (0.0, 0.5, 0.5, 1.5)),  # port: 0.5 um^2
        (gf_cont, (0.2, 0.9, 0.4, 1.1)),
        (gf_poly, (0.2, 0.3, 0.5, 2.3)),
        (gf_comp, (0.0, 1.3, 1.6, 2.1)),  # gate 0.3 * 0.8 = 0.24 um^2
    ]:
        block.add(layer, rect)
    tech_lef = """
VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS

LAYER Metal1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  PITCH 0.51 ;
  OFFSET 0.255 ;
  WIDTH 0.23 ;
END Metal1
"""
    pin = {"name": "IN", "layer": list(gf_met1), "x": 0.25, "y": 1.0}
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(pin),
        variant="gf180mcuC",
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        tech_lef=tech_lef,
        map_text="Metal1  NET,SPNET,VIA            34   0\n",
    )
    _assert_block(_pin(report, "IN"), gate=0.24, diff=0.0, metal={"Metal1": 0.5})
    assert "    ANTENNAGATEAREA 0.240000 ;" in lef
    assert "    ANTENNAPARTIALMETALAREA 0.500000 LAYER Metal1 ;" in lef


def test_no_layout_library_run_reports_the_reason(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    socket_path = _write_socket(_descriptor(IN_PIN), tmp_path / "socket.json")
    output = tmp_path / "out.lef"
    report = run_lef_abstract(
        None,
        socket_path,
        macro_name="analog_block",
        cell_library="sky130_fd_sc_hd",
        output_path=str(output),
        antenna=True,
    )
    assert _pin(report, "IN")["antenna"] == {
        "status": "not_computed",
        "reason": "no_layout",
    }
    assert any("--no-layout" in w for w in report["warnings"])
    assert "ANTENNA" not in output.read_text(encoding="utf-8")


def test_no_layout_with_antenna_is_a_usage_error(tmp_path):
    argv = [
        "lef-abstract",
        "--no-layout",
        "--antenna",
        "--socket",
        "s.json",
        "--macro-name",
        "m",
        "--cell-library",
        "sky130_fd_sc_hd",
        "-o",
        str(tmp_path / "o.lef"),
    ]
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    assert not (tmp_path / "o.lef").exists()


# --------------------------------------------------------------------------- #
# the report and the bytes on disk
# --------------------------------------------------------------------------- #


def test_cli_antenna_json_and_text(tmp_path, monkeypatch, capsys):
    _install(tmp_path, monkeypatch)
    block = _two_pin_block()
    layout_path = tmp_path / "block.gds"
    block.layout.write(str(layout_path))
    socket_path = _write_socket(_descriptor(IN_PIN, OUT_PIN), tmp_path / "socket.json")
    argv = [
        "lef-abstract",
        str(layout_path),
        "--socket",
        socket_path,
        "--macro-name",
        "analog_block",
        "--cell-library",
        "sky130_fd_sc_hd",
        "-o",
        str(tmp_path / "out.lef"),
        "--antenna",
    ]
    assert main([*argv, "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert _pin(payload, "IN")["antenna"]["lef_statements"] == [
        "ANTENNAGATEAREA 0.240000",
        "ANTENNAPARTIALMETALAREA 0.391000 LAYER li1",
        "ANTENNAPARTIALMETALAREA 0.500000 LAYER met1",
    ]
    assert payload["self_check"]["status"] == "pass"

    assert main(argv) == 0
    text = capsys.readouterr().out
    assert (
        "    antenna: gate=0.240000 um^2, diff=0.000000 um^2, "
        "metal=[li1=0.391000, met1=0.500000] um^2" in text
    )
    assert (
        "    antenna: gate=0.000000 um^2, diff=0.400000 um^2, "
        "metal=[li1=0.266900, met1=1.000000] um^2" in text
    )


def test_text_output_says_when_nothing_was_computed(tmp_path, monkeypatch, capsys):
    _install(tmp_path, monkeypatch)
    block = _two_pin_block()
    layout_path = tmp_path / "block.gds"
    block.layout.write(str(layout_path))
    socket_path = _write_socket(_descriptor(IN_PIN), tmp_path / "socket.json")
    assert (
        main(
            [
                "lef-abstract",
                str(layout_path),
                "--socket",
                socket_path,
                "--macro-name",
                "analog_block",
                "--cell-library",
                "sky130_fd_sc_hd",
                "-o",
                str(tmp_path / "out.lef"),
            ]
        )
        == 0
    )
    assert "    antenna: not computed (opt_in_off)" in capsys.readouterr().out


def test_read_back_mismatch_is_reported(tmp_path, monkeypatch):
    """The report's ``lef_statements`` are read from the bytes on disk: a
    writer that drops the statements leaves them empty and warns."""
    real_write = lef_abstract_module._write_lef

    def write(**kwargs):
        real_write(**kwargs)
        path = Path(kwargs["output_path"])
        kept = [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if "ANTENNA" not in line
        ]
        path.write_text("\n".join(kept) + "\n", encoding="utf-8")

    monkeypatch.setattr(lef_abstract_module, "_write_lef", write)
    report, _lef = _run(tmp_path, monkeypatch, _two_pin_block(), _descriptor(IN_PIN))
    pin = _pin(report, "IN")
    assert pin["antenna"]["gate_area_um2"] == pytest.approx(IN_GATE)
    assert pin["antenna"]["lef_statements"] == []
    assert any(
        "ANTENNA statements read back from the LEF differ" in w
        for w in report["warnings"]
    )


def test_read_back_antenna_statements_tolerates_layout_and_comments():
    lef = """\
MACRO m
  PIN A
    ANTENNAGATEAREA 0.100000 ; # gate
      ANTENNAPARTIALMETALAREA   0.200000   LAYER met1 ;
    PORT
      LAYER met1 ;
    END
  END A
  PIN B
    ANTENNADIFFAREA 0.300000 ;
  END B
  OBS
    LAYER met1 ;
  END
END m
ANTENNAGATEAREA 0.9 ;   # outside any PIN: ignored
END LIBRARY
"""
    assert read_back_antenna_statements(lef) == {
        "A": [
            "ANTENNAGATEAREA 0.100000",
            "ANTENNAPARTIALMETALAREA 0.200000 LAYER met1",
        ],
        "B": ["ANTENNADIFFAREA 0.300000"],
    }


def test_antenna_statements_omit_zero_and_uncomputed_areas():
    assert antenna_statements(None) == []
    assert antenna_statements({"status": "not_computed", "reason": "opt_in_off"}) == []
    block = {
        "status": "computed",
        "gate_area_um2": 0.0,
        "diff_area_um2": 0.123456789,
        "partial_metal_area_um2": [
            {"layer": "met1", "area_um2": 0.0},
            {"layer": "li1", "area_um2": 0.5},
        ],
    }
    assert antenna_statements(block) == [
        "ANTENNADIFFAREA 0.123457",
        "ANTENNAPARTIALMETALAREA 0.500000 LAYER li1",
    ]
