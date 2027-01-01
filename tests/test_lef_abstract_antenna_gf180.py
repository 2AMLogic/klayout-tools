"""Antenna tracing on the GF180 device layers and shorter LEF stacks."""

import klayout.db as kdb
import pytest

from helpers.lef_antenna_fixtures import _Block, _descriptor, _pin, _run
from klayout_tools.extract import run_extract
from test_extract_gf180mcu_mim_pcell_geometry import _pcell_option_a_layout

METALS = [(34, 0), (36, 0), (42, 0), (46, 0), (81, 0)]
VIAS = [(35, 0), (38, 0), (40, 0), (41, 0)]
CONTACT, POLY, COMP, NWELL, NPLUS, PPLUS = (
    (33, 0),
    (30, 0),
    (22, 0),
    (21, 0),
    (32, 0),
    (31, 0),
)


def _gf180_install(variant, *, wrong_cut_type=False, rules=None):
    levels = {"A": 3, "B": 4, "D": 5}[variant[-1]]
    tech_lef = "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n"
    map_text = ""
    for prefix, pairs, purpose, layer_type, count in (
        ("Metal", METALS, "NET", "ROUTING", levels),
        ("Via", VIAS, "VIA", "CUT", levels - 1),
    ):
        for index, (gds, dt) in enumerate(pairs, 1):
            name = f"{prefix}{index}"
            # The family map can also name layers from taller stacks.
            map_text += f"{name} {purpose} {gds} {dt}\n"
            if index <= count:
                declared_type = (
                    "MASTERSLICE" if wrong_cut_type and name == "Via2" else layer_type
                )
                tech_lef += (
                    f"LAYER {name}\n  TYPE {declared_type} ;\n"
                    f"  WIDTH 0.23 ;\n{(rules or {}).get(name, '')}\nEND {name}\n"
                )
    return {
        "variant": variant,
        "cell_library": "gf180mcu_fd_sc_mcu9t5v0",
        "tech_lef": tech_lef,
        "map_text": map_text,
    }


def _entry(name, x, y, layer=METALS[0]):
    return {"name": name, "layer": list(layer), "x": x, "y": y}


def _metal_pad(tmp_path, monkeypatch, metal1_rules):
    block = _Block()
    block.add(METALS[2], (0, 1, 1, 2))  # P's entire PORT
    block.add(VIAS[1], (0.25, 1.25, 0.5, 1.5))
    block.add(METALS[1], (0, 0, 1, 2))
    block.add(VIAS[0], (0.25, 0.25, 0.5, 0.5))
    block.add(METALS[0], (0, 0, 2, 1))
    block.add(METALS[0], (1, 0, 3, 1))  # overlaps into a 3 x 1 rectangle
    block.add(METALS[0], (4, 0, 5, 1))  # disconnected
    rules = {
        "Metal1": metal1_rules,
        "Metal2": "THICKNESS 0.54 ; ANTENNADIFFSIDEAREARATIO 400 ;",
        "Metal3": "ANTENNADIFFSIDEAREARATIO 400 ;",  # no internal metal to measure
        "Via1": "ANTENNAAREARATIO 20 ;",
        "Via2": "ANTENNAAREARATIO 20 ;",
    }
    return _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("P", 0.5, 1.5, METALS[2])),
        **_gf180_install("gf180mcuD", rules=rules),
    )


@pytest.mark.parametrize("thickness,side", [(0.54, 4.32), (1.19, 9.52)])
def test_side_area_uses_merged_perimeter_and_layer_thickness(
    tmp_path, monkeypatch, thickness, side
):
    report, lef = _metal_pad(
        tmp_path, monkeypatch, f"THICKNESS {thickness} ; ANTENNASIDEAREARATIO 400 ;"
    )
    antenna = _pin(report, "P")["antenna"]
    # Metal1 has 8 um of perimeter and Metal2 has 6 um.
    assert antenna["partial_metal_side_area_um2"] == [
        {"layer": "Metal1", "area_um2": side},
        {"layer": "Metal2", "area_um2": 3.24},
    ]
    expected = [
        "ANTENNAPARTIALMETALAREA 3.000000 LAYER Metal1",
        "ANTENNAPARTIALMETALAREA 2.000000 LAYER Metal2",
        f"ANTENNAPARTIALMETALSIDEAREA {side:.6f} LAYER Metal1",
        "ANTENNAPARTIALMETALSIDEAREA 3.240000 LAYER Metal2",
    ]
    assert antenna["lef_statements"] == expected
    assert [line.strip() for line in lef.splitlines() if "ANTENNA" in line] == [
        f"{statement} ;" for statement in expected
    ]
    assert report["self_check"]["status"] == "pass"
    assert not any("ANTENNA" in w for w in report["warnings"])
    read = kdb.Layout()
    read.read(report["output"])
    assert read.top_cell().name == "analog_block"


def test_planar_limit_alone_does_not_request_side_area(tmp_path, monkeypatch):
    report, _ = _metal_pad(
        tmp_path,
        monkeypatch,
        "THICKNESS 0.54 ; ANTENNAAREARATIO 400 ; # ANTENNASIDEAREARATIO 300 ;",
    )
    antenna = _pin(report, "P")["antenna"]
    assert antenna["partial_metal_side_area_um2"] == [
        {"layer": "Metal2", "area_um2": 3.24}
    ]
    assert "ANTENNAPARTIALMETALAREA 3.000000 LAYER Metal1" in antenna["lef_statements"]
    assert not any("ANTENNA" in w for w in report["warnings"])


@pytest.mark.parametrize(
    "thickness,reason",
    [("", "missing_thickness"), ("THICKNESS 0 ;", "invalid_thickness")],
)
def test_unavailable_side_area_only_omits_that_measurement(
    tmp_path, monkeypatch, thickness, reason
):
    report, lef = _metal_pad(
        tmp_path, monkeypatch, f"ANTENNASIDEAREARATIO 400 ; {thickness}"
    )
    antenna = _pin(report, "P")["antenna"]
    assert antenna["status"] == "computed"
    assert antenna["partial_metal_side_area_um2"] == [
        {"layer": "Metal1", "area_um2": None, "reason": reason},
        {"layer": "Metal2", "area_um2": 3.24},
    ]
    assert antenna["lef_statements"] == [
        "ANTENNAPARTIALMETALAREA 3.000000 LAYER Metal1",
        "ANTENNAPARTIALMETALAREA 2.000000 LAYER Metal2",
        "ANTENNAPARTIALMETALSIDEAREA 3.240000 LAYER Metal2",
    ]
    assert lef.count("ANTENNAPARTIALMETALSIDEAREA") == 1
    (warning,) = [w for w in report["warnings"] if "ANTENNA" in w]
    assert "pin 'P'" in warning and "Metal1" in warning and "THICKNESS" in warning
    assert report["self_check"]["status"] == "pass"


def test_side_area_excludes_the_port_and_its_join_with_a_wire(tmp_path, monkeypatch):
    block = _Block()
    block.add(METALS[0], (0, 0, 1, 1))
    block.add(METALS[0], (1, 0, 3, 1))
    rules = {"Metal1": "THICKNESS 0.54 ; ANTENNASIDEAREARATIO 400 ;"}
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("P", 0.5, 0.5)),
        **_gf180_install("gf180mcuD", rules=rules),
    )
    # The wire exposes two 2 um sides and its 1 um far end. No sidewall at x=1.
    assert _pin(report, "P")["antenna"]["lef_statements"] == [
        "ANTENNAPARTIALMETALAREA 2.000000 LAYER Metal1",
        "ANTENNAPARTIALMETALSIDEAREA 2.700000 LAYER Metal1",
    ]


@pytest.mark.parametrize("variant,level", [("gf180mcuA", 2), ("gf180mcuB", 3)])
def test_mim_variant_keeps_metal_areas_on_their_own_plate(
    tmp_path, monkeypatch, variant, level
):
    layout = _pcell_option_a_layout()
    if level == 3:
        # Same PCell geometry with option B's top pair on a four-metal stack.
        layout.move_layer(layout.find_layer(*METALS[2]), layout.layer(*METALS[3]))
        layout.move_layer(layout.find_layer(*METALS[1]), layout.layer(*METALS[2]))
        layout.move_layer(layout.find_layer(*VIAS[1]), layout.layer(*VIAS[2]))
    block = _Block()
    block.layout = layout
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(
            _entry("VTOP", 5.0, 5.0, METALS[level]),
            _entry("VBOT", 5.0, -0.3, METALS[level - 1]),
        ),
        **_gf180_install(variant),
    )
    if level == 2:
        (device,) = run_extract(
            str(tmp_path / "block.gds"), "gf180mcu", deck_options={"mim_option": "A"}
        )["devices"]
        assert set(device["nets"].values()) == {"VBOT", "VTOP"}
    for entry in report["pins"]:
        assert entry["antenna"]["status"] == "computed"
        assert entry["antenna"]["partial_metal_area_um2"] == []
    assert "ANTENNAPARTIALMETALAREA" not in lef


def _gate_block():
    block = _Block()
    block.add(METALS[0], (0.0, 0.0, 1.0, 1.0))
    block.add(CONTACT, (0.2, 0.2, 0.4, 0.4))
    block.add(POLY, (0.2, 0.0, 0.7, 3.0))
    block.add(COMP, (0.0, 1.3, 1.6, 2.6))  # gate: 0.5 * 1.3 = 0.65 um^2
    block.add(NPLUS, (0.0, 1.3, 1.6, 2.6))
    return block


@pytest.mark.parametrize(
    "wells,implant,gate",
    [("common", NPLUS, 0.65), ("isolated", NPLUS, 0.0), ("common", PPLUS, 0.0)],
)
def test_gate_crosses_only_a_common_well_between_nplus_pickups(
    tmp_path, monkeypatch, wells, implant, gate
):
    block = _gate_block()
    block.add(METALS[0], (0.5, 0.0, 3.0, 1.0))
    for x, doping in ((2.0, NPLUS), (4.0, implant)):
        block.add(COMP, (x, 0.0, x + 1.0, 1.0))
        block.add(doping, (x, 0.0, x + 1.0, 1.0))
        block.add(CONTACT, (x + 0.2, 0.2, x + 0.4, 0.4))
    block.add(METALS[0], (4.0, 0.0, 5.0, 1.0))
    block.add(NWELL, (1.8, -0.2, 5.2 if wells == "common" else 3.2, 1.2))
    if wells == "isolated":
        block.add(NWELL, (3.8, -0.2, 5.2, 1.2))
    block.top.shapes(block.layout.layer(34, 10)).insert(
        kdb.Text("WELL", kdb.Trans(4500, 500))
    )
    report, _ = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("IN", 0.5, 0.5), _entry("WELL", 4.5, 0.5)),
        **_gf180_install("gf180mcuA"),
    )
    if implant == NPLUS:
        extracted = run_extract(str(tmp_path / "block.gds"), "gf180mcu")
        assert any(d["nets"].get("g") == "WELL" for d in extracted["devices"]) == bool(
            gate
        )
    assert _pin(report, "IN")["antenna"]["gate_area_um2"] == pytest.approx(0.65)
    assert _pin(report, "WELL")["antenna"]["gate_area_um2"] == pytest.approx(gate)


@pytest.mark.parametrize(
    "variant,wrong_cut_type",
    [("gf180mcuA", False), ("gf180mcuB", False), ("gf180mcuA", True)],
)
def test_gate_and_diffusion_qualifiers_use_declared_cut_layers(
    tmp_path, monkeypatch, variant, wrong_cut_type
):
    block = _gate_block()
    block.add(METALS[0], (2.0, 0.0, 3.0, 1.0))  # pin with no devices at Metal1
    block.add(METALS[0], (4.0, 0.0, 5.0, 1.0))
    block.add(CONTACT, (4.2, 0.2, 4.4, 0.4))
    block.add(COMP, (4.0, 0.0, 5.0, 1.0))  # 1.0 um^2 of diffusion
    for x in (0.2, 2.2, 4.2):
        block.add(VIAS[0], (x, 0.2, x + 0.2, 0.4))
    block.add(METALS[1], (0.0, 0.0, 5.0, 1.0))
    report, lef = _run(
        tmp_path,
        monkeypatch,
        block,
        _descriptor(_entry("BRIDGE", 2.5, 0.5)),
        **_gf180_install(variant, wrong_cut_type=wrong_cut_type),
    )
    antenna = _pin(report, "BRIDGE")["antenna"]
    levels = ["Metal2", "Metal3"]
    if not wrong_cut_type:
        levels.insert(1, "Via2")
    if variant == "gf180mcuB":
        levels.extend(["Via3", "Metal4"])
    for field, keyword, value in (
        ("gate_area_by_layer", "ANTENNAGATEAREA", 0.65),
        ("diff_area_by_layer", "ANTENNADIFFAREA", 1.0),
    ):
        assert {e["layer"]: e["area_um2"] for e in antenna[field]} == pytest.approx(
            {"Metal1": 0.0, "Via1": 0.0, **dict.fromkeys(levels, value)}
        )
        assert [s for s in antenna["lef_statements"] if s.startswith(keyword)] == [
            f"{keyword} {value:.6f} LAYER {layer}" for layer in levels
        ]
    assert report["self_check"]["status"] == "pass"


def test_same_named_unroutable_entry_has_no_port_metal(tmp_path, monkeypatch):
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _gate_block(),
        _descriptor(_entry("IN", 0.5, 0.5), _entry("IN", 4.9, 2.5, (99, 99))),
        **_gf180_install("gf180mcuA"),
    )
    assert report["unroutable_pins"] == [{"name": "IN", "layer": [99, 99]}]
    assert [e["antenna"]["gate_area_um2"] for e in report["pins"]] == pytest.approx(
        [0.65, 0.65]
    )
    assert lef.count("    PORT") == 1
    assert report["self_check"]["status"] == "pass"


def test_unsupported_gf180_variant_reports_reason(tmp_path, monkeypatch):
    install = _gf180_install("gf180mcuA") | {"variant": "gf180mcuF"}
    report, lef = _run(
        tmp_path,
        monkeypatch,
        _gate_block(),
        _descriptor(_entry("IN", 0.5, 0.5)),
        **install,
    )
    assert _pin(report, "IN")["antenna"] == {
        "status": "not_computed",
        "reason": "unsupported_pdk",
    }
    assert any(
        "gf180mcuF" in w and "no supported device deck" in w for w in report["warnings"]
    )
    assert "ANTENNA" not in lef
