"""Physical via connections, capacitor plates and open landings on
ownership-grouped SKY130 nets."""

import math
from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools import extract
from klayout_tools import extract_resistance_graph as erg
from klayout_tools.extract_graph_mesh import PieceIndex
from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
    terminal_resistance_matrix,
)
from test_extract_resistance_graph_admission import (
    _isolated_source_islands,
    _net,
    _net_resistors,
    _network_run,
    _wide_parallel_fingers,
)
from test_extract_resistance_network import _nodal_pair_resistances
from test_extract_resistance_network_fingers import _cards, _parallel_fingers
from test_extract_resistance_network_fingers import (
    built_graphs as built_graphs,
)

LANDING = "via@0.2500,-0.3000"
PLATE = "plate@0.6000,0.2000"


def _source_with_mim_bottom_plate(fingers):
    layout = _wide_parallel_fingers(fingers)
    top = layout.top_cell()
    top.shapes(layout.layer(67, 5)).clear()
    # The via stack connects the source bus to a MiM bottom plate. The open
    # MCON is on the same bus, away from the plate's actual connection.
    for layer in (67, 68, 69):
        top.shapes(layout.layer(layer, 44)).insert(kdb.Box(165, -985, 335, -815))
    for layer in (68, 69):
        top.shapes(layout.layer(layer, 20)).insert(kdb.Box(100, -1050, 400, -750))
    top.shapes(layout.layer(70, 20)).insert(kdb.Box(-100, -1100, 1500, 1100))
    top.shapes(layout.layer(89, 44)).insert(kdb.Box(100, -300, 1100, 700))
    top.shapes(layout.layer(67, 44)).insert(kdb.Box(165, -385, 335, -215))
    return layout


def _source_with_landing(report):
    (net,) = [
        n
        for n in report["extraction"]["resistance_graph"]["nets"]
        if LANDING in n["terminals"]
    ]
    return net


def _source_star_legs(cards, net_id):
    """The legacy star's legs on one net: one per card terminal."""
    return [c for c in cards if c[0].startswith(f"R_{net_id}_t")]


@pytest.mark.parametrize("fingers", [1, 2], ids=["scalar", "multi_terminal"])
@pytest.mark.parametrize("grouped", [False, True], ids=["raw", "grouped"])
def test_capacitor_plate_attaches_at_its_overlap_not_at_the_open_landing(
    tmp_path, fingers, grouped, built_graphs
):
    cap = fingers + 2 if grouped else 64
    report, path = _network_run(
        tmp_path,
        f"mim_{cap}",
        _source_with_mim_bottom_plate(fingers),
        {"max_terminals": cap},
    )
    net = _source_with_landing(report)
    assert PLATE in net["terminals"]
    assert net["network"] == {
        "written": "reduced",
        "resistor_count": fingers * (fingers + 1) // 2,
        "fallback_reason": None,
    }
    if grouped:
        assert len(net["terminals"]) == cap
    cards = _cards(path)
    (bottom_plate,) = [c[1] for c in cards if c[0].startswith("C$")]
    sources = [c[3] for c in cards if c[0].startswith("M$")]
    resistors = [c for c in cards if c[0].startswith(f"R_{net['net_id']}_g")]
    nodes = [*sources, bottom_plate]
    assert {node for c in resistors for node in c[1:3]} == set(nodes)
    solved = _nodal_pair_resistances(
        [(nodes.index(a), nodes.index(b), 1 / float(r)) for _, a, b, r in resistors],
        len(nodes),
    )
    graph = next(
        g for g in built_graphs if set(dict(g.terminals)) == set(net["terminals"])
    )
    xs = (0.25, 2.25)[:fingers]
    if grouped:
        groups = [[f"device@{x:.4f},0.2000"] for x in xs]
    else:
        groups = [[f"via@{x:.4f},{y:.4f}" for y in (0.2, 0.4, 0.6, 0.8)] for x in xs]
    reference = terminal_resistance_matrix(
        graph, ties=[(g[0], b) for g in groups for b in g[1:]]
    )
    names = list(reference.terminals)
    indices = [names.index(g[0]) for g in groups] + [names.index(PLATE)]
    pairs = reference.pair_resistance_ohm
    for i, a in enumerate(indices):
        for j, b in enumerate(indices[:i]):
            assert solved[i][j] == pytest.approx(pairs[a][b], rel=1e-6)
    # The plate's node sits at the plate: none of its written resistances is
    # the graph's resistance from the open landing to the same source.
    for source in range(fingers):
        assert not math.isclose(
            solved[fingers][source],
            pairs[names.index(LANDING)][indices[source]],
            rel_tol=1e-6,
        )


@pytest.mark.parametrize("fingers", [1, 2], ids=["scalar", "multi_terminal"])
@pytest.mark.parametrize(
    "plate_in_stack", [False, True], ids=["outside-stack", "unknown-sheet"]
)
def test_unclaimed_landing_cannot_stand_in_for_a_capacitor(
    tmp_path, fingers, monkeypatch, plate_in_stack
):
    stock = extract.get_parasitics_deck("sky130")
    metals = stock.metals[:3] + ((None,) if plate_in_stack else ())
    deck = replace(stock, metals=metals)
    monkeypatch.setattr(extract, "get_parasitics_deck", lambda name: deck)
    # The open MCON cannot stand in for the plate on met3. With met3 in
    # the stack, its unknown sheet resistance precludes a matrix. Outside
    # the stack, the solvable conductor graph lacks the plate attachment.
    layout = _source_with_mim_bottom_plate(fingers)
    star_legs = []
    for cap in (64, fingers + 2):
        report, path = _network_run(
            tmp_path, f"mim_{cap}", layout, {"max_terminals": cap}
        )
        if plate_in_stack:
            (net,) = [
                n
                for n in report["extraction"]["resistance_graph"]["nets"]
                if any(d["detail"].get("role") == "metal3" for d in n["diagnostics"])
            ]
            assert net["resistance_source"] == "legacy"
            assert net["pair_resistance_ohm"] == []
        else:
            net = _source_with_landing(report)
            if cap == fingers + 2:
                assert len(net["terminals"]) == cap
        assert net["network"] == {
            "written": "legacy",
            "resistor_count": None,
            "fallback_reason": "sheet_resistance_unknown"
            if plate_in_stack
            else "terminal_mismatch",
        }
        cards = _cards(path)
        (bottom_plate,) = [c[1] for c in cards if c[0].startswith("C$")]
        endpoints = {bottom_plate, *(c[3] for c in cards if c[0].startswith("M$"))}
        legs = _source_star_legs(cards, net["net_id"])
        assert len(legs) == fingers + 1
        assert {c[1] for c in legs} == endpoints
        star_legs.append(legs)
    assert star_legs[1] == star_legs[0]


def _stacked_source_layout():
    layout = _parallel_fingers()
    top = layout.top_cell()
    top.shapes(layout.layer(67, 44)).insert(kdb.Box(165, 165, 335, 335))
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(100, 100, 400, 400))
    return layout


def test_stacked_contact_preserves_the_pin_to_card_resistances(tmp_path):
    layout = _stacked_source_layout()
    reference, reference_path = _network_run(tmp_path, "raw", layout)
    report, path = _network_run(tmp_path, "grouped", layout, {"max_terminals": 3})
    assert len(_net(reference, "S")["terminals"]) == 5
    source = _net(report, "S")
    assert len(source["terminals"]) == 3
    assert source["network"]["written"] == "reduced"
    resistors = _net_resistors(reference_path, "S")
    assert len(resistors) == 2
    assert _net_resistors(path, "S") == pytest.approx(resistors, rel=1e-6)


def test_stacked_contact_preserves_the_over_cap_count(tmp_path):
    report, _ = _network_run(
        tmp_path, "count", _stacked_source_layout(), {"max_terminals": 2}
    )
    (diagnostic,) = _net(report, "S")["diagnostics"]
    assert diagnostic["detail"] == {
        "terminals": 3,
        "raw_terminals": 5,
        "adjusted_terminals": 3,
        "max_terminals": 2,
    }


@pytest.mark.parametrize("bridge", [True, False], ids=["metal_bridge", "separate_pads"])
def test_stacked_contacts_follow_physical_metal_between_islands(tmp_path, bridge):
    layout = _isolated_source_islands()
    top = layout.top_cell()
    for y in (250, 750):
        top.shapes(layout.layer(67, 44)).insert(kdb.Box(165, y - 85, 335, y + 85))
        top.shapes(layout.layer(68, 20)).insert(kdb.Box(100, y - 150, 400, y + 150))
    if bridge:
        top.shapes(layout.layer(68, 20)).insert(kdb.Box(100, 400, 400, 600))
    report, _ = _network_run(tmp_path, "islands", layout, {"max_terminals": 2})
    source = _net(report, "S")
    if bridge:
        assert source["terminals"] == ["device@0.2500,0.2500", "pin:S@0.2500,0.2500"]
        assert source["diagnostics"] == []
    else:
        (diagnostic,) = source["diagnostics"]
        assert diagnostic["detail"]["adjusted_terminals"] == 3
        assert source["network"]["fallback_reason"] == "graph_too_large"


# -- Which pieces a port or landing looks at (issue #11174) -------------------


class _EveryPiece(PieceIndex):
    """The lookup with nothing narrowed: the reference the index must match."""

    def __init__(self, boxes):
        self._count = len(boxes)

    def touching(self, box):
        return list(range(self._count))


def _via_lattice(n, ports=()):
    """Two plates joined by ``n x n`` landings on a 2 um pitch."""
    plate = (kdb.Polygon(kdb.Box(0, 0, n * 2000, n * 2000)),)
    landings = [
        LandingInput(
            "M1",
            "M2",
            kdb.Box(i * 2000 + 500, j * 2000 + 500, i * 2000 + 700, j * 2000 + 700),
            0.04,
            1.0,
        )
        for i in range(n)
        for j in range(n)
    ]
    return build_resistance_graph(
        [RoleInput("M1", 0.1, plate), RoleInput("M2", 0.1, plate)],
        list(ports),
        landings,
        0.001,
        max_cells=10**5,
        max_nodes=10**5,
        max_edges=10**6,
    )


@pytest.mark.parametrize("n", [3, 9])
def test_a_landing_examines_only_the_pieces_around_it(n, monkeypatch):
    calls = []
    real = erg.contact_factor

    def spy(piece, patch):
        calls.append(patch)
        return real(piece, patch)

    monkeypatch.setattr(erg, "contact_factor", spy)
    graph = _via_lattice(n)
    assert graph.status == "ok"
    pieces = sum(node.kind == "piece" for node in graph.nodes)
    attaches = 2 * n * n  # each landing attaches on both its roles
    # A patch that is one piece touches that piece and its eight neighbours,
    # whatever the size of the plate around them.
    assert len(calls) <= 9 * attaches
    assert pieces == 2 * (2 * n + 1) ** 2  # which examining every piece costs


def test_indexed_lookup_builds_the_same_graph_as_examining_every_piece(monkeypatch):
    ports = [
        PortInput("edge", (("M1", kdb.Box(0, 300, 0, 3100)),)),
        PortInput("area", (("M2", kdb.Box(100, 100, 2600, 900)),)),
        PortInput(
            "both",
            (
                ("M1", kdb.Box(3000, 6000, 3400, 6000)),
                ("M1", kdb.Box(3200, 5800, 3900, 6000)),
            ),
        ),
    ]
    indexed = _via_lattice(3, ports)
    monkeypatch.setattr(erg, "PieceIndex", _EveryPiece)
    assert indexed.as_dict() == _via_lattice(3, ports).as_dict()


def _port_edges(graph):
    """``{piece left/bottom/right/top: resistance}`` of the one port."""
    boxes = {node.id: node.bbox for node in graph.nodes}
    return {boxes[e.a]: e.resistance_ohm for e in graph.edges if e.b.startswith("port")}


def _edge_port_on_strip(edge):
    """A 2 um strip cut at its middle, with one zero-width port ``edge``."""
    strip = (kdb.Polygon(kdb.Box(0, 0, 2000, 500)),)
    return build_resistance_graph(
        [RoleInput("M1", 10.0, strip, extra_cut_x=(1000,))],
        [PortInput("P", (("M1", edge),))],
        [],
        0.001,
    )


def test_pieces_that_only_touch_a_patch_are_still_found():
    """An edge port abuts its pieces without overlapping any of them."""
    middle = _edge_port_on_strip(kdb.Box(1000, 0, 1000, 500))
    assert _port_edges(middle) == {
        (0, 0, 1000, 500): 10.0,
        (1000, 0, 2000, 500): 10.0,
    }
    # Partly off the metal: the part that lies along a side is the contact.
    end = _edge_port_on_strip(kdb.Box(2000, 250, 2000, 900))
    assert _port_edges(end) == {(1000, 250, 2000, 500): 20.0}
    corner = _edge_port_on_strip(kdb.Box(2000, 500, 2000, 900))
    assert [d.code for d in corner.diagnostics] == ["unattached_port"]


def test_attachment_order_follows_node_id_strings():
    """Twelve pieces under one patch: ``M1:10`` sorts before ``M1:2``."""
    strip = (kdb.Polygon(kdb.Box(0, 0, 1200, 500)),)
    box = kdb.Box(0, 0, 1200, 500)
    graph = build_resistance_graph(
        [
            RoleInput("M1", 10.0, strip, extra_cut_x=tuple(range(100, 1200, 100))),
            RoleInput("M2", 10.0, strip),
        ],
        [PortInput("P", (("M2", box),))],
        [LandingInput("M1", "M2", box, 0.04, 0.0)],
        0.001,
    )
    (joined,) = graph.shared_landing_pieces
    assert joined == (*sorted(f"M1:{k}" for k in range(12)), "M2:0")
