"""Gate-to-gate resistance through a GF180 Metal1 bus (#8909)."""

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract


def _gate_bus(gate_offsets=(0, 4000), bus_width=420):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("GATE_BUS")

    def rect(layer, x1, y1, x2, y2):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(x1, y1, x2, y2))

    for x in gate_offsets:
        rect(22, x, 0, x + 1400, 1000)  # active
        rect(32, x - 200, -200, x + 1600, 1200)  # N+ implant
        rect(30, x + 560, -300, x + 840, 1700)  # Poly2 gate
        rect(30, x + 400, 1350, x + 1000, 1950)  # gate contact pad
        for dx, y in ((240, 500), (1160, 500), (700, 1650)):
            cx = x + dx
            rect(33, cx - 110, y - 110, cx + 110, y + 110)
            rect(34, cx - 210, y - 210, cx + 210, y + 210)
    rect(34, 490, 1650 - bus_width // 2, gate_offsets[-1] + 910, 1650 + bus_width // 2)
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("G", 700, 1650))
    return layout


def _extract(tmp_path, layout, r_cut):
    path = tmp_path / "gate-bus.gds"
    layout.write(str(path))
    report = run_extract(
        str(path),
        "gf180mcu",
        output=str(tmp_path / "gate-bus.spice"),
        parasitics=True,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=r_cut,
    )
    return next(
        n["resistance_graph"] for n in report["parasitics"]["nets"] if n["net"] == "G"
    )


def test_two_gate_terminals_connect_through_both_contacts_and_metal_bus(tmp_path):
    layout = _gate_bus()
    graph = _extract(tmp_path, layout, 5.9)
    assert graph["terminals"] == ["device@0.7000,0.0000", "device@4.7000,0.0000"]
    assert graph["status"] == "ok"
    assert graph["diagnostics"] == []
    assert graph["resistance_source"] == "graph"
    assert graph["resistance_source_reason"] == "two_terminal_graph"
    resistance = graph["selected_resistance_ohm"]
    assert resistance == graph["pair_resistance_ohm"][0][1]
    assert resistance == pytest.approx(43.3223, abs=0.0001)

    higher_cut = _extract(tmp_path, layout, 8.0)
    assert higher_cut["selected_resistance_ohm"] - resistance == pytest.approx(
        2 * (8.0 - 5.9)
    )
    narrow_bus = _extract(tmp_path, _gate_bus(bus_width=210), 5.9)
    assert narrow_bus["resistance_source"] == "graph"
    assert narrow_bus["selected_resistance_ohm"] > resistance


def test_poly_strap_on_opposite_faces_provides_a_parallel_path(tmp_path):
    layout = _gate_bus()
    metal_only = _extract(tmp_path, layout, 5.9)
    layout.top_cell().shapes(layout.layer(30, 0)).insert(kdb.Box(560, -300, 4840, -160))
    strapped = _extract(tmp_path, layout, 5.9)
    assert strapped["terminals"] == metal_only["terminals"]
    assert strapped["resistance_source"] == "graph"
    assert (
        0 < strapped["selected_resistance_ohm"] < metal_only["selected_resistance_ohm"]
    )


def test_single_gate_keeps_its_device_face_terminals(tmp_path):
    graph = _extract(tmp_path, _gate_bus(gate_offsets=(0,)), 5.9)
    assert graph["terminals"] == ["device@0.7000,0.0000", "device@0.7000,1.0000"]
