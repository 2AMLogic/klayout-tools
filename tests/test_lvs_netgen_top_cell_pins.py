"""Netgen engine top-cell pin promotion for inline extraction (issue #9875)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import klayout.db as kdb
import pytest

from klayout_tools import lvs, lvs_netgen
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_netgen import _parse_netgen_report
from test_lvs import _SKIP_NO_NETGEN, _write, _write_request

SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "schemas"
    / "lvs-response.schema.json"
)

_GF_COMP = (22, 0)
_GF_POLY = (30, 0)
_GF_NWELL = (21, 0)
_GF_NPLUS = (32, 0)
_GF_PPLUS = (31, 0)
_GF_CONT = (33, 0)
_GF_M1 = (34, 0)
_GF_M1_LBL = (34, 10)
_GF_VIA1 = (35, 0)
_GF_M2 = (36, 0)
_GF_M2_LBL = (36, 10)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def _draw_gf_inverter(
    layout: kdb.Layout, cell: kdb.Cell, *, nmos_w: int = 1000, pmos_w: int = 1000
) -> None:
    """One gf180mcu CMOS inverter with well/substrate taps and child pin labels."""
    boxes = (
        (*_GF_COMP, kdb.Box(0, 0, 2000, nmos_w)),
        (*_GF_NPLUS, kdb.Box(-100, -100, 2100, nmos_w + 100)),
        (*_GF_COMP, kdb.Box(0, 2000, 2000, 2000 + pmos_w)),
        (*_GF_PPLUS, kdb.Box(-100, 1900, 2100, 2000 + pmos_w + 100)),
        (*_GF_NWELL, kdb.Box(-600, 1500, 2600, 2000 + pmos_w + 500)),
        (*_GF_POLY, kdb.Box(800, -200, 1200, 2000 + pmos_w + 200)),
        (*_GF_CONT, kdb.Box(900, 1400, 1100, 1600)),
        (*_GF_M1, kdb.Box(850, 1350, 1150, 1650)),
        (*_GF_M1, kdb.Box(1700, 200, 1900, 2800)),
        (*_GF_COMP, kdb.Box(-450, 2400, -150, 2700)),
        (*_GF_NPLUS, kdb.Box(-500, 2350, -100, 2750)),
        (*_GF_CONT, kdb.Box(-380, 2470, -220, 2630)),
        (*_GF_M1, kdb.Box(-450, 2400, 400, 2700)),
        (*_GF_COMP, kdb.Box(-450, 200, -150, 500)),
        (*_GF_PPLUS, kdb.Box(-500, 150, -100, 550)),
        (*_GF_CONT, kdb.Box(-380, 270, -220, 430)),
        (*_GF_M1, kdb.Box(-450, 200, 400, 500)),
    )
    for y0 in (0, 2000):
        boxes += (
            (*_GF_CONT, kdb.Box(100, y0 + 300, 300, y0 + 700)),
            (*_GF_CONT, kdb.Box(1700, y0 + 300, 1900, y0 + 700)),
            (*_GF_M1, kdb.Box(0, y0 + 200, 400, y0 + 800)),
            (*_GF_M1, kdb.Box(1600, y0 + 200, 2000, y0 + 800)),
        )
    for layer, dt, box in boxes:
        cell.shapes(layout.layer(layer, dt)).insert(box)
    for text, x, y in (
        ("A", 1000, 1500),
        ("Y", 1800, 1500),
        ("VDD", 200, 2500),
        ("VSS", 200, 400),
        ("VNW", -300, 2550),
        ("VPW", -300, 350),
    ):
        cell.shapes(layout.layer(*_GF_M1_LBL)).insert(kdb.Text(text, kdb.Trans(x, y)))


def _make_gf_block_layout(
    *,
    asymmetric: bool = True,
    missing_port: str | None = None,
    swap_inputs: bool = False,
) -> kdb.Layout:
    """Two-path gf180mcu block: IN1 -> inv1 -> inv2 -> OUT1 and IN2 -> inv3 -> OUT2."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("MCPU_MINI")
    inv1 = layout.create_cell("SC_INV_1")
    _draw_gf_inverter(layout, inv1, nmos_w=1000, pmos_w=1000)
    if asymmetric:
        inv2 = layout.create_cell("SC_INV_2")
        _draw_gf_inverter(layout, inv2, nmos_w=1200, pmos_w=1200)
    else:
        inv2 = inv1

    top.insert(kdb.CellInstArray(inv1.cell_index(), kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(inv1.cell_index(), kdb.Trans(6000, 0)))
    top.insert(kdb.CellInstArray(inv2.cell_index(), kdb.Trans(0, 8000)))
    if not asymmetric:
        top.insert(kdb.CellInstArray(inv2.cell_index(), kdb.Trans(6000, 8000)))

    for box in (
        kdb.Box(1700, 1400, 6900, 1600),
        kdb.Box(100, -600, 300, 400),
        kdb.Box(6100, -600, 6300, 400),
        kdb.Box(100, 7400, 300, 8400),
        kdb.Box(-800, -600, 6300, -400),
        kdb.Box(-800, -600, -600, 7600),
        kdb.Box(-800, 7400, 300, 7600),
        kdb.Box(100, 2600, 300, 4000),
        kdb.Box(6100, 2600, 6300, 4000),
        kdb.Box(100, 10600, 300, 12000),
        kdb.Box(100, 3800, 8600, 4000),
        kdb.Box(8400, 3800, 8600, 12000),
        kdb.Box(100, 11800, 8600, 12000),
    ):
        top.shapes(layout.layer(*_GF_M1)).insert(box)

    if not asymmetric:
        for box in (
            kdb.Box(1700, 9400, 6900, 9600),
            kdb.Box(6100, 7400, 6300, 8400),
            kdb.Box(100, 7400, 6300, 7600),
            kdb.Box(6100, 10600, 6300, 12000),
            kdb.Box(100, 11800, 6300, 12000),
        ):
            top.shapes(layout.layer(*_GF_M1)).insert(box)

    diode_cell = layout.create_cell("SC_DIODE")
    diode_cell.shapes(layout.layer(*_GF_M1)).insert(kdb.Box(0, 0, 300, 300))
    diode_cell.shapes(layout.layer(*_GF_M1_LBL)).insert(
        kdb.Text("DIODE", kdb.Trans(150, 150))
    )
    top.insert(kdb.CellInstArray(diode_cell.cell_index(), kdb.Trans(1700, 1350)))

    in1_name, in2_name = ("IN2", "IN1") if swap_inputs else ("IN1", "IN2")
    out2_x = 1800 if asymmetric else 7800
    ports = [
        (in1_name, 1000, 1500),
        ("OUT1", 7800, 1500),
        (in2_name, 1000, 9500),
        ("OUT2", out2_x, 9500),
        ("VDD", 8500, 7000),
        ("VSS", -700, 4000),
    ]
    for name, x, y in ports:
        if name == missing_port:
            continue
        top.shapes(layout.layer(*_GF_VIA1)).insert(
            kdb.Box(x - 50, y - 50, x + 50, y + 50)
        )
        top.shapes(layout.layer(*_GF_M2)).insert(
            kdb.Box(x - 100, y - 100, x + 100, y + 100)
        )
        top.shapes(layout.layer(*_GF_M2_LBL)).insert(kdb.Text(name, kdb.Trans(x, y)))
    return layout


def _gf_block_reference(*, asymmetric: bool = True) -> str:
    if asymmetric:
        return """\
.subckt sc_inv_1 A Y VDD VSS
XMN Y A VSS VSS nfet_03v3 W=1U L=0.4U
XMP Y A VDD VDD pfet_03v3 W=1U L=0.4U
.ends
.subckt sc_inv_2 A Y VDD VSS
XMN Y A VSS VSS nfet_03v3 W=1.2U L=0.4U
XMP Y A VDD VDD pfet_03v3 W=1.2U L=0.4U
.ends
.subckt MCPU_MINI IN1 OUT1 IN2 OUT2 VDD VSS
X1 IN1 n_mid VDD VSS sc_inv_1
X2 n_mid OUT1 VDD VSS sc_inv_1
X3 IN2 OUT2 VDD VSS sc_inv_2
.ends
"""
    return """\
.subckt sc_inv_1 A Y VDD VSS
XMN Y A VSS VSS nfet_03v3 W=1U L=0.4U
XMP Y A VDD VDD pfet_03v3 W=1U L=0.4U
.ends
.subckt MCPU_MINI IN1 OUT1 IN2 OUT2 VDD VSS
X1 IN1 n_mid1 VDD VSS sc_inv_1
X2 n_mid1 OUT1 VDD VSS sc_inv_1
X3 IN2 n_mid2 VDD VSS sc_inv_1
X4 n_mid2 OUT2 VDD VSS sc_inv_1
.ends
"""


def _run_block_lvs(
    tmp_path: Path,
    *,
    engine: str,
    asymmetric: bool = True,
    missing_port: str | None = None,
    swap_inputs: bool = False,
    layout_extra: dict | None = None,
    options_extra: dict | None = None,
) -> dict:
    gds_name = f"block_{engine}_{asymmetric}_{missing_port}_{swap_inputs}.gds"
    gds_path = tmp_path / gds_name
    _make_gf_block_layout(
        asymmetric=asymmetric,
        missing_port=missing_port,
        swap_inputs=swap_inputs,
    ).write(str(gds_path))
    ref_path = _write(
        tmp_path / f"ref_{asymmetric}.spice",
        _gf_block_reference(asymmetric=asymmetric),
    )
    request = {
        "engine": engine,
        "layout": {
            "file": str(gds_path),
            "deck": "gf180mcu",
            "top": "MCPU_MINI",
            **(layout_extra or {}),
        },
        "reference": {
            "netlist": ref_path,
            "form": "subckt-call",
            "deck": "gf180mcu",
            "top": "MCPU_MINI",
        },
        "options": {"flatten_reference": True, **(options_extra or {})},
    }
    return run_lvs(_write_request(tmp_path / "req.json", request))


@_SKIP_NO_NETGEN
def test_netgen_and_klayout_both_match_block_with_subcell_pin_labels(
    tmp_path: Path, monkeypatch
):
    """Both engines match without extra pin options; netgen promotes only
    top-cell labels as clean port names while lower-cell labels still name nets."""
    captured_spice: list[str] = []
    real_run = lvs_netgen.subprocess.run

    def spy_run(cmd, *args, **kwargs):
        if len(cmd) >= 4 and cmd[2] == "lvs":
            layout_spice = cmd[3].split(" ", 1)[0]
            captured_spice.append(Path(layout_spice).read_text(encoding="utf-8"))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(lvs_netgen.subprocess, "run", spy_run)

    klayout_report = _run_block_lvs(tmp_path, engine="klayout")
    netgen_report = _run_block_lvs(tmp_path, engine="netgen")

    assert klayout_report["status"] == "match"
    assert netgen_report["status"] == "match", netgen_report["mismatches"]
    assert netgen_report["counts"]["pins"] == {
        "layout": 6,
        "reference": 6,
        "matched": 6,
    }
    assert netgen_report["top_cell_pins"] is True

    (spice_text,) = captured_spice
    header = next(
        line for line in spice_text.splitlines() if line.startswith(".SUBCKT MCPU_MINI")
    )
    pins = set(header.split()[2:])
    assert pins == {"IN1", "OUT1", "IN2", "OUT2", "VDD", "VSS"}
    assert "DIODE" in spice_text
    assert "DIODE" not in pins

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(netgen_report, schema)

    report_path = tmp_path / "netgen_report.json"
    report_path.write_text(json.dumps(netgen_report), encoding="utf-8")
    replayed = rerun_lvs_report(str(report_path))
    assert replayed["status"] == "match", replayed["drift"]
    assert replayed["drift"] == []


@_SKIP_NO_NETGEN
def test_netgen_missing_top_level_port_reported_by_both_engines(tmp_path: Path):
    """Removing a top-level port label (leaving child labels intact) is caught."""
    netgen_report = _run_block_lvs(tmp_path, engine="netgen", missing_port="IN2")
    assert netgen_report["status"] == "mismatch"
    assert netgen_report["counts"]["pins"]["layout"] == 5
    assert netgen_report["counts"]["pins"]["reference"] == 6
    assert any(
        m["category"] == lvs.CATEGORY_PIN_UNMATCHED for m in netgen_report["mismatches"]
    )

    klayout_report = _run_block_lvs(
        tmp_path,
        engine="klayout",
        missing_port="IN2",
        layout_extra={"top_cell_pins": True},
        options_extra={"strict_top_level_pin_count": True},
    )
    assert klayout_report["status"] == "mismatch"
    assert any(
        m["category"] == lvs.CATEGORY_PIN_COUNT for m in klayout_report["mismatches"]
    )


@_SKIP_NO_NETGEN
@pytest.mark.parametrize("asymmetric", [False, True])
def test_netgen_swapped_top_level_ports_reported_by_both_engines(
    tmp_path: Path, asymmetric: bool
):
    """Swapping IN1 and IN2 in the top cell is caught on both symmetric and
    asymmetric topologies."""
    netgen_report = _run_block_lvs(
        tmp_path, engine="netgen", asymmetric=asymmetric, swap_inputs=True
    )
    assert netgen_report["status"] == "mismatch"

    klayout_report = _run_block_lvs(
        tmp_path,
        engine="klayout",
        asymmetric=asymmetric,
        swap_inputs=True,
        layout_extra={"label_scope": "top"},
        options_extra={"anchor_top_level_pins": True},
    )
    assert klayout_report["status"] == "mismatch"


@_SKIP_NO_NETGEN
def test_netgen_explicit_top_cell_pins_false_opt_out_and_rerun(tmp_path: Path):
    """Explicitly passing top_cell_pins: false opts out, fails pin matching on
    extra sub-cell pins, and replays cleanly under --rerun."""
    report = _run_block_lvs(
        tmp_path,
        engine="netgen",
        layout_extra={"top_cell_pins": False},
    )
    assert report["status"] == "mismatch"
    assert report["counts"]["pins"]["layout"] > report["counts"]["pins"]["reference"]
    assert report["top_cell_pins"] is False
    assert any(
        m["category"] == lvs.CATEGORY_PIN_UNMATCHED for m in report["mismatches"]
    )

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(report, schema)

    report_path = tmp_path / "opt_out.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    replayed = rerun_lvs_report(str(report_path))
    assert replayed["status"] == "match", replayed["drift"]
    assert replayed["drift"] == []
    assert replayed["fresh"]["top_cell_pins"] is False


def test_parse_netgen_report_pin_list_altered_and_swapped_and_renamed():
    """Older netgen builds print Result: Circuits match uniquely. even when the
    top-level pin table was altered or swapped; different naming conventions
    stay a match."""
    rule = "-" * 40

    def _pin_block(cell: str, rows: list[str], tail_line: str) -> str:
        body = "\n".join(rows)
        return (
            f"Subcircuit pins:\nCircuit 1: {cell} |Circuit 2: {cell}\n"
            f"{rule}|{rule}\n{body}\n{rule}{rule}\n{tail_line}\n"
            "Circuits match uniquely.\n"
        )

    ok_stdout = "Result: Circuits match uniquely.\n"
    altered = _pin_block(
        "TOP",
        ["IN1 | IN1", "(no matching pin) | IN2"],
        "Cell pin lists for TOP and TOP altered to match.",
    )
    status, mismatches = _parse_netgen_report(altered, stdout=ok_stdout)
    assert status == "mismatch"
    assert [m["category"] for m in mismatches] == [lvs.CATEGORY_PIN_UNMATCHED]

    swapped = _pin_block(
        "TOP",
        ["IN2 | IN1 **Mismatch**", "IN1 | IN2 **Mismatch**", "VDD | VDD"],
        "Cell pin lists are equivalent.",
    )
    status, mismatches = _parse_netgen_report(swapped, stdout=ok_stdout)
    assert status == "mismatch"
    assert [m["category"] for m in mismatches] == [lvs.CATEGORY_PIN_UNMATCHED]

    renamed = _pin_block(
        "TOP",
        ["A | IN1 **Mismatch**", "Y | OUT1 **Mismatch**", "VDD | VDD"],
        "Cell pin lists are equivalent.",
    )
    status, mismatches = _parse_netgen_report(renamed, stdout=ok_stdout)
    assert (status, mismatches) == ("match", [])

    subcell_then_top = altered.replace("TOP", "SUB") + _pin_block(
        "TOP", ["IN1 | IN1", "IN2 | IN2"], "Cell pin lists are equivalent."
    )
    status, mismatches = _parse_netgen_report(subcell_then_top, stdout=ok_stdout)
    assert (status, mismatches) == ("match", [])


def test_netgen_top_cell_pins_default_respects_other_pin_options():
    """Explicit pin-selection options disable the netgen top_cell_pins default."""
    from klayout_tools.lvs_pin_options import parse_layout_pin_options

    klayout_default = parse_layout_pin_options({}, engine="klayout")
    assert klayout_default.top_cell_pins_only is False
    assert klayout_default.echo == {}

    netgen_default = parse_layout_pin_options({}, engine="netgen")
    assert netgen_default.top_cell_pins_only is True
    assert netgen_default.echo == {"top_cell_pins": True}

    netgen_opt_out = parse_layout_pin_options({"top_cell_pins": False}, engine="netgen")
    assert netgen_opt_out.top_cell_pins_only is False
    assert netgen_opt_out.echo == {"top_cell_pins": False}

    for spec in (
        {"declared_pins": ["IN1"]},
        {"pin_source_cells": ["SC_INV_1"]},
        {"def_pins": "pins.def"},
        {"label_scope": "top", "deck": "gf180mcu"},
    ):
        opts = parse_layout_pin_options(spec, engine="netgen")
        assert opts.top_cell_pins_only is False
        assert "top_cell_pins" not in opts.echo


def test_top_pin_name_alias_disambiguates_same_named_below_top_internal_net(
    tmp_path: Path,
):
    """When a top-cell port is renamed from a joined name (e.g. ``I,A`` -> ``A``)
    and a below-top internal net also carries ``A``, the port keeps ``A`` and
    the internal net receives ``A$1``."""
    from klayout_tools.extract_netlist_write import write_spice_netlist
    from klayout_tools.extract_top_cell_pins import (
        _BELOW_TOP_IDS,
        _TOP_CELL_PIN_NAMES,
    )

    nl = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    nl.add(circuit)
    dc = kdb.DeviceClassResistor()
    dc.name = "RES"
    nl.add(dc)
    port_net = circuit.create_net("A,I")
    port_net.cluster_id = 1
    circuit.connect_pin(circuit.create_pin("A,I"), port_net)
    internal_net = circuit.create_net("A")
    internal_net.cluster_id = 2
    gnd_net = circuit.create_net("VSS")
    gnd_net.cluster_id = 3
    circuit.connect_pin(circuit.create_pin("VSS"), gnd_net)
    r1 = circuit.create_device(dc, "R1")
    r1.connect_terminal("A", port_net)
    r1.connect_terminal("B", internal_net)
    r2 = circuit.create_device(dc, "R2")
    r2.connect_terminal("A", internal_net)
    r2.connect_terminal("B", gnd_net)
    circuit.set_property(_BELOW_TOP_IDS, [2])
    circuit.set_property(_TOP_CELL_PIN_NAMES, [[1, "A"]])

    out = tmp_path / "top_pin_alias.spice"
    writer = kdb.NetlistSpiceWriter()
    writer.use_net_names = True
    write_spice_netlist(nl, str(out), writer, "test", top_pin_names=True)

    text = out.read_text(encoding="utf-8")
    header = next(line for line in text.splitlines() if line.startswith(".SUBCKT TOP"))
    assert set(header.split()[2:]) == {"A", "VSS"}
    assert "A$1" in text
    assert port_net.name == "A,I"
    assert internal_net.name == "A"
