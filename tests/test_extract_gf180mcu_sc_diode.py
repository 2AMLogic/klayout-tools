"""GF180D Schottky extraction from native PCells (open_pdks f6eeac7).

The two OASIS fixtures are the unmodified output of draw_sc_diode(layout,
20, 0.62, m, False). Regenerate with layout.dbu = 0.001 and cell.write(...)
using libs.tech/klayout/tech/pymacros/klayout_api_cells/draw_diode.py.
Only the Metal1 labels and the explicit fault injections are added on replay.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.extract_klayout_oracle import run_extract_klayout_engine
from klayout_tools import pdk
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.pex_asap7 import ngspice_diode_cards

_FIXTURES = Path(__file__).parent / "fixtures" / "gf180mcu_sc_diode"


def _stream(path, fingers, *, labels=("A", "K"), open_bus=None, remove_layer=None):
    layout = kdb.Layout()
    layout.read(str(_FIXTURES / f"m{fingers}.oas"))
    cell = layout.top_cell()
    cell.name = "BIAS"
    metal = kdb.Region(cell.begin_shapes_rec(layout.layer(34, 0))).merged()
    # The cathode bus is below the COMP fingers. The anode is above them
    # (or the single finger's own Metal1 when m=1).
    cathode, anode = sorted(metal.each(), key=lambda p: p.bbox().bottom)
    for pin, bus, y in (
        (labels[0], anode, anode.bbox().top - 60),
        (labels[1], cathode, cathode.bbox().bottom + 60),
    ):
        point = kdb.Point(bus.bbox().center().x, y)
        assert bus.inside(point)
        cell.shapes(layout.layer(34, 10)).insert(kdb.Text(pin, kdb.Trans(point)))
        if pin == open_bus:
            contacts = cell.shapes(layout.layer(33, 0))
            kept = kdb.Region(contacts) - kdb.Region(bus)
            contacts.clear()
            contacts.insert(kept)
    if remove_layer is not None:
        cell.shapes(layout.layer(*remove_layer)).clear()
    cell.write(str(path))
    return str(path)


@pytest.mark.parametrize(
    ("fingers", "area", "perimeter"), [(1, 12.4, 41.24), (4, 49.6, 164.96)]
)
def test_extracts_model_geometry_and_polarity(tmp_path, fingers, area, perimeter):
    gds = _stream(tmp_path / "layout.gds", fingers, labels=("PLUS", "MINUS"))
    spice = tmp_path / "out.spice"
    report = run_extract(gds, "gf180mcu", output=str(spice))
    assert report["device_counts"] == {"sc_diode": fingers}
    assert report["pin_count"] == 2
    devices = report["devices"]
    assert all(d["nets"] == {"a": "PLUS", "c": "MINUS"} for d in devices)
    assert sum(d["params"]["area_um2"] for d in devices) == pytest.approx(area)
    assert sum(d["params"]["perimeter_um"] for d in devices) == pytest.approx(perimeter)
    text = spice.read_text()
    cards = [line.split()[1:] for line in text.splitlines() if line.startswith("D")]
    assert cards == [["PLUS", "MINUS", "sc_diode", "A=12.4P", "P=41.24U"]] * fingers
    sim = ngspice_diode_cards(text)
    assert sim.count("PLUS MINUS sc_diode area=12.4p pj=41.24u") == fingers


@pytest.mark.parametrize(
    ("fingers", "reverse", "open_bus"),
    [
        (1, False, None),
        (4, False, None),
        (4, True, None),
        (4, False, "A"),
        (4, False, "K"),
    ],
)
def test_lvs_anchored_buses(tmp_path, fingers, reverse, open_bus):
    gds = _stream(tmp_path / "layout.gds", fingers, open_bus=open_bus)
    if open_bus:
        extracted = run_extract(gds, "gf180mcu", output=str(tmp_path / "open.spice"))
        assert extracted["device_counts"] == {"sc_diode": fingers}
        assert extracted["pin_count"] == 2
        for device in extracted["devices"]:
            assert (device["nets"]["a"] == "A") == (open_bus != "A")
            assert (device["nets"]["c"] == "K") == (open_bus != "K")
    nodes = "K A" if reverse else "A K"
    reference = tmp_path / "reference.spice"
    reference.write_text(
        f".subckt BIAS A K\nD1 {nodes} sc_diode A=12.4P P=41.24U m={fingers}\n.ends\n"
    )
    report = run_lvs(
        json.dumps(
            {
                "layout": {"file": gds, "deck": "gf180mcu"},
                "reference": {"netlist": str(reference), "top": "BIAS"},
                "options": {
                    "anchor_top_level_pins": True,
                    "combine_devices": True,
                    "compare_parameters": {"sc_diode": ["A", "P"]},
                },
            }
        )
    )
    # The report is printed as JSON: pytest's repr of a dict this size is
    # elided, which hid the mismatches behind an intermittent failure (#9451).
    expected = "mismatch" if open_bus or reverse else "match"
    assert report["status"] == expected, json.dumps(report, indent=2)


@pytest.mark.parametrize(
    "layer", [(241, 0), (12, 0), (32, 0)], ids=["marker", "dnwell", "nplus"]
)
def test_missing_device_geometry_suppresses_recognition(tmp_path, layer):
    gds = _stream(tmp_path / "layout.gds", 4, remove_layer=layer)
    report = run_extract(gds, "gf180mcu", output=str(tmp_path / "out.spice"))
    assert report["device_count"] == 0
    assert report["pin_count"] == 2


def test_native_deck_measures_cathode_fingers_on_same_stream(tmp_path):
    if shutil.which("klayout") is None:
        pytest.skip("requires the KLayout executable")
    try:
        deck = pdk.lvs_deck_file(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        deck = None
    if deck is None:
        pytest.skip("requires the GF180D foundry LVS deck")
    gds = _stream(tmp_path / "four.gds", 4)
    compiled = run_extract(gds, "gf180mcu", output=str(tmp_path / "model.spice"))
    native = run_extract_klayout_engine(
        gds, deck, extra_rd={"run_mode": "flat"}, bare_length_area_units=False
    )
    assert compiled["device_counts"] == {"sc_diode": 4}
    assert native["device_counts"] == {"SC_DIODE": 5}
    for device in native["devices"]:
        assert device["params"] == pytest.approx({"A": 7.2, "P": 40.72})
        assert device["nets"]["C"] == "K"
        # f6eeac7 produces an internal anode; 2fdf40d resolves A (#8920).
        anode = device["nets"]["A"]
        assert anode == "A" or anode.startswith("$")
