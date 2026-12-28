"""MiM capacitor plate attachments in the GF180 reduced networks (#10577),
including a plate level with no sheet resistance (#11236)."""

from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools import extract, extract_resistance_graph
from klayout_tools.extract_resistance_graph import terminal_resistance_matrix
from klayout_tools.pex import run_pex
from test_extract_resistance_graph_gate_terminals import _gate_bus
from test_extract_resistance_network import _nodal_pair_resistances
from test_extract_resistance_network_fingers import _cards
from test_pex import _write_gds

GATE_FACES = ["device@0.7000,0.0000", "device@4.7000,0.0000", "device@8.7000,0.0000"]
PLATE_MARKS = ((75, 0), (117, 5), (117, 10))  # FuseTop, CAP_MK, MIM_L_MK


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


def _rect(layout, layer, x1, y1, x2, y2, datatype=0):
    layout.top_cell().shapes(layout.layer(layer, datatype)).insert(
        kdb.Box(x1, y1, x2, y2)
    )


def _plate(layout, bounds):
    for layer, datatype in PLATE_MARKS:
        _rect(layout, layer, *bounds, datatype=datatype)


def _bottom_plate_bus(*, open_landing=False):
    """Three gates on a Metal1 bus that a via stack carries up to a MiM
    bottom plate. The gate net holds the capacitor's ``A`` terminal."""
    layout = _gate_bus((0, 4000, 8000))
    _rect(layout, 34, 8700, 1440, 10000, 1860)
    for layer in (35, 36, 38, 42, 40):  # Via1, Metal2, Via2, Metal3, Via3
        _rect(layout, layer, 9500, 1500, 10000, 1800)
    _rect(layout, 46, 9300, 1300, 14300, 6300)
    _plate(layout, (9500, 1500, 14100, 6100))
    if open_landing:
        _rect(layout, 33, 1890, 1540, 2110, 1760)  # a contact on the bus alone
    return layout


def _top_plate_bus(*, split_bottom=False):
    """The gate bus carried up to Metal5, which lands on a MiM top plate
    through one Via4. The isolated Metal4 bottom plate is its own net."""
    layout = _gate_bus((0, 4000, 8000))
    _rect(layout, 34, 8700, 1440, 10000, 1860)
    for layer in (35, 36, 38, 42, 40, 46, 41):  # Via1 up to Via4
        _rect(layout, layer, 9500, 1500, 10000, 1800)
    _rect(layout, 81, 9500, 1500, 10000, 5000)
    _rect(layout, 81, 10000, 4500, 14500, 5000)
    if split_bottom:
        for x1, x2 in ((12300, 15700), (16300, 19700)):
            _rect(layout, 46, x1, 1300, x2, 8700)
    else:
        _rect(layout, 46, 12300, 1300, 19700, 8700)
    _plate(layout, (12500, 1500, 19500, 8500))
    _rect(layout, 41, 14000, 4500, 14500, 5000)
    return layout


def _source_plate():
    """One contacted NMOS source on a Metal1 bus to a MiM bottom plate."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("SOURCE_PLATE")
    _rect(layout, 22, 0, 0, 1400, 1000)  # Comp
    _rect(layout, 32, -200, -200, 1600, 1200)  # Nplus
    _rect(layout, 30, 560, -300, 840, 1700)  # Poly2 gate
    _rect(layout, 33, 130, 390, 350, 610)  # CON on the source
    _rect(layout, 34, 30, -1100, 350, 710)
    _rect(layout, 34, 30, -1100, 10000, -700)
    for layer in (35, 36, 38, 42, 40):
        _rect(layout, layer, 9500, -1050, 10000, -750)
    _rect(layout, 46, 9300, -1300, 14300, 3700)
    _plate(layout, (9500, -1100, 14100, 3500))
    return layout


def _run_pex(tmp_path, name, layout):
    out = tmp_path / f"{name}.spice"
    report = run_pex(
        _write_gds(layout, tmp_path / f"{name}.gds"),
        [],
        "gf180mcu",
        output=str(out),
        artifacts_dir=str(tmp_path / f"art_{name}"),
        extract_only=True,
        resistance_graph=True,
        resistance_network=True,
    )
    return report["extraction"]["resistance_graph"]["nets"], out


def _placements(path):
    """``{placement: card}`` from the netlist's own ``device instance`` lines."""
    found = {}
    position = None
    for card in _cards(path):
        if card[:2] == ["*", "device"] and "r0" in card:
            x, y = card[card.index("*1") + 1].split(",")
            position = (float(x), float(y))
        elif position is not None and card[0].startswith(("C$", "M$")):
            found[position] = card
            position = None
    return found


def _node_of(path, terminal, plate):
    """The written node of each gate face, of the plate and of the pin."""
    cards = _cards(path)
    gates = [card[2] for card in cards if card[0].startswith("M$")]
    (cap,) = [card for card in cards if card[0].startswith("C$")]
    return {
        **dict(zip(GATE_FACES, gates, strict=True)),
        plate: cap[1 if terminal == "A" else 2],
        "pin:G@0.7000,1.6500": "G",
    }


def _assert_written_network(graph, built, path, node_of, prefix="RG_g"):
    """The written resistors solve, by grounded DC solve, to the graph's
    pairs at each terminal's node. An open landing is no node."""
    kept = [t for t in graph["terminals"] if not t.startswith("via@")]
    nodes = [node_of[t] for t in kept]
    resistors = [c for c in _cards(path) if c[0].startswith(prefix)]
    assert len(resistors) == graph["network"]["resistor_count"] > 0
    assert {node for card in resistors for node in card[1:3]} == set(nodes)
    solved = _nodal_pair_resistances(
        [(nodes.index(a), nodes.index(b), 1 / float(r)) for _, a, b, r in resistors],
        len(nodes),
    )
    reference = terminal_resistance_matrix(
        next(g for g in built if set(dict(g.terminals)) == set(graph["terminals"]))
    )
    assert list(reference.terminals) == list(graph["terminals"])
    keep = [reference.terminals.index(t) for t in kept]
    for i, a in enumerate(keep):
        for j, b in enumerate(keep[:i]):
            assert solved[i][j] == pytest.approx(
                reference.pair_resistance_ohm[a][b], rel=1e-6
            )


def _gate_net(nets):
    return next(n for n in nets if n["net"] == "G")


def test_bottom_plate_attaches_over_its_overlap_on_the_metal4_conductor(
    tmp_path, built_graphs
):
    nets, path = _run_pex(tmp_path, "bottom", _bottom_plate_bus())
    gate = _gate_net(nets)
    assert gate["network"] == {
        "written": "reduced",
        "resistor_count": 6,
        "fallback_reason": None,
    }
    assert list(gate["terminals"]) == [*GATE_FACES, "plate@11.8000,3.8000"]
    node_of = _node_of(path, "A", "plate@11.8000,3.8000")
    plate = node_of["plate@11.8000,3.8000"]
    gates = [node_of[face] for face in GATE_FACES]
    assert plate.startswith("G") and plate not in gates and len(set(gates)) == 3
    _assert_written_network(gate, built_graphs, path, node_of)


def test_open_landing_beside_the_plate_is_not_its_node(tmp_path, built_graphs):
    nets, path = _run_pex(tmp_path, "landing", _bottom_plate_bus(open_landing=True))
    gate = _gate_net(nets)
    assert gate["network"]["written"] == "reduced"
    assert list(gate["terminals"]) == [
        *GATE_FACES,
        "pin:G@0.7000,1.6500",
        "plate@11.8000,3.8000",
        "via@2.0000,1.6500",
    ]
    # The plate's pairs are the graph's at its own attachment, and the open
    # landing is a terminal the written network leaves without a node.
    _assert_written_network(
        gate, built_graphs, path, _node_of(path, "A", "plate@11.8000,3.8000")
    )


def test_top_plate_attaches_where_its_via_lands_on_metal5(tmp_path, built_graphs):
    nets, path = _run_pex(tmp_path, "top", _top_plate_bus())
    gate = _gate_net(nets)
    assert gate["network"] == {
        "written": "reduced",
        "resistor_count": 6,
        "fallback_reason": None,
    }
    assert list(gate["terminals"]) == [*GATE_FACES, "plate@14.2500,4.7500"]
    _assert_written_network(
        gate, built_graphs, path, _node_of(path, "B", "plate@14.2500,4.7500")
    )


def test_one_top_plate_shared_by_two_cards_keeps_the_star(tmp_path):
    nets, path = _run_pex(tmp_path, "shared", _top_plate_bus(split_bottom=True))
    gate = _gate_net(nets)
    assert gate["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
    assert len([c for c in _cards(path) if c[0].startswith("C$")]) == 2
    assert any(card[0].startswith("RG_t") for card in _cards(path))


def test_plate_without_a_rectangle_decomposition_keeps_the_star(tmp_path):
    layout = _bottom_plate_bus()
    top = layout.top_cell()
    triangle = kdb.Polygon(
        [kdb.Point(9500, 1500), kdb.Point(14100, 1500), kdb.Point(9500, 6100)]
    )
    for layer, datatype in PLATE_MARKS:
        top.shapes(layout.layer(layer, datatype)).clear()
        top.shapes(layout.layer(layer, datatype)).insert(triangle)
    nets, path = _run_pex(tmp_path, "diagonal", layout)
    gate = _gate_net(nets)
    assert list(gate["terminals"]) == GATE_FACES
    assert gate["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
    # Three gate legs and the capacitor's own leg: the legacy star.
    assert len([c for c in _cards(path) if c[0].startswith("RG_t")]) == 4


def _source_plate_islands():
    """Two MiM bottom plates under one top plate, each on the source net."""
    layout = _source_plate()
    top = layout.top_cell()
    top.shapes(layout.layer(46, 0)).clear()
    for x1, x2 in ((9300, 11300), (12300, 14300)):
        _rect(layout, 46, x1, -1300, x2, 3700)
    _rect(layout, 42, 9500, -1050, 13000, -750)  # Metal3 on to the second plate
    _rect(layout, 40, 12500, -1050, 13000, -750)  # its Via3
    return layout


def _source_net(nets):
    return next(n for n in nets if "device@0.5600,0.5000" in n["terminals"])


def test_two_plates_on_one_net_each_attach_on_their_own_overlap(tmp_path, built_graphs):
    nets, path = _run_pex(tmp_path, "islands", _source_plate_islands())
    net = _source_net(nets)
    assert list(net["terminals"]) == [
        "device@0.5600,0.5000",
        "plate@10.4000,1.2000",
        "plate@13.2000,1.2000",
    ]
    assert net["network"] == {
        "written": "reduced",
        "resistor_count": 3,
        "fallback_reason": None,
    }
    # Each capacitor's own placement, read from the netlist, names the
    # plate its ``A`` node attaches.
    (source,) = [c for c in _cards(path) if c[0].startswith("M$")]
    node_of = {"device@0.5600,0.5000": source[3]}
    for position, card in _placements(path).items():
        if card[0].startswith("C$"):
            node_of[f"plate@{position[0]:.4f},{position[1]:.4f}"] = card[1]
    assert set(node_of) == set(net["terminals"]) and len(set(node_of.values())) == 3
    _assert_written_network(
        net, built_graphs, path, node_of, prefix=f"R_{net['net_id']}_g"
    )


def test_two_terminal_plate_net_takes_the_solved_pair(tmp_path):
    nets, path = _run_pex(tmp_path, "source", _source_plate())
    net = _source_net(nets)
    assert net["resistance_source"] == "graph"
    assert "plate@11.8000,1.2000" in net["terminals"]
    assert net["network"] == {
        "written": "scalar",
        "resistor_count": None,
        "fallback_reason": None,
    }
    legs = [
        float(card[3])
        for card in _cards(path)
        if "_t" in card[0] and card[2] == net["net"]
    ]
    assert len(legs) == 2
    assert sum(legs) == pytest.approx(net["selected_resistance_ohm"])


@pytest.mark.parametrize(
    "plate_in_stack", [False, True], ids=["outside-stack", "unknown-sheet"]
)
def test_plate_without_a_modelled_conductor_is_never_matched_to_a_landing(
    tmp_path, monkeypatch, plate_in_stack
):
    modelled = extract.get_parasitics_deck("gf180mcu")
    metals = modelled.metals[:3] + ((None,) if plate_in_stack else ())
    deck = replace(modelled, metals=metals)
    monkeypatch.setattr(extract, "get_parasitics_deck", lambda name: deck)
    nets, path = _run_pex(tmp_path, "unmodelled", _source_plate())
    if plate_in_stack:
        # A ``None`` level is a conductor with unknown sheet resistance, so
        # the graph is unsupported and, like any unsupported graph, names no
        # terminals (#11236).
        (net,) = [
            n
            for n in nets
            if any(d["detail"].get("role") == "metal3" for d in n["diagnostics"])
        ]
        assert net["terminals"] == []
        reason = "sheet_resistance_unknown"
    else:
        # A level past the end of the table is no graph conductor, so the
        # Via3 cut is an open landing and nothing identifies the plate.
        net = _source_net(nets)
        assert set(net["terminals"]) == {
            "device@0.5600,0.5000",
            "via@9.7500,-0.9000",
        }
        reason = "terminal_mismatch"
    assert net["resistance_source"] == "legacy"
    assert net["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": reason,
    }
    # Either way the star's legs end on the two device cards of the net.
    cards = _cards(path)
    legs = [card for card in cards if "_t" in card[0] and card[2] == net["net"]]
    device_nodes = {n for c in cards if c[0].startswith(("M$", "C$")) for n in c[1:5]}
    assert len(legs) == 2 and {card[1] for card in legs} <= device_nodes
    assert sum(float(card[3]) for card in legs) == pytest.approx(
        net["legacy_resistance_ohm"]
    )


@pytest.mark.parametrize(
    "plate_in_stack", [False, True], ids=["outside-stack", "unknown-sheet"]
)
def test_unmodelled_plate_level_keeps_every_device_leg(
    tmp_path, monkeypatch, plate_in_stack
):
    """The report's device legs do not depend on how the level is left out,
    and only a ``None`` level lists and prices the Via3 into it (#11236)."""
    modelled = extract.get_parasitics_deck("gf180mcu")
    metals = modelled.metals[:3] + ((None,) if plate_in_stack else ())
    deck = replace(modelled, metals=metals)
    monkeypatch.setattr(extract, "get_parasitics_deck", lambda name: deck)
    report = extract.run_extract(
        str(_write_gds(_source_plate(), tmp_path / "legs.gds")),
        "gf180mcu",
        output=str(tmp_path / "legs.spice"),
        parasitics=True,
    )
    (net,) = [
        n
        for n in report["parasitics"]["nets"]
        if sorted(t["terminal"] for t in n["terminals"]) == ["A", "S"]
    ]
    landed = {(c["lower_role"], c["upper_role"]) for c in net["cut_landings"]}
    assert (("metal2", "metal3") in landed) is plate_in_stack
    assert net["unlisted_cut_count"] == (0 if plate_in_stack else 1)
