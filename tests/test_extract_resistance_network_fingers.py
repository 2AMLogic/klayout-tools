"""Written SKY130 parallel MOS fingers versus the grounded, tied geometry graph."""

import json

import klayout.db as kdb
import pytest

from klayout_tools import extract_resistance_graph
from klayout_tools.extract_resistance_graph import terminal_resistance_matrix
from klayout_tools.lvs import run_lvs
from test_extract_resistance_network import _nodal_pair_resistances, _run_pex_trunk


def _parallel_fingers(*, split_gates=False, gate_landing=True):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def rect(layer, datatype, *bounds):
        top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(*bounds))

    for x in (0, 4000):
        rect(65, 20, x, 0, x + 1600, 1000)  # active
        rect(93, 44, x - 150, -150, x + 1750, 1150)  # N+ implant
        rect(66, 20, x + 700, -300, x + 900, 1700)  # one gate finger
        for dx in (250, 1350):
            for y in (250, 750):
                rect(66, 44, x + dx - 85, y - 85, x + dx + 85, y + 85)
        rect(67, 20, x + 100, -1050, x + 400, 930)
        rect(67, 20, x + 1200, 80, x + 1500, 2800)
    if split_gates:
        # Take both faces of the first gate around the active on poly.
        rect(66, 20, -500, 1500, 900, 1700)
        rect(66, 20, -500, -300, 900, -100)
        rect(66, 20, -500, -300, -300, 1700)
        if gate_landing:
            rect(66, 44, -485, 415, -315, 585)  # one-sided landing
    else:
        rect(66, 20, 700, 1500, 4900, 1700)  # common gate
    rect(67, 20, 100, -1050, 4400, -750)  # source bus
    rect(67, 20, 1200, 2500, 5500, 2800)  # drain bus
    rect(67, 44, 3450, 2540, 3620, 2710)  # one-sided mcon, no device here
    for layer, name, x, y in [
        (67, "S", 2000, -900),
        (67, "D", 3000, 2650),
        (66, "G", 800, 1550),
    ]:
        top.shapes(layout.layer(layer, 5)).insert(kdb.Text(name, x, y))
    return layout


def _cards(path):
    return [line.split() for line in path.read_text().splitlines() if line.strip()]


@pytest.fixture
def built_graphs(monkeypatch):
    graphs = []
    build = extract_resistance_graph.build_resistance_graph

    def capture(*args, **kwargs):
        graph = build(*args, **kwargs)
        graphs.append(graph)
        return graph

    monkeypatch.setattr(extract_resistance_graph, "build_resistance_graph", capture)
    return graphs


def test_parallel_fingers_match_tied_graph_at_spice_cards_and_pin(
    tmp_path, built_graphs
):
    layout = _parallel_fingers()
    _, plain_path = _run_pex_trunk(tmp_path, "plain", layout)
    report, path = _run_pex_trunk(
        tmp_path, "network", layout, resistance_graph=True, resistance_network=True
    )
    cards, plain = _cards(path), _cards(plain_path)
    mos = [c for c in cards if c[0].startswith("M$")]
    plain_mos = [c for c in plain if c[0].startswith("M$")]
    # SKY130 extracts the parallel device as two equal per-finger cards.
    assert len(mos) == len(plain_mos) == 2
    assert [c[4:] for c in mos] == [c[4:] for c in plain_mos]
    ref = tmp_path / "parallel.spice"
    ref.write_text(
        ".subckt TOP D G S vsubs\n"
        "XM1 D G S vsubs sky130_fd_pr__nfet_01v8 L=0.2u W=1u m=2\n"
        ".ends TOP\n"
    )
    lvs = run_lvs(
        json.dumps(
            {
                "layout": {
                    "file": str(tmp_path / "network.gds"),
                    "top": "TOP",
                    "deck": "sky130",
                },
                "reference": {"netlist": str(ref), "top": "TOP", "form": "subckt-call"},
                "options": {"combine_devices": True},
            }
        )
    )
    assert lvs["status"] == "match"
    echo = {n["net"]: n for n in report["extraction"]["resistance_graph"]["nets"]}
    for name, column, xs in [("D", 1, (1.35, 5.35)), ("S", 3, (0.25, 4.25))]:
        result = echo[name]
        assert result["network"]["written"] == "reduced", result["network"]
        nodes = [card[column] for card in mos] + [name]
        assert len(set(nodes)) == 3
        ports = result["terminals"]
        (pin,) = [p for p in ports if p.startswith(f"pin:{name}@")]
        groups = [[f"via@{x:.4f},{y:.4f}" for y in (0.25, 0.75)] for x in xs]
        if name == "D":
            assert "via@3.5350,2.6250" in ports
        graph = next(g for g in built_graphs if set(dict(g.terminals)) == set(ports))
        reference = terminal_resistance_matrix(graph, ties=[(a, b) for a, b in groups])
        indices = [
            reference.terminals.index(p) for p in [groups[0][0], groups[1][0], pin]
        ]
        resistors = [c for c in cards if c[0].startswith(f"R{name}_g")]
        assert len(resistors) == result["network"]["resistor_count"]
        dc = _nodal_pair_resistances(
            [
                (nodes.index(a), nodes.index(b), 1 / float(r))
                for _, a, b, r in resistors
            ],
            3,
        )
        for i in range(3):
            for j in range(i):
                assert dc[i][j] == pytest.approx(
                    reference.pair_resistance_ohm[indices[i]][indices[j]], rel=1e-6
                )
        caps = [c for c in cards if c[0].startswith(f"C{name}_n")]
        assert {c[1] for c in caps} == set(nodes)
        (legacy_cap,) = [float(c[3]) for c in plain if c[0] == f"C{name}"]
        assert sum(float(c[3]) for c in caps) == pytest.approx(
            legacy_cap, rel=1e-6, abs=0
        )


@pytest.mark.parametrize("gate_landing", [True, False], ids=["landing", "no_landing"])
def test_gate_faces_share_one_card_terminal_with_independent_pin(
    tmp_path, built_graphs, gate_landing
):
    report, path = _run_pex_trunk(
        tmp_path,
        "gate_faces",
        _parallel_fingers(split_gates=True, gate_landing=gate_landing),
        resistance_graph=True,
        resistance_network=True,
    )
    result = next(
        n for n in report["extraction"]["resistance_graph"]["nets"] if n["net"] == "G"
    )
    assert result["network"] == {
        "written": "reduced",
        "resistor_count": 1,
        "fallback_reason": None,
    }
    pin = "pin:G@0.8000,1.5500"
    a, b = "device@0.8000,0.0000", "device@0.8000,1.0000"
    expected_ports = {a, b, pin}
    if gate_landing:
        expected_ports.add("via@-0.4000,0.5000")
    assert set(result["terminals"]) == expected_ports
    graph = next(g for g in built_graphs if pin in dict(g.terminals))
    reference = terminal_resistance_matrix(graph, ties=[(a, b)])
    i, j = (reference.terminals.index(n) for n in (a, pin))
    cards = _cards(path)
    gate = next(c[2] for c in cards if c[0] == "M$1")
    (resistor,) = [c for c in cards if c[0].startswith("RG_g")]
    assert gate != "G" and set(resistor[1:3]) == {gate, "G"}
    assert float(resistor[3]) == pytest.approx(
        reference.pair_resistance_ohm[i][j], rel=1e-6
    )


@pytest.mark.parametrize("cap", [64, 1])
def test_two_owned_gate_faces_with_ambiguous_pin_keep_legacy_star(tmp_path, cap):
    layout = _parallel_fingers(split_gates=True, gate_landing=False)
    layout.top_cell().shapes(layout.layer(66, 5)).insert(kdb.Text("G", -400, 500))
    report, path = _run_pex_trunk(
        tmp_path,
        "ambiguous_gate",
        layout,
        resistance_graph_caps={"max_terminals": cap},
        resistance_graph=True,
        resistance_network=True,
    )
    result = next(
        n for n in report["extraction"]["resistance_graph"]["nets"] if n["net"] == "G"
    )
    assert result["resistance_source"] == "legacy"
    assert result["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
    (resistor,) = [c for c in _cards(path) if c[0].startswith("RG_t")]
    assert float(resistor[3]) == pytest.approx(
        result["legacy_resistance_ohm"], rel=1e-6
    )


def test_two_owned_source_contacts_keep_independent_pin(tmp_path):
    layout = _parallel_fingers()
    top = layout.top_cell()
    source_bus = kdb.Box(100, -1050, 4400, -750)
    next(
        s for s in top.shapes(layout.layer(67, 20)).each() if s.box == source_bus
    ).delete()
    labels = top.shapes(layout.layer(67, 5))
    next(s for s in labels.each() if s.text.string == "S").delete()
    labels.insert(kdb.Text("S", 250, -900))
    report, path = _run_pex_trunk(
        tmp_path,
        "source_contacts",
        layout,
        resistance_graph=True,
        resistance_network=True,
    )
    result = next(
        n for n in report["extraction"]["resistance_graph"]["nets"] if n["net"] == "S"
    )
    assert set(result["terminals"]) == {
        "via@0.2500,0.2500",
        "via@0.2500,0.7500",
        "pin:S@0.2500,-0.9000",
    }
    assert result["network"]["written"] == "reduced"
    cards = _cards(path)
    source = next(c[3] for c in cards if c[0] == "M$1")
    (resistor,) = [c for c in cards if c[0].startswith("RS_g")]
    assert source != "S" and set(resistor[1:3]) == {source, "S"}


@pytest.mark.parametrize("cap", [64, 3])
def test_grouped_net_with_ambiguous_pin_keeps_star(tmp_path, cap):
    layout = _parallel_fingers()
    layout.top_cell().shapes(layout.layer(67, 5)).insert(kdb.Text("S", 3000, -900))
    report, path = _run_pex_trunk(
        tmp_path,
        "ambiguous",
        layout,
        resistance_graph=True,
        resistance_network=True,
        resistance_graph_caps={"max_terminals": cap},
    )
    result = next(
        n for n in report["extraction"]["resistance_graph"]["nets"] if n["net"] == "S"
    )
    assert result["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
    legs = [float(c[3]) for c in _cards(path) if c[0].startswith("RS_t")]
    assert legs == pytest.approx([result["legacy_resistance_ohm"] / 2] * 2, rel=1e-6)


def test_grouped_graph_cap_and_scalar_override_coverage(tmp_path):
    # Four card, pin and landing terminals keep D over a cap of three; the
    # three-terminal S groups under it (#10135).
    report, _ = _run_pex_trunk(
        tmp_path,
        "override",
        _parallel_fingers(),
        resistance_graph=True,
        resistance_network=True,
        resistance_graph_caps={"max_terminals": 3},
        mom_rlc_net="G",
        mom_rlc_resistance_ohm=250.0,
    )
    echo = report["extraction"]["resistance_graph"]
    nets = {n["net"]: n for n in echo["nets"]}
    assert nets["D"]["network"]["fallback_reason"] == "graph_too_large"
    assert nets["G"]["resistance_source"] == "graph"
    assert nets["G"]["network"]["fallback_reason"] == "mom_rlc_override"
    assert nets["G"]["network"]["written"] == "legacy"
    assert nets["S"]["network"]["written"] == "reduced"
    gate = nets["G"]
    assert gate["legacy_star_comparison"] == {
        "terminal_pair": gate["terminals"],
        "max_pair_resistance_ohm": gate["pair_resistance_ohm"][0][1],
        "legacy_resistance_ohm": gate["legacy_resistance_ohm"],
    }
    assert nets["S"]["legacy_star_comparison"] is None
    assert nets["D"]["legacy_star_comparison"] is None
    assert (echo["graph_derived_nets"], echo["legacy_nets"]) == (1, 2)
