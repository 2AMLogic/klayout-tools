"""Gate-to-gate resistance through a GF180 Metal1 bus (#8909)."""

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.pex import run_pex
from test_extract_resistance_network import _nodal_pair_resistances


def _gate_bus(gate_offsets=(0, 4000), bus_width=420, *, tie_drain=False):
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
    if tie_drain:
        rect(34, 950, 500, 1370, 1650)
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
    assert resistance == pytest.approx(43.3210, abs=0.0001)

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


def test_single_gate_keeps_both_faces_and_its_promoted_pin(tmp_path):
    graph = _extract(tmp_path, _gate_bus(gate_offsets=(0,)), 5.9)
    assert graph["terminals"] == [
        "device@0.7000,0.0000",
        "device@0.7000,1.0000",
        "pin:G@0.7000,1.6500",
    ]
    assert graph["resistance_source_reason"] == "terminal_count_not_two"


def _pex_gate_bus(tmp_path, tie_drain=False):
    gds = tmp_path / "gate-bus.gds"
    spice = tmp_path / "gate-bus.spice"
    _gate_bus((0, 4000, 8000), tie_drain=tie_drain).write(str(gds))
    report = run_pex(
        str(gds),
        [],
        "gf180mcu",
        output=str(spice),
        artifacts_dir=str(tmp_path / "pex"),
        extract_only=True,
        resistance_graph=True,
        resistance_network=True,
    )
    graph = next(
        n for n in report["extraction"]["resistance_graph"]["nets"] if n["net"] == "G"
    )
    return graph, spice


@pytest.mark.parametrize("tie_drain", [False, True], ids=["gates", "tied"])
def test_reduced_gate_bus_matches_emitted_mos_pins(tmp_path, tie_drain):
    graph, spice = _pex_gate_bus(tmp_path, tie_drain)
    assert graph["network"]["written"] == "reduced", graph["network"]
    cards = [line.split() for line in spice.read_text().splitlines() if line.strip()]
    mos = {card[0]: card for card in cards if card[0].startswith("M$")}
    # Column 1 is D and column 2 is G on a SPICE MOS card.
    leg_at_port = {
        "device@0.7000,0.0000": mos["M$1"][2],
        "device@4.7000,0.0000": mos["M$2"][2],
        "device@8.7000,0.0000": mos["M$3"][2],
    }
    if tie_drain:
        leg_at_port["device@0.8400,0.5000"] = mos["M$1"][1]
    assert set(graph["terminals"]) == leg_at_port.keys()
    legs = [leg_at_port[name] for name in graph["terminals"]]
    assert len(set(legs)) == len(legs)
    resistors = [card for card in cards if card[0].startswith("RG_g")]
    assert len(resistors) == graph["network"]["resistor_count"]
    if not tie_drain:
        assert len(resistors) == 3
    conductances = [
        (legs.index(a), legs.index(b), 1.0 / float(value))
        for _, a, b, value in resistors
    ]
    solved = _nodal_pair_resistances(conductances, len(legs))
    for i, row in enumerate(solved):
        for j in range(i):
            assert row[j] == pytest.approx(graph["pair_resistance_ohm"][i][j], rel=1e-6)


def test_gate_bus_refuses_overlapping_gate_ownership(tmp_path, monkeypatch):
    from klayout_tools import extract_graph_ports

    shared_gates = extract_graph_ports.shared_net_gates

    def overlapping_gates(l2n, net):
        gates = shared_gates(l2n, net)
        if gates:
            # Keep each gate's own faces, but give the second gate a claim
            # on the first gate's faces too. All three ports still solve.
            ref, shape = gates[1]
            gates[1] = (ref, shape + gates[0][1])
        return gates

    monkeypatch.setattr(extract_graph_ports, "shared_net_gates", overlapping_gates)
    graph, _ = _pex_gate_bus(tmp_path)
    assert len(graph["terminals"]) == 3
    assert all(
        value is not None for row in graph["pair_resistance_ohm"] for value in row
    )
    assert graph["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
