"""Issue #12562 on the **pinned** sky130 ``sky130.lvs`` and gf180mcu
``gf180mcu.lvs`` runsets: converted resistor and MIM cards compared by the
real runset.

Skips cleanly when the standalone ``klayout`` binary or a matching install is
absent; the hermetic coverage is in ``tests/test_lvs_runset_value_slots.py``.
Measured with KLayout 0.30.12 and open_pdks ``f6eeac7dad08``. Each layout is a
``klt gen`` cell with one label per port on the port layer's label datatype,
so that the two-terminal devices keep their nets.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import pdk, runset_launch
from klayout_tools.gen import generate
from klayout_tools.lvs import run_lvs
from test_lvs_runset_label_scope_pdk import _pinned_deck, needs_klayout

GENERIC = "sky130_fd_pr__res_generic_po"
XHIGH = "sky130_fd_pr__res_xhigh_po_1p41"
MIM = "sky130_fd_pr__model__cap_mim"
MIM_CALL = "sky130_fd_pr__cap_mim_m3_1"
#: The runset's own class names: ``deck: "sky130"`` alone writes klt's.
SKY130_MAP = {
    GENERIC: {"kind": "resistor", "class": GENERIC},
    XHIGH: {"kind": "resistor", "class": XHIGH, "width_um": 1.41},
    MIM_CALL: {"kind": "capacitor", "class": MIM},
}
GENERIC_PARAMS = {"num": 1, "dummy": 0, "length_um": 10.8, "width_um": 2.0}
XHIGH_PARAMS = {"dummy": 0, "length_um": 10.0, "width_um": 1.41, "flavor": "xhigh"}
MIM_PARAMS = {"num": 1, "plate_w_um": 10, "plate_h_um": 5}


def _sky130_deck() -> str:
    return _pinned_deck("sky130A", "sky130", "lvs/sky130.lvs", "tech/lvs/sky130.lvs")


def _gf180_deck() -> str:
    return _pinned_deck(
        "gf180mcuD", "gf180mcu", "tech/lvs/gf180mcu.lvs", "lvs/gf180mcu.lvs"
    )


def _cell(tmp_path, variant, generator, params, names, datatype=5, stem="cell"):
    """Generate one cell and label its ports; returns ``(gds, ports)``."""
    gds = tmp_path / f"{stem}.gds"
    report = generate(
        {
            "generator": generator,
            "pdk": {"variant": variant, "root": pdk.find_pdk(variant=variant)["root"]},
            "params": params,
            "options": {"cell_name": stem.upper(), "output": str(gds)},
        }
    )
    ly = kdb.Layout()
    ly.read(str(gds))
    _label(ly, ly.top_cell(), report["ports"], names, datatype)
    ly.write(str(gds))
    return gds, report["ports"]


def _label(ly, cell, ports, names, datatype, dy=0):
    """Label each port ``names`` covers; ``dy`` shifts a placed cell's ports."""
    for port in ports:
        if port["name"] not in names:
            continue
        layer = ly.layer(port["layer"]["layer"], datatype)
        x, y = round(port["x_um"] / ly.dbu), round(port["y_um"] / ly.dbu) + dy
        cell.shapes(layer).insert(
            kdb.Text(names[port["name"]], kdb.Trans(kdb.Point(x, y)))
        )


def _run(
    tmp_path, gds: Path, top: str, cards: str, pins: str, *, deck_file=None, **ref
):
    """``(report, staged cards)`` of one real runset run."""
    (tmp_path / "ref.sp").write_text(f".subckt {top} {pins}\n{cards}\n.ends\n")
    reference = {
        "netlist": str(tmp_path / "ref.sp"),
        "form": "subckt-call",
        "deck": "sky130",
        "device_map": SKY130_MAP,
        **ref,
    }
    request = {
        "engine": "klayout-runset",
        "deck_file": deck_file or _sky130_deck(),
        "layout": {"file": str(gds), "top": top},
        "reference": {k: v for k, v in reference.items() if v is not None},
    }
    seen = {}
    real = runset_launch.run_runset

    def spy(**kw):
        with open(kw["reference"]) as handle:
            seen["cards"] = [
                line for line in handle.read().splitlines() if line[:1] in "RC"
            ]
        return real(**kw)

    runset_launch.run_runset = spy
    try:
        report = run_lvs(json.dumps(request))
    finally:
        runset_launch.run_runset = real
    return report, seen["cards"]


def _errors(report) -> set[str]:
    return {m["category"] for m in report["mismatches"] if m["severity"] == "error"}


@needs_klayout
def test_generic_po_resistor_matches_without_a_positional_value(tmp_path):
    _sky130_deck()
    gds, _ = _cell(
        tmp_path, "sky130A", "res_array", GENERIC_PARAMS, {"R0_A": "a", "R0_B": "b"}
    )
    report, cards = _run(tmp_path, gds, "CELL", f"XR1 a b {GENERIC} L=10.8 W=2", "a b")
    assert cards == [f"R1 a b {GENERIC} L=10.8U W=2U"]
    assert report["status"] == "match" and not _errors(report)
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    assert report["counts"]["nets"] == {"layout": 2, "reference": 2, "matched": 2}
    assert report["device_census"]["reference_source"] == {GENERIC.upper(): 1}

    wrong, _ = _run(tmp_path, gds, "CELL", f"XR1 a b {GENERIC} L=12 W=2", "a b")
    assert wrong["status"] == "mismatch"
    assert "device.unmatched" in _errors(wrong)


@needs_klayout
@pytest.mark.parametrize("bulk", ["sub", "0"], ids=["named-bulk", "bulk-on-node-0"])
def test_xhigh_resistor_still_matches_with_its_bulk(tmp_path, bulk):
    _sky130_deck()
    gds, _ = _cell(
        tmp_path,
        "sky130A",
        "res_array",
        {"num": 1, **XHIGH_PARAMS},
        {"R0_A": "a", "R0_B": "b"},
    )
    report, cards = _run(
        tmp_path, gds, "CELL", f"XR1 a b {bulk} {XHIGH} L=10", f"a b {bulk}"
    )
    assert cards == [f"R1 a b {bulk} {XHIGH} L=10U W=1.41U"]
    assert report["status"] == "match" and not _errors(report)
    assert report["counts"]["devices"]["matched"] == 1
    # An unconnected substrate takes the runset's default name.
    assert ("sky130_gnd", bulk.upper()) in {
        (row["layout"], row["reference"]) for row in report["net_correspondence"]
    }


@needs_klayout
@pytest.mark.parametrize("native_first", [False, True])
def test_native_grounded_bulk_card_keeps_its_bulk_beside_a_converted_call(
    tmp_path, native_first
):
    """The native card's ``0`` is its bulk node. A filter that stripped a
    ``0`` before the class made the runset abort on a two-net card here."""
    _sky130_deck()
    gds, _ = _cell(
        tmp_path,
        "sky130A",
        "res_array",
        {"num": 2, **XHIGH_PARAMS},
        {"R0_A": "a", "R0_B": "b", "R1_A": "c", "R1_B": "d"},
    )
    cards = [f"XR1 a b 0 {XHIGH} L=10", f"R2 c d 0 {XHIGH} L=10u W=1.41u"]
    if native_first:
        cards.reverse()
    report, staged = _run(tmp_path, gds, "CELL", "\n".join(cards), "a b c d")
    assert sorted(staged) == [
        f"R1 a b 0 {XHIGH} L=10U W=1.41U",
        f"R2 c d 0 {XHIGH} L=10u W=1.41u",
    ]
    assert report["status"] == "match" and not _errors(report)
    assert report["counts"]["devices"]["matched"] == 2
    assert report["device_census"]["reference_source"] == {XHIGH.upper(): 2}


@needs_klayout
@pytest.mark.parametrize(
    ("generator", "params", "names", "call", "device_class"),
    [
        (
            "cap_array",
            MIM_PARAMS,
            {"C0_BOT": "a", "C0_TOP": "b"},
            f"XC1 a b {MIM_CALL} W=10 L=5",
            MIM,
        ),
        (
            "res_array",
            GENERIC_PARAMS,
            {"R0_A": "a", "R0_B": "b"},
            f"XR1 a b {GENERIC} L=10.8 W=2",
            GENERIC,
        ),
    ],
    ids=["mim-capacitor", "generic-po-resistor"],
)
def test_undefined_call_beside_a_converted_card_is_a_mismatch(
    tmp_path, generator, params, names, call, device_class
):
    _sky130_deck()
    gds, _ = _cell(tmp_path, "sky130A", generator, params, names)
    clean, _ = _run(tmp_path, gds, "CELL", call, "a b")
    assert clean["status"] == "match" and not _errors(clean)
    assert clean["device_census"]["reference_source"] == {device_class.upper(): 1}

    report, _ = _run(tmp_path, gds, "CELL", f"{call}\nXU9 a b no_such_block", "a b")
    assert report["status"] == "mismatch"
    assert _errors(report) == {"reference.unresolved_subckt_call"}
    found = [
        m["subcircuit"]["reference"]
        for m in report["mismatches"]
        if m["category"] == "reference.unresolved_subckt_call"
    ]
    assert found == ["NO_SUCH_BLOCK"]
    assert report["device_census"]["reference_source"] == {device_class.upper(): 1}


@needs_klayout
def test_source_census_counts_each_class_of_a_mixed_block(tmp_path):
    _sky130_deck()
    parts = [
        ("rgen", "res_array", GENERIC_PARAMS, {"R0_A": "a1", "R0_B": "b1"}),
        (
            "rxh",
            "res_array",
            {"num": 2, **XHIGH_PARAMS},
            {"R0_A": "a2", "R0_B": "b2", "R1_A": "a3", "R1_B": "b3"},
        ),
        ("cmim", "cap_array", MIM_PARAMS, {"C0_BOT": "a4", "C0_TOP": "b4"}),
    ]
    ly = kdb.Layout()
    placed = []
    for index, (stem, generator, params, names) in enumerate(parts):
        gds, ports = _cell(tmp_path, "sky130A", generator, params, {}, stem=stem)
        ly.read(str(gds))
        placed.append((stem.upper(), ports, names, index * 20000))
    top = ly.create_cell("MIX")
    for cell, ports, names, dy in placed:
        top.insert(
            kdb.CellInstArray(ly.cell(cell).cell_index(), kdb.Trans(kdb.Point(0, dy)))
        )
        _label(ly, top, ports, names, 5, dy)
    top.flatten(True)
    mix = tmp_path / "mix.gds"
    ly.write(str(mix))

    report, _ = _run(
        tmp_path,
        mix,
        "MIX",
        f"XR1 a1 b1 {GENERIC} L=10.8 W=2\n"
        f"XR2 a2 b2 sub {XHIGH} L=10\n"
        f"XR3 a3 b3 sub {XHIGH} L=10\n"
        f"XC1 a4 b4 {MIM_CALL} W=10 L=5",
        "a1 b1 a2 b2 a3 b3 a4 b4 sub",
    )
    assert report["status"] == "match" and not _errors(report)
    expected = {MIM.upper(): 1, GENERIC.upper(): 1, XHIGH.upper(): 2}
    census = report["device_census"]
    assert census["reference_source"] == expected
    assert census["reference"] == expected
    assert {k.upper(): v for k, v in census["layout"].items()} == expected
    assert census["reference_source_subcircuits"] == {}


@needs_klayout
@pytest.mark.parametrize("bulk", ["sub", "0"], ids=["named-bulk", "bulk-on-node-0"])
def test_gf180mcu_resistor_keeps_its_value_slot_and_matches(tmp_path, bulk):
    """gf180mcu's reader tries the stock parse first: without the value,
    ``R1 a b 0 ppolyf_u`` would be a value and no bulk."""
    deck = _gf180_deck()
    gds, _ = _cell(
        tmp_path,
        "gf180mcuD",
        "res_array",
        {"num": 1, "dummy": 0, "length_um": 10.0, "width_um": 1.0},
        {"R0_A": "a", "R0_B": "b"},
        datatype=10,
    )
    report, cards = _run(
        tmp_path,
        gds,
        "CELL",
        f"XR1 a b {bulk} ppolyf_u r_width=1u r_length=10u",
        f"a b {bulk}",
        deck_file=deck,
        deck="gf180mcu",
        device_map=None,
    )
    assert cards == [f"R1 a b {bulk} 0 ppolyf_u L=10U W=1U"]
    assert report["status"] == "match" and not _errors(report)
    assert report["counts"]["devices"]["matched"] == 1
    assert report["device_census"]["reference_source"] == {"PPOLYF_U": 1}
