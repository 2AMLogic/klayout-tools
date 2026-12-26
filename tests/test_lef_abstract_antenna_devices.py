"""`klt lef-abstract --antenna` (issue #11330): the cases where a naive net
trace credits a pin with area it does not have -- device terminals, fabrication
order, non-electrical layers, the pin's own metal and untraced ``PORT``s.

The net partition is cross-checked against ``klt extract`` on the same GDS.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

import test_extract_gf180mcu_sab_resistor as sab
import test_extract_gf180mcu_unsalicided_resistors as unsalicided
from helpers.lef_antenna_fixtures import (
    _MAP_WITH_MET2,
    _TECH_LEF_WITH_MET2,
    IN_GATE,
    IN_PIN,
    LI1,
    MET1,
    MET2,
    OUT_DIFF,
    OUT_PIN,
    VIA,
    _Block,
    _descriptor,
    _pin,
    _run,
    _two_pin_block,
)
from klayout_tools.extract import run_extract

_CUT_MAP = "mcon    VIA 67  44\nvia     VIA 68  44\n"

# --------------------------------------------------------------------------- #
# fabrication order: a higher-metal path is not there at the lower stages
# --------------------------------------------------------------------------- #


def _strapped_block() -> _Block:
    """``IN``'s pad and ``OUT``'s pad joined by a met2 strap: ``IN`` reaches
    ``OUT``'s diffusion only once met2 exists."""
    block = _two_pin_block()
    block.add(VIA, (0.1, 1.2, 0.27, 1.37))
    block.add(VIA, (4.6, 2.6, 4.77, 2.77))
    block.add(MET2, (0.0, 1.1, 4.9, 2.9))
    return block


def test_diode_reached_through_a_higher_metal_is_layer_qualified(tmp_path, monkeypatch):
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _strapped_block(),
        _descriptor(IN_PIN),
        tech_lef=_TECH_LEF_WITH_MET2 + "\nLAYER via\n  TYPE CUT ;\nEND via\n",
        map_text=_MAP_WITH_MET2 + _CUT_MAP,
    )
    antenna = _pin(report, "IN")["antenna"]
    by_layer = {e["layer"]: e["area_um2"] for e in antenna["diff_area_by_layer"]}
    # The `via` cut is made before met2: still no path there.
    assert by_layer == pytest.approx({"met1": 0.0, "via": 0.0, "met2": OUT_DIFF})
    assert antenna["diff_area_um2"] == pytest.approx(OUT_DIFF)
    assert antenna["gate_area_by_layer"] == []  # the gate is there from met1
    statements = antenna["lef_statements"]
    assert statements[:2] == [
        "ANTENNAGATEAREA 0.240000",
        "ANTENNADIFFAREA 0.400000 LAYER met2",
    ]
    assert "ANTENNADIFFAREA 0.400000 ;" not in lef
    assert report["self_check"]["status"] == "pass"


def test_metal_connected_only_from_above_is_not_partial_metal(tmp_path, monkeypatch):
    """A met1 island joined to the pad only by a met2 strap is not on the net
    when met1 is etched, so it is not met1 partial area."""
    block = _Block()
    block.add(MET1, (0.0, 0.5, 0.5, 1.5))  # the port
    block.add(MET1, (3.0, 0.5, 4.0, 1.5))  # 1.0 um^2, reached via met2
    block.add(VIA, (0.1, 0.9, 0.27, 1.07))
    block.add(VIA, (3.1, 0.9, 3.27, 1.07))
    block.add(MET2, (0.0, 0.9, 3.5, 1.1))
    report, _lef = _run(tmp_path, monkeypatch, block, _descriptor(IN_PIN))
    antenna = _pin(report, "IN")["antenna"]
    assert antenna["partial_metal_area_um2"] == [
        {"layer": "met2", "area_um2": pytest.approx(0.7)}
    ]


# --------------------------------------------------------------------------- #
# connectivity comes from the deck's electrical layers, not the LEF map
# --------------------------------------------------------------------------- #


def test_obstruction_datatype_does_not_short_two_pins(tmp_path, monkeypatch):
    block = _two_pin_block()
    block.add((68, 4), (0.4, 1.1, 4.6, 2.8))  # mapped LEFOBS, not metal
    report, _lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(IN_PIN, OUT_PIN),
        map_text=_MAP_WITH_MET2 + "met1    LEFOBS 68  4\n",
    )
    assert _pin(report, "IN")["antenna"]["diff_area_um2"] == 0.0
    assert _pin(report, "OUT")["antenna"]["gate_area_um2"] == 0.0


def test_metal_the_map_does_not_name_still_conducts(tmp_path, monkeypatch):
    without_li1 = "\n".join(
        line for line in _MAP_WITH_MET2.splitlines() if not line.startswith("li1")
    )
    report, _lef = _run(
        tmp_path,
        monkeypatch,
        _two_pin_block(),
        _descriptor(IN_PIN),
        map_text=without_li1 + "\n",
    )
    antenna = _pin(report, "IN")["antenna"]
    assert antenna["gate_area_um2"] == pytest.approx(IN_GATE)
    assert antenna["partial_metal_area_um2"] == []
    assert any(
        "ANTENNAPARTIALMETALAREA on GDS layer 67/20 is not reported" in w
        for w in report["warnings"]
    )


# --------------------------------------------------------------------------- #
# one untraced drawn PORT withholds the pin's totals
# --------------------------------------------------------------------------- #


def test_untraced_drawn_port_of_a_multi_port_pin_withholds_totals(
    tmp_path, monkeypatch
):
    """``IN`` drawn on met1 (traced) and on li1 pin purpose
    only (drawn, but no electrical shape under it)."""
    block = _two_pin_block()
    block.add((67, 16), (5.5, 4.0, 5.9, 4.4))
    on_pin_purpose = {"name": "IN", "layer": list(LI1), "x": 5.7, "y": 4.2}
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(IN_PIN, on_pin_purpose),
        map_text=_MAP_WITH_MET2 + "li1     LEFPIN 67  16\n",
    )
    assert [p["geometry_source"] for p in report["pins"]] == ["drawn", "drawn"]
    for entry in report["pins"]:
        assert entry["antenna"] == {"status": "not_computed", "reason": "no_net"}
    assert any("probed no net" in w for w in report["warnings"])
    assert "ANTENNA" not in lef


# --------------------------------------------------------------------------- #
# recognised devices keep their terminals apart, as in `klt extract`
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("gate_on_top", [False, True])
def test_mim_vias_connect_along_the_plate(tmp_path, monkeypatch, gate_on_top):
    """Two met4 pads share a capm plate across a dielectric from met3."""
    met3, via2, via3, met4, capm = (70, 20), (69, 44), (70, 44), (71, 20), (89, 44)
    block = _two_pin_block()
    for layer, rect in [
        (VIA, (0.1, 1.2, 0.3, 1.4)),
        (MET2, (0.0, 1.1, 0.5, 1.5)),
        (via2, (0.1, 1.2, 0.3, 1.4)),
        (met3, (1.0 if gate_on_top else 0.0, 1.1, 8.0, 5.0)),  # bottom plate
        (capm, (2.0, 2.0, 7.0, 4.5)),
        (via3, (3.0, 3.0, 3.2, 3.2)),  # lands on the top plate
        (via3, (5.5, 3.0, 5.7, 3.2)),  # a separate landing on the same plate
        (met4, (5.0, 2.5, 6.0, 4.0)),
    ]:
        block.add(layer, rect)
    if gate_on_top:
        # An ordinary via3 routes the gate up to the first met4 pad.
        block.add(met3, (0.0, 1.1, 0.5, 1.5))
        block.add(via3, (0.1, 1.2, 0.3, 1.4))
        block.add(met4, (0.0, 1.1, 4.0, 4.0))
    else:
        block.add(met4, (2.5, 2.5, 4.0, 4.0))
    block.top.shapes(block.layout.layer(71, 5)).insert(
        kdb.Text("TOP", kdb.Trans(5500, 3500))
    )
    block.top.shapes(block.layout.layer(70, 5)).insert(
        kdb.Text("BOT", kdb.Trans(6000, 4300))
    )
    top = {"name": "TOP", "layer": list(met4), "x": 5.5, "y": 3.5}
    bottom = {"name": "BOT", "layer": list(met3), "x": 6.0, "y": 4.3}
    tech = "".join(
        f"\nLAYER {name}\n  TYPE ROUTING ;\n  WIDTH 0.3 ;\nEND {name}\n"
        for name in ("met3", "met4")
    )
    report, _lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(bottom, top),
        tech_lef=_TECH_LEF_WITH_MET2 + tech,
        map_text=_MAP_WITH_MET2 + "met3    NET 70  20\nmet4    NET 71  20\n",
    )
    extracted = run_extract(str(tmp_path / "block.gds"), "sky130")
    (cap,) = (
        d["nets"]
        for d in extracted["devices"]
        if d["class"] == "sky130_fd_pr__model__cap_mim"
    )
    assert {cap["a"], cap["b"]} == {"TOP", "BOT"}
    gate_pin, other_pin = ("TOP", "BOT") if gate_on_top else ("BOT", "TOP")
    assert any(d["nets"].get("g") == gate_pin for d in extracted["devices"])
    assert _pin(report, gate_pin)["antenna"]["gate_area_um2"] == pytest.approx(IN_GATE)
    assert _pin(report, other_pin)["antenna"]["gate_area_um2"] == 0.0


def _gf180_resistor_report(tmp_path: Path, monkeypatch, layout) -> dict:
    """Both ends of a ``RA``/``RB`` resistor fixture as pins."""
    block = _Block()
    block.layout = layout
    tech = (
        "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n\n"
        "LAYER Metal1\n  TYPE ROUTING ;\n  WIDTH 0.23 ;\nEND Metal1\n"
    )
    pins = [
        {"name": name, "layer": [34, 0], "x": x, "y": 0.5}
        for name, x in (("RA", 0.2), ("RB", 11.8))
    ]
    report, _lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(*pins),
        variant="gf180mcuC",
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        tech_lef=tech,
        map_text="Metal1  NET,SPNET,VIA            34   0\n",
    )
    return report


@pytest.mark.parametrize("name", ["nplus_u", "pplus_u", "npolyf_u", "ppolyf_u"])
def test_gf180mcu_resistor_ends_stay_separate_nets(tmp_path, monkeypatch, name):
    """``klt extract`` separates ``RA`` and ``RB`` across these bodies, so
    neither pin may carry the other end's diffusion or metal."""
    if name == "ppolyf_u":
        layout = sab._make_sb10_compliant_layout(((31, 0), (49, 0)))
    else:
        layout = unsalicided._fixture_for(name).layout
    report = _gf180_resistor_report(tmp_path, monkeypatch, layout)
    (device,) = run_extract(str(tmp_path / "block.gds"), "gf180mcu")["devices"]
    assert device["class"] == name
    ra, rb = (_pin(report, pin)["antenna"] for pin in ("RA", "RB"))
    assert ra["status"] == rb["status"] == "computed"
    # The pads are the PORTs; anything more would be the far end's pad.
    assert ra["partial_metal_area_um2"] == rb["partial_metal_area_um2"] == []
    if name.startswith(("nplus", "pplus")):
        # Each pin sees its own unmarked head, never the whole 12 um^2 bar.
        assert 0 < ra["diff_area_um2"] < 4.0
        assert 0 < rb["diff_area_um2"] < 4.0
