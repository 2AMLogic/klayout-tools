"""ASAP7 macro boundaries in extraction and gate-level LVS (#12082)."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.lvs import run_lvs
from test_asap7_finfet import _CELL_CDL, _draw_device, _write
from test_place_and_route_spef_macro import _write_macro_lef_with_ports

PINS = ("A", "B", "VDDPE", "VSS")
PORTS = ("REQ", "ACK", "VDD", "VSS")


def _fixture(
    tmp_path,
    *,
    fault=None,
    pin_source="labels",
    hierarchical=False,
    rails=("VDD", "VSS"),
    macro_name="RAM",
):
    layout = _draw_device(fins=3)
    top = layout.cell("TOP")
    if hierarchical:
        top.name = "MYN"
        top = layout.create_cell("TOP")
        top.insert(kdb.CellInstArray(layout.cell("MYN").cell_index(), kdb.Trans()))
        # Land parent wires on the gate and the two diffusion contacts.
        for layer, x, y, name in (
            (7, 320, 550, "G"),
            (19, 200, -120, "S"),
            (19, 400, 800, "D"),
        ):
            top.shapes(layout.layer(layer, 0)).insert(
                kdb.Box(x - 8, y - 8, x + 8, y + 8)
            )
            top.shapes(layout.layer(layer, 251)).insert(kdb.Text(name, kdb.Trans(x, y)))
    master = layout.create_cell(macro_name)
    # A nested transistor must disappear even when the LEF supplies every pin.
    core = layout.create_cell("BIT")
    bit_layout = _draw_device(fins=2)
    core.copy_tree(bit_layout.cell("TOP"))
    master.insert(kdb.CellInstArray(core.cell_index(), kdb.Trans(0, 4000)))
    offset = 1600
    top.insert(kdb.CellInstArray(master.cell_index(), kdb.Trans(offset, 0)))
    m1, v1, m2 = (layout.layer(i, 0) for i in (19, 21, 20))
    lef_boxes = {}
    for i, (pin, port) in enumerate(zip(PINS, (*PORTS[:2], *rails), strict=True)):
        y = 100 + i * 200
        x = offset + 400 + i * 200
        pad = kdb.Box(0, y - 20, 240, y + 20)
        if pin_source in ("labels", "both"):
            master.shapes(m1).insert(pad)
            label = "RENAMED" if fault == "pin_name" and pin == "A" else pin
            master.shapes(layout.layer(19, 251)).insert(
                kdb.Text(label, kdb.Trans(20, y))
            )
        lef_boxes[pin] = [v * layout.dbu for v in (0, y - 20, 240, y + 20)]
        start = 300 if fault == "pad_cut" and pin == "A" else 220
        top.shapes(m1).insert(kdb.Box(offset + start, y - 12, offset + 1100, y + 12))
        top.shapes(m2).insert(kdb.Box(x - 12, 0, x + 12, 1000))
        top.shapes(layout.layer(20, 251)).insert(kdb.Text(port, kdb.Trans(x, 900)))
        column = i
        if fault == "swap" and i < 2:
            column = 1 - i
        if fault == "supply" and pin == "VDDPE":
            column = 3
        if fault == "rail_swap" and i >= 2:
            column = 5 - i
        if fault == "cut" and pin == "A":
            continue
        via_x = offset + 400 + column * 200
        top.shapes(v1).insert(kdb.Box(via_x - 8, y - 8, via_x + 8, y + 8))
    spec = {
        "file": _write(layout, tmp_path),
        "deck": "asap7",
        "top": "TOP",
        "abstract_cells": ["RA*"],
    }
    if pin_source in ("lef", "both"):
        path = _write_macro_lef_with_ports(
            tmp_path / "macro.lef",
            macro_name,
            lef_boxes,
            layers=dict.fromkeys(PINS, "M1"),
        )
        spec["abstract_cell_lef"] = [str(path)]
    return spec


def _compare(
    tmp_path,
    *,
    extra_pin=None,
    nfin=3,
    options=None,
    hints=None,
    edit=None,
    rails=("VDD", "VSS"),
    macro_name="RAM",
    **kwargs,
):
    spec = _fixture(tmp_path, rails=rails, macro_name=macro_name, **kwargs)
    if edit:
        layout = kdb.Layout()
        layout.read(spec["file"])
        edit(layout)
        layout.write(spec["file"])
    cdl = tmp_path / "lib.cdl"
    cdl.write_text(
        _CELL_CDL.format(n=nfin)
        + f".SUBCKT {macro_name} VSS B VDDPE A\n.ENDS\n"
        + (f".SUBCKT AUX {extra_pin} VDD\n.ENDS\n" if extra_pin else "")
    )
    verilog = tmp_path / "top.v"
    macro_token = macro_name if macro_name.isidentifier() else f"\\{macro_name}"
    high, low = rails
    verilog.write_text(
        f"module TOP(S,G,D,REQ,ACK,{high},{low});\n"
        f"input S,G,REQ,ACK,{high},{low}; output D;\n"
        " MYN u0 (.G(G), .D(D), .S(S), .VSS(vsubs));\n"
        f" {macro_token} u1 (.B(ACK), .A(REQ), .VDDPE({high}), .VSS({low}));\n"
        + (f" AUX u2 (.{extra_pin}(VSS), .VDD(VDD));\n" if extra_pin else "")
        + "endmodule\n"
    )
    return run_lvs(
        json.dumps(
            {
                "layout": spec,
                "reference": {
                    "netlist": str(verilog),
                    "top": "TOP",
                    "form": "gate-level-verilog",
                    "pin_order_files": [str(cdl)],
                },
                "options": options or {},
                "hints": hints or {},
            }
        )
    )


@pytest.mark.parametrize("pin_source", ["labels", "lef"])
def test_extract_emits_named_macro_pins_and_only_the_external_transistor(
    tmp_path, pin_source
):
    spec = _fixture(tmp_path, pin_source=pin_source)
    out = tmp_path / "top.spice"
    report = run_extract(
        spec["file"],
        "asap7",
        top="TOP",
        output=str(out),
        abstract_cell_patterns=("RA*",),
        abstract_cell_lef_paths=tuple(spec.get("abstract_cell_lef", ())),
    )
    assert report["instantiated_device_counts"] == {"nmos_rvt": 1}
    assert report["abstracted_cells"] == [
        {
            "cell": "RAM",
            "pin_count": 4,
            "instance_count": 1,
            "resolution_source": "in_cell_labels"
            if pin_source == "labels"
            else "lef_abstract",
            "lef_path": None if pin_source == "labels" else str(tmp_path / "macro.lef"),
        }
    ]
    lines = out.read_text().upper().splitlines()
    pins = next(line.split()[2:] for line in lines if line.startswith(".SUBCKT RAM "))
    nodes = next(
        line.split()[1:-1]
        for line in lines
        if line.startswith("X") and line.endswith(" RAM")
    )
    assert dict(zip(pins, nodes, strict=True)) == dict(zip(PINS, PORTS, strict=True))


@pytest.mark.parametrize("pin_source", ["labels", "lef"])
def test_compares_the_macro_and_the_expanded_cell(tmp_path, pin_source):
    report = _compare(tmp_path, pin_source=pin_source)
    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == "match"


@pytest.mark.parametrize("fault", ["swap", "cut", "pad_cut", "supply"])
def test_wrong_macro_vias_mismatch_without_changing_any_standard_cell_wire(
    tmp_path, fault
):
    report = _compare(tmp_path, fault=fault)
    assert report["status"] == "mismatch"
    assert report["power_connectivity"]["status"] != "match"


def test_transistor_parameters_still_take_part(tmp_path):
    report = _compare(tmp_path, nfin=2)
    assert report["status"] == "mismatch"
    assert any(m["category"] == "device.property" for m in report["mismatches"])


@pytest.mark.parametrize("pin", ["VDDPE", "VSS"])
def test_other_unabstracted_stub_still_withholds_power(tmp_path, pin):
    report = _compare(tmp_path, extra_pin=pin)
    assert report["status"] == "match"
    assert report["power_connectivity"]["status"] == "unchecked"
    assert f"AUX ({pin}, VDD)" in report["power_connectivity"]["reason"]
    assert "RAM" not in report["power_connectivity"]["reason"]


@pytest.mark.parametrize("normalize_stacks", [False, True])
def test_automatic_flatten_keeps_literal_macro_name(tmp_path, normalize_stacks):
    report = _compare(
        tmp_path,
        macro_name="RAM[0]",
        options={"normalize_stacks": normalize_stacks},
    )
    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == "match"
    assert "(RAM[0])" in report["power_connectivity"]["reason"]


def test_missing_pin_source_reports_the_selected_master(tmp_path):
    spec = _fixture(tmp_path, pin_source="none")
    with pytest.raises(ExtractError, match="pins could not be resolved for 'RAM'"):
        run_extract(
            spec["file"],
            "asap7",
            output=str(tmp_path / "top.spice"),
            abstract_cell_patterns=("RAM",),
        )


@pytest.mark.parametrize(
    "options",
    [{}, {"flatten_layout": True}, {"flatten_layout": True, "normalize_stacks": True}],
)
def test_hierarchical_transistor_cell_beside_an_abstract_master(tmp_path, options):
    report = _compare(tmp_path, hierarchical=True, options=options)
    assert report["status"] == "match", report["mismatches"]
    assert report["power_connectivity"]["status"] == "match"


def test_macro_interface_must_match_by_name_even_at_equal_arity(tmp_path):
    report = _compare(tmp_path, fault="pin_name")
    assert report["status"] == "mismatch"
    assert report["power_connectivity"]["status"] != "match"
    missing = [
        m["net"] for m in report["mismatches"] if m["category"] == "pin.unmatched"
    ]
    assert {"layout": None, "reference": "A"} in missing
    assert {"layout": "RENAMED", "reference": None} in missing


def test_multiple_accesses_join_inside_each_placement_only(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("TOP")
    master = layout.create_cell("RAM[0]")
    m1 = layout.layer(19, 0)
    labels = layout.layer(19, 251)
    for x in (0, 200):
        master.shapes(m1).insert(kdb.Box(x, 0, x + 40, 40))
        master.shapes(labels).insert(kdb.Text("IO", kdb.Trans(x + 20, 20)))
    # One copy is rotated. Each connects the two distinct parent tracks on
    # its own IO, with no physical connection between placements.
    for i, rotation in enumerate((kdb.Trans.R0, kdb.Trans.R90)):
        trans = kdb.Trans(rotation, kdb.Vector(1000 * i, 0))
        top.insert(kdb.CellInstArray(master.cell_index(), trans))
        for x in (0, 200):
            top.shapes(m1).insert(trans * kdb.Box(x + 10, 20, x + 30, 100))
        top.shapes(labels).insert(kdb.Text(f"PORT{i}", trans * kdb.Trans(20, 80)))
    out = tmp_path / "top.spice"
    report = run_extract(
        _write(layout, tmp_path),
        "asap7",
        output=str(out),
        abstract_cell_patterns=("RAM*",),
    )
    assert report["abstracted_cells"][0]["instance_count"] == 2
    assert sorted(
        line.split()[1] for line in out.read_text().splitlines() if line.startswith("X")
    ) == ["PORT0", "PORT1"]
    assert report["net_count"] == 2


def test_concave_lef_pin_preserves_its_notch(tmp_path):
    # A separate parent wire runs inside the missing corner of the L.
    # Drawing the port's bbox would short it to the wire on the bottom arm.
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("TOP")
    master = layout.create_cell("RAM")
    top.insert(kdb.CellInstArray(master.cell_index(), kdb.Trans()))
    for y, name in ((50, "ON_PAD"), (300, "IN_NOTCH")):
        top.shapes(layout.layer(19, 0)).insert(kdb.Box(240, y, 600, y + 20))
        top.shapes(layout.layer(19, 251)).insert(kdb.Text(name, kdb.Trans(550, y + 10)))
    lef = tmp_path / "sram.lef"
    lef.write_text(
        "MACRO RAM\n PIN Q\n PORT\n LAYER M1 ;\n"
        " POLYGON 0 0 0.1 0 0.1 0.025 0.025 0.025 0.025 0.1 0 0.1 ;\n"
        " END\n END Q\nEND RAM\n"
    )
    out = tmp_path / "out.spice"
    report = run_extract(
        _write(layout, tmp_path),
        "asap7",
        output=str(out),
        abstract_cell_patterns=("RAM",),
        abstract_cell_lef_paths=(str(lef),),
    )
    assert {entry["name"] for entry in report["nets"]} == {"ON_PAD", "IN_NOTCH"}
    assert [
        line.split()[1:]
        for line in out.read_text().splitlines()
        if line.startswith("X")
    ] == [["ON_PAD", "RAM"]]


@pytest.mark.parametrize(
    "problem",
    ["missing_metal", "shorted_pins", "unknown_lef_layer", "iterated_lef_pad"],
)
def test_invalid_pin_geometry_fails_with_the_master_and_pin(tmp_path, problem):
    use_lef = problem in {"unknown_lef_layer", "iterated_lef_pad"}
    spec = _fixture(tmp_path, pin_source="lef" if use_lef else "labels")
    if use_lef:
        lef = tmp_path / "macro.lef"
        old, new = (
            ("LAYER M1", "LAYER UNKNOWN")
            if problem == "unknown_lef_layer"
            else (
                "RECT 0.0 0.02 0.06 0.03",
                "RECT ITERATE 0 0.02 0.06 0.03 DO 2 BY 1 STEP 0.1 0",
            )
        )
        lef.write_text(lef.read_text().replace(old, new, 1))
    else:
        layout = kdb.Layout()
        layout.read(spec["file"])
        pads = layout.cell("RAM").shapes(layout.layer(19, 0))
        if problem == "missing_metal":
            pads.clear()
        else:
            pads.insert(kdb.Box(0, 100, 20, 300))
        layout.write(spec["file"])
    with pytest.raises(ExtractError, match="RAM.*A"):
        run_extract(
            spec["file"],
            "asap7",
            output=str(tmp_path / "top.spice"),
            abstract_cell_patterns=("RAM",),
            abstract_cell_lef_paths=tuple(spec.get("abstract_cell_lef", ())),
        )


def test_parent_interface_reads_a_shared_child_before_its_own_abstraction(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.00025
    child = layout.create_cell("A")
    parent = layout.create_cell("Z")
    top = layout.create_cell("TOP")
    metal, labels = layout.layer(19, 0), layout.layer(19, 251)
    for x in (0, 200):
        child.shapes(metal).insert(kdb.Box(x, 0, x + 100, 100))
    child.shapes(labels).insert(kdb.Text("AIN", kdb.Trans(50, 50)))
    parent.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    parent.shapes(labels).insert(kdb.Text("ZOUT", kdb.Trans(250, 50)))
    for cell, x, pad in ((parent, 0, 250), (child, 1000, 50)):
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
        top.shapes(metal).insert(kdb.Box(x + pad, 50, x + pad + 10, 250))
        top.shapes(labels).insert(kdb.Text(f"P{x}", kdb.Trans(x + pad + 4, 200)))
    out = tmp_path / "top.spice"
    report = run_extract(
        _write(layout, tmp_path),
        "asap7",
        output=str(out),
        abstract_cell_patterns=("A", "Z"),
    )
    assert [(c["cell"], c["instance_count"]) for c in report["abstracted_cells"]] == [
        ("A", 1),
        ("Z", 1),
    ]
    assert sorted(
        line.split()[1:]
        for line in out.read_text().splitlines()
        if line.startswith("X")
    ) == [["P0", "Z"], ["P1000", "A"]]


def test_labelled_gate_stops_at_cut_and_well_uses_its_own_layer(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("TOP")
    master = layout.create_cell("RAM")
    top.insert(kdb.CellInstArray(master.cell_index(), kdb.Trans()))
    # The well and gate labels have the same coordinates. The gate cut
    # separates the right-hand parent route from the labelled left gate.
    for layer, name in [(1, "WELL"), (7, "GATE")]:
        master.shapes(layout.layer(layer, 0)).insert(kdb.Box(0, 0, 300, 60))
        master.shapes(layout.layer(layer, 251)).insert(
            kdb.Text(name, kdb.Trans(50, 30))
        )
    master.shapes(layout.layer(10, 0)).insert(kdb.Box(140, -20, 160, 80))
    for layer, x, name in [(1, 40, "BIAS"), (7, 40, "CTRL"), (7, 240, "OTHER")]:
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(x, 30, x + 20, 180))
        top.shapes(layout.layer(layer, 251)).insert(
            kdb.Text(name, kdb.Trans(x + 10, 150))
        )
    out = tmp_path / "top.spice"
    run_extract(
        _write(layout, tmp_path),
        "asap7",
        output=str(out),
        abstract_cell_patterns=("RAM",),
    )
    lines = out.read_text().upper().splitlines()
    pins = next(line.split()[2:] for line in lines if line.startswith(".SUBCKT RAM "))
    nets = next(line.split()[1:-1] for line in lines if line.startswith("X"))
    assert dict(zip(pins, nets, strict=True)) == {"GATE": "CTRL", "WELL": "BIAS"}
