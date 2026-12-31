"""The retained PEX mesh, from layout and card ownership to loaded SPICE nodes."""

import json

import pytest

from klayout_tools import (
    _time_budget,
    extract_mesh_network,
    extract_resistance_graph,
    extract_resistance_network,
)
from klayout_tools.extract_network_mapping import TerminalMapping
from klayout_tools.extract_resistance_graph import GraphEdge, GraphNode, ResistanceGraph
from test_extract_deck_net_names import _relabelled
from test_extract_pin_split import _label, _Run, _wire
from test_extract_pin_split_pads import _pad_and_wire
from test_extract_resistance_graph_admission import (
    _net,
    _shared_diffusion_fingers,
    _sky130_fingers,
    _wide_parallel_fingers,
)
from test_extract_resistance_graph_budget import clock as clock
from test_extract_resistance_network import _nodal_pair_resistances
from test_extract_resistance_network_fingers import _cards
from test_pex_resistance_graph import _cli_pex


def _mesh_flags(terminals):
    return [
        "--resistance-network",
        "--resistance-graph-max-terminals",
        str(terminals),
        "--resistance-graph-max-cells",
        "65536",
        "--resistance-graph-max-nodes",
        "65536",
        "--resistance-graph-max-edges",
        "262144",
        "--resistance-graph-max-net-seconds",
        "240",
    ]


def _large_run(directory, capsys, fingers):
    directory.mkdir()
    report = _cli_pex(
        capsys, directory, _wide_parallel_fingers(fingers), _mesh_flags(fingers + 1)
    )
    echo = report["extraction"]["resistance_graph"]
    cards = _cards(directory / "pex.spice")
    mos = [c for c in cards if c[0].startswith("M$")]
    assert len(mos) == fingers
    assert echo["graph_derived_nets"] == len(echo["nets"]) == 3
    assert echo["legacy_nets"] == 0
    resistors = 0
    for index, name in enumerate(("D", "G", "S"), start=1):
        net = _net(report, name)
        assert len(net["terminals"]) == fingers + 1
        assert net["pair_matrix_status"] == "omitted_for_mesh"
        assert all(
            net[key] == []
            for key in (
                "pair_resistance_ohm",
                "pair_sheet_resistance_ohm",
                "pair_cut_resistance_ohm",
            )
        )
        edges = [c for c in cards if c[0].startswith(f"R{name}_g")]
        assert net["network"] == {
            "written": "mesh",
            "resistor_count": len(edges),
            "fallback_reason": None,
        }
        legs = {card[index] for card in mos}
        assert len(legs) == fingers
        assert all(leg.startswith(f"{name}__t") for leg in legs)
        assert legs | {name} <= {node for c in edges for node in c[1:3]}
        resistors += len(edges)
    for net in report["extraction"]["parasitic_integrity"]["nets"]:
        assert net["rc_model"] == "mesh"
        assert net["integrity"]["open"]["status"] == "pass"
        assert net["integrity"]["capacitance"]["status"] == "pass"
    return resistors, len(json.dumps(report))


def test_sparse_rails_grow_with_the_mesh(tmp_path, capsys, monkeypatch):
    # Fail at the allocation boundary even if someone later discards the
    # matrix before reporting it. The deadline is finite but deterministic.
    matrix = extract_resistance_graph.terminal_resistance_matrix

    def small_matrices_only(graph, **options):
        assert len(graph.terminals) < 128
        return matrix(graph, **options)

    monkeypatch.setattr(
        extract_resistance_graph, "terminal_resistance_matrix", small_matrices_only
    )
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    small = _large_run(tmp_path / "300", capsys, 300)
    large = _large_run(tmp_path / "1000", capsys, 1000)
    for a, b in zip(small, large, strict=True):
        # 3.33x as many taps, vs 11x entries for a pair representation.
        assert a < b < 4 * a


@pytest.mark.parametrize("kind", ["existing", "split", "tied"])
def test_mesh_node_respects_case_of_existing_pin(tmp_path, capsys, kind):
    layout = _wide_parallel_fingers(127)
    flags = _mesh_flags(128)
    pins = {"d__M0"}
    if kind == "split":
        flags = _mesh_flags(130)
        for name, x in (("d__M0", 1000), ("d__M02", 4000)):
            _label(layout.top_cell(), name, x, -900, layer=(67, 5))
        pins.update(("S", "d__M02"))
    elif kind == "tied":
        _label(layout.top_cell(), "d__M0", 2000, -900, layer=(67, 5))
        flags.extend(("--pins", "D,G,S,d__M0", "--tie-declared-pins"))
        pins.add("S")
    else:
        _relabelled(layout, "S", "d__M0")
    report = _cli_pex(capsys, tmp_path, layout, flags)
    assert report["extraction"]["resistance_graph"]["graph_derived_nets"] == 3
    cards = _cards(tmp_path / "pex.spice")
    assert pins <= set(next(c[2:] for c in cards if c[0] == ".SUBCKT"))
    drain = {n.casefold() for c in cards if c[0].startswith("RD_g") for n in c[1:3]}
    assert "d" in drain and drain.isdisjoint(pin.casefold() for pin in pins)
    assert all(any(c[0].startswith("R") and p in c[1:3] for c in cards) for p in pins)


def _parallel_layers():
    """Two 0.1 µm wide SKY130 rails, with ideal full-width cuts at x=1,21,41.
    The first tap has the pin. The others contact distinct NMOS drains."""
    layout, rect = _sky130_fingers([(67, "RAIL", 1000, 700)])
    for x in (21000, 41000):
        left = x - 1350
        rect(65, 20, left, 0, left + 1600, 1000)
        rect(93, 44, left - 150, -150, left + 1750, 1150)
        rect(66, 20, left + 700, -300, left + 900, 1300)
        rect(66, 44, x - 85, 615, x + 85, 785)  # drain to li1
        rect(66, 44, left + 165, 165, left + 335, 335)
        rect(67, 20, left + 125, 125, left + 375, 375)  # isolated source strap
    for layer in (67, 68):
        rect(layer, 20, 900, 650, 41100, 750)
    for x in (1000, 21000, 41000):
        rect(67, 44, x - 85, 615, x + 85, 785)  # li1 to met1
    return layout


def _load_response(cards, prefix):
    """Pin-to-drain self and transfer impedances from the resistor cards."""
    resistors = [c for c in cards if c[0].startswith(prefix)]
    mos = sorted(c for c in cards if c[0].startswith("M$"))
    assert [c[0] for c in mos] == ["M$1", "M$2"]  # near drain then far drain
    pin = "RAIL"
    assert pin in next(c[2:] for c in cards if c[0] == ".SUBCKT")
    nodes = [pin, mos[0][1], mos[1][1]]
    assert len(set(nodes)) == 3
    nodes.extend(sorted({n for c in resistors for n in c[1:3]} - set(nodes)))
    pairs = _nodal_pair_resistances(
        [(nodes.index(a), nodes.index(b), 1 / float(r)) for _, a, b, r in resistors],
        len(nodes),
    )
    near, far = pairs[0][1:3]
    mutual = (near + far - pairs[1][2]) / 2
    return near, mutual, far


def test_loaded_spice_matches_parallel_sheet_rails(tmp_path, capsys, monkeypatch):
    # Use the production path on a rail small enough for a dense independent
    # DC oracle. The large CLI test above uses the actual crossover.
    monkeypatch.setattr(extract_mesh_network, "MESH_MIN_TERMINALS", 3)
    layout = _parallel_layers()
    report = _cli_pex(capsys, tmp_path, layout, ["--resistance-network"])
    net = _net(report, "RAIL")
    cards = _cards(tmp_path / "pex.spice")
    assert net["terminals"] == [
        "pin:RAIL@1.0000,0.7000",
        "via@21.0000,0.7000",
        "via@41.0000,0.7000",
    ]
    assert net["network"]["written"] == "mesh"
    assert net["network"]["resistor_count"] == sum(
        c[0].startswith("RRAIL_g") for c in cards
    )
    near, mutual, far = _load_response(cards, "RRAIL_g")
    # Each 20 µm interval has 200 squares of 12.8 Ω/sq li1 in parallel
    # with 200 squares of 0.125 Ω/sq met1. Allow for finite tap footprints.
    section = 200 / (1 / 12.8 + 1 / 0.125)
    for i, j in ((0.003, 0), (0, 0.002), (0.003, 0.002)):
        v1, v2 = near * i + mutual * j, mutual * i + far * j
        assert (v1, v2, v2 - v1) == pytest.approx(
            (section * (i + j), section * (i + 2 * j), section * j),
            rel=2e-4,
            abs=1e-10,
        )
    plain = _cli_pex(capsys, tmp_path, layout, [])
    assert "network" not in _net(plain, "RAIL")
    # The two independent star legs have no common-path voltage drop.
    _, star_mutual, _ = _load_response(_cards(tmp_path / "pex.spice"), "RRAIL_t")
    assert star_mutual == pytest.approx(0, abs=1e-10)
    assert mutual == pytest.approx(section, rel=2e-4)


def test_budget_expiring_in_mesh_plan_keeps_other_networks(
    tmp_path, capsys, monkeypatch, clock
):
    monkeypatch.setattr(extract_mesh_network, "MESH_MIN_TERMINALS", 3)
    plan = extract_resistance_network.mesh_network

    def expire_drain(graph, *args):
        if any(name.startswith("pin:D@") for name, _ in graph.terminals):
            clock.now += 11
        return plan(graph, *args)

    monkeypatch.setattr(extract_resistance_network, "mesh_network", expire_drain)
    report = _cli_pex(
        capsys,
        tmp_path,
        _wide_parallel_fingers(3),
        [
            "--resistance-network",
            "--resistance-graph-max-net-seconds",
            "10",
        ],
    )
    drain = _net(report, "D")
    assert drain["network"]["fallback_reason"] == "graph_time_budget_exceeded"
    assert drain["network"]["written"] == "legacy"
    assert _net(report, "S")["network"]["written"] == "mesh"
    cards = _cards(tmp_path / "pex.spice")
    assert any(c[0].startswith("RD_t") for c in cards)
    assert any(c[0].startswith("RS_g") for c in cards)


def _mesh(terminals, edges, mapping):
    nodes = sorted({n for edge in edges for n in edge[:2]} | {n for _, n in terminals})
    graph = ResistanceGraph(
        "ok",
        tuple(GraphNode(n, "port", None) for n in nodes),
        tuple(GraphEdge(a, b, r, "in_plane") for a, b, r in edges),
        tuple(terminals),
        (),
    )
    report = {"diagnostics": [], "terminals": [name for name, _ in terminals]}
    network, mapping, reason = extract_resistance_network.mapped_network(
        report, graph, mapping
    )
    return network, mapping, reason, report["diagnostics"]


def test_mesh_omits_open_faces_and_merges_only_ideal_connections():
    terminals = [(f"device@{i},0", str(i)) for i in range(5)]
    edges = [("0", "1", 1.0), ("1", "2", 0.0), ("2", "3", 2.0), ("5", "6", 1.0)]
    network, mapping, reason, notes = _mesh(
        terminals, edges, TerminalMapping(((4, 0, 1), (2,), (3,)), None)
    )
    assert reason is None and mapping.graph_indices == (0, 2, 3)
    assert notes[0]["detail"]["graph_ports"] == ["device@4,0"]
    assert network.coincident == ((0, 2),)
    assert network.internal_node_count == 0
    (resistor,) = network.resistors
    assert (resistor.terminal_a, resistor.terminal_b, resistor.resistance_ohm) == (
        0,
        3,
        2.0,
    )


def test_mesh_refuses_disconnected_ports_and_shorted_pin_labels():
    pins = [("pin:A@0,0", "a"), ("pin:B@1,0", "b")]
    mapping = TerminalMapping((), 0, (1,))
    for edges, expected in (
        ([], "pair_resistance_unavailable"),
        ([("a", "b", 0.0)], "coincident_labels"),
    ):
        network, _, reason, notes = _mesh(pins, edges, mapping)
        assert network is None and reason == expected
        assert notes[0]["detail"]["graph_ports"] == [p for p, _ in pins]


def test_mesh_refuses_a_branch_below_the_writers_floor():
    terminals = [("pin:N@0,0", "p"), ("via@1,0", "v")]
    network, _, reason, notes = _mesh(
        terminals,
        [("p", "v", 0.0005)],
        TerminalMapping(((1,),), 0),
    )
    assert network is None and reason == "singular_system"
    assert notes[0]["detail"] == {
        "stage": "mesh_emission",
        "check": "writable_resistance",
        "graph_nodes": ["p", "v"],
        "resistance_ohm": 0.0005,
        "minimum_ohm": 0.001,
    }


def test_mesh_peels_an_unloaded_chain_after_shorts_and_keeps_parallel_paths():
    network, _, reason, _ = _mesh(
        [("pin:A@0,0", "a"), ("pin:B@1,0", "b")],
        [
            ("a", "x", 1.0),
            ("a", "x", 2.0),
            ("x", "b", 3.0),
            ("x", "stub", 0.0005),
            ("stub", "via", 0.0),
            ("via", "end", 4.0),
        ],
        TerminalMapping((), 0, (1,)),
    )
    assert reason is None and network.internal_node_count == 1
    assert [
        (r.terminal_a, r.terminal_b, r.resistance_ohm) for r in network.resistors
    ] == [(0, 2, 1.0), (0, 2, 2.0), (2, 1, 3.0)]


def test_mesh_omits_unloaded_loops_but_keeps_cross_links():
    network, _, reason, _ = _mesh(
        [("pin:A@0,0", "a"), ("pin:B@1,0", "b")],
        [
            ("a", "x", 1.0),
            ("x", "b", 2.0),
            ("a", "y", 3.0),
            ("y", "b", 4.0),
            ("x", "y", 5.0),
            # Loops with one attachment, at a pin and at an internal node.
            ("b", "p", 1.0),
            ("p", "q", 0.0005),
            ("q", "b", 1.0),
            ("x", "s", 1.0),
            ("s", "t", 0.0005),
            ("t", "x", 1.0),
        ],
        TerminalMapping((), 0, (1,)),
    )
    assert reason is None and network.internal_node_count == 2
    assert sorted(r.resistance_ohm for r in network.resistors) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("start", [2500, 1902], ids=["interior", "subfloor_stub"])
def test_many_pin_labels_write_distinct_mesh_nodes(tmp_path, clock, start):
    labels = [(f"P{i:03}", start + 150 * i, 500) for i in range(128)]
    run = _Run(
        tmp_path,
        _wire(*labels),
        resistance_graph_caps={"max_terminals": 128, "max_net_seconds": 240},
    )
    assert set(run.ports) >= {name for name, _, _ in labels}
    (net,) = [
        n
        for n in run.extraction["resistance_graph"]["nets"]
        if n["network"]["written"] == "mesh"
    ]
    assert net["network"]["pin_labels"]["separate_pins"]
    resistors = [c for c in run.cards if c[0].startswith("RP000")]
    assert len(resistors) == net["network"]["resistor_count"]
    assert set(run.ports) - {"VSS", "vsubs"} <= {n for c in resistors for n in c[1:3]}


def test_refused_pin_mesh_keeps_its_numerical_diagnostic(tmp_path):
    labels = [(f"P{i:03}", 2500 + 15 * i, 500) for i in range(128)]
    run = _Run(tmp_path, _wire(*labels), resistance_graph_caps={"max_terminals": 128})
    joined = "|".join(name for name, _, _ in labels)
    assert joined in run.ports
    net = run.net(joined)
    assert net["network"]["fallback_reason"] == "graph_status_skipped"
    assert any(note["code"] == "too_few_terminals" for note in net["diagnostics"])
    split = net["network"]["pin_labels"]
    assert split["reason"] == "singular_system"
    note = next(n for n in split["diagnostics"] if n["code"] == "singular_system")
    detail = note["detail"]
    assert (
        detail["stage"] == "mesh_emission" and detail["check"] == "writable_resistance"
    )
    assert len(set(detail["graph_nodes"])) == 2
    assert detail["resistance_ohm"] == pytest.approx(0.000675)
    assert detail["minimum_ohm"] == 0.001


def test_contested_diffusion_reports_the_failed_attachment(tmp_path, capsys):
    report = _cli_pex(
        capsys, tmp_path, _shared_diffusion_fingers(), ["--resistance-network"]
    )
    drain = _net(report, "D")
    assert drain["network"]["written"] == "legacy"
    assert drain["network"]["fallback_reason"] == "terminal_mismatch"
    note = next(d for d in drain["diagnostics"] if d["code"] == "terminal_mismatch")
    assert note["detail"]["stage"] == "terminal_mapping"
    assert note["detail"]["check"] == "exclusive_ownership"
    assert note["detail"]["graph_port"] in drain["terminals"]
    assert len(set(note["detail"]["card_indices"])) == 2


def test_dense_refusal_names_the_written_pair_and_its_error():
    report = {
        "terminals": ["via@0,0", "via@1,0", "via@2,0"],
        "pair_resistance_ohm": [[0, 0.0005, 1.0005], [0.0005, 0, 1], [1.0005, 1, 0]],
    }
    network, _, reason = extract_resistance_network.mapped_network(
        report,
        None,
        TerminalMapping(((0,), (1,), (2,)), None),
    )
    assert network is None and reason == "singular_system"
    (note,) = report["diagnostics"]
    detail = note["detail"]
    assert (
        detail["stage"] == "terminal_reduction"
        and detail["check"] == "dc_pair_resistance"
    )
    assert set(detail["graph_port_indices"]) == {0, 1}
    assert detail["expected_ohm"] == pytest.approx(0.0005)
    assert detail["written_ohm"] == pytest.approx(0.001)


def test_graph_only_keeps_the_full_measurements(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(extract_mesh_network, "MESH_MIN_TERMINALS", 3)
    drain = _net(_cli_pex(capsys, tmp_path, _wide_parallel_fingers(3), []), "D")
    assert "pair_matrix_status" not in drain and "network" not in drain
    n = len(drain["terminals"])
    assert n > 3
    for key in (
        "pair_resistance_ohm",
        "pair_sheet_resistance_ohm",
        "pair_cut_resistance_ohm",
    ):
        assert len(drain[key]) == n and all(len(row) == n for row in drain[key])


def test_point_probe_split_still_verifies_pairs_above_the_crossover(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(extract_mesh_network, "MESH_MIN_TERMINALS", 3)
    run = _Run(
        tmp_path,
        _pad_and_wire(60000, ("TAP", 100000, 3000)),
        resistance_graph_caps={
            "max_cells": 65536,
            "max_nodes": 65536,
            "max_edges": 262144,
        },
    )
    net = run.net("AIN|PAD|TAP")
    assert net["network"]["pin_labels"]["separate_pins"]
    assert (
        net["network"]["written"] == "reduced" and len(net["pair_resistance_ohm"]) == 3
    )
