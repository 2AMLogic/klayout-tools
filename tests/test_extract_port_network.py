"""The deck ``klt extract --resistance-subcircuit`` writes (issue #10677):
pins in declaration order, resistor cards that solve back to every JSON pair
with the other ports floating, and nothing else.

Expected values are hand-counted squares times the GF180 deck's published
sheet resistances (Metal1 90 mohm/sq nominal, 76 low, 104 high).
"""

from __future__ import annotations

import re

import pytest

from _extract_resistance_port_terminals_support import RAIL as ROW_RAIL
from _extract_resistance_port_terminals_support import _row, _tie
from helpers.port_network import (
    CHAIN,
    TEE,
    TEE_PORTS,
    VSS_PORTS,
    blocks,
    cards,
    extract,
    graph_of,
    rail_layout,
    reproduces,
    two_rails,
)
from klayout_tools.extract_declared_ports import ResistancePort
from klayout_tools.extract_port_network import port_network_subcircuits
from klayout_tools.extract_resistance_network import reduce_terminal_network
from test_extract_resistance_ports import EAST, RAIL, WEST


@pytest.fixture
def rail(tmp_path) -> str:
    return rail_layout(tmp_path)


def _assert_deck_reproduces(text: str, graph: dict, name: str = "VDD_RAIL") -> None:
    written = cards(text, name)
    assert written, "the deck carries no resistor card"
    assert {pin for card in written for pin in card[:2]} == set(graph["terminals"])
    assert reproduces(written, graph), (written, graph["pair_resistance_ohm"])


@pytest.mark.parametrize(
    ("corner", "ohm"), [(None, 0.90), ("lrhc", 0.76), ("hrhc", 1.04)]
)
def test_two_port_rail_is_one_resistor_equal_to_the_json_pair(
    rail, tmp_path, corner, ohm
):
    deck = tmp_path / "net" / "rail.spice"
    options = {"deck_options": {"parasitic_corner": corner}} if corner else {}
    report = extract(rail, [WEST, EAST], deck, **options)
    graph = graph_of(report)
    pair = graph["pair_resistance_ohm"][0][1]
    assert pair == pytest.approx(ohm)
    text = deck.read_text()
    assert text.startswith("* ")  # SPICE reads the first line as the title
    assert [line for line in text.splitlines() if not line.startswith("*")] == [
        ".SUBCKT VDD_RAIL west east",
        f"R1 west east {format(pair, '.12g')}",
        ".ENDS VDD_RAIL",
    ]
    assert reproduces(cards(text), graph)


@pytest.mark.parametrize(
    ("shapes", "ports", "pairs", "count"),
    [
        ([RAIL], CHAIN, {("m", "z"): 0.27, ("z", "a"): 0.54, ("m", "a"): 0.81}, 2),
        (
            [RAIL, TEE],
            TEE_PORTS,
            {("l", "r"): 0.90, ("l", "t"): 0.72, ("r", "t"): 0.72},
            3,
        ),
    ],
    ids=["series", "tee"],
)
def test_written_cards_reproduce_every_pair_with_the_rest_floating(
    tmp_path, shapes, ports, pairs, count
):
    """The pins follow the declaration order, and the cards as written -- not
    the ideal reduction -- solve back to every JSON pair, whatever the mesh
    read. The T reduces to a full triangle, the chain to two cards."""
    from test_extract_resistance_ports import VDD, _write

    path = _write(tmp_path / "three.gds", shapes, [VDD])
    deck = tmp_path / "rail.spice"
    graph = graph_of(extract(path, ports, deck))
    assert (graph["status"], graph["diagnostics"]) == ("ok", [])
    assert graph["terminals"] == [p.removeprefix("name=").split(",")[0] for p in ports]
    assert all(
        graph["pair_resistance_ohm"][i][j] == pytest.approx(value, rel=0.1)
        for (a, b), value in pairs.items()
        for i, j in [(graph["terminals"].index(a), graph["terminals"].index(b))]
    )
    text = deck.read_text()
    assert blocks(text)["VDD_RAIL"][0] == graph["terminals"]
    assert len(cards(text)) == count
    _assert_deck_reproduces(text, graph)


def test_pair_values_written_as_resistors_fail_the_same_check(rail, tmp_path):
    """The control: a triangle of the pair values reads the outer pair of the
    series chain through the parallel path the third card adds."""
    deck = tmp_path / "rail.spice"
    graph = graph_of(extract(rail, CHAIN, deck))
    names, matrix = graph["terminals"], graph["pair_resistance_ohm"]
    naive = [
        (names[i], names[j], matrix[i][j]) for i in range(3) for j in range(i + 1, 3)
    ]
    assert not reproduces(naive, graph)
    _assert_deck_reproduces(deck.read_text(), graph)


def test_deck_holds_only_subcircuit_and_resistor_cards(rail, tmp_path):
    deck = tmp_path / "rail.spice"
    extract(rail, [WEST, EAST], deck)
    text = deck.read_text()
    assert all(
        re.fullmatch(r"\.SUBCKT \S+( \S+)+|R\d+ \S+ \S+ \S+|\.ENDS \S+|\* .*", line)
        for line in text.splitlines()
    )
    assert not re.search(r"\.model|RES$|^(?:[CMXDLQV]\d|\.GLOBAL)", text, re.M)


def test_coincident_ports_stay_two_pins_joined_by_a_zero_ohm_card(rail, tmp_path):
    twin = "name=w2,net=VDD,layer=metal0,edge=left"
    deck = tmp_path / "rail.spice"
    graph = graph_of(extract(rail, [WEST, twin, EAST], deck))
    assert [v for row in graph["pair_resistance_ohm"] for v in row] == pytest.approx(
        [0.0, 0.0, 0.9, 0.0, 0.0, 0.9, 0.9, 0.9, 0.0]
    )
    text = deck.read_text()
    assert blocks(text)["VDD_RAIL"][0] == ["west", "w2", "east"]
    written = cards(text)
    assert [(a, b) for a, b, _ in written] == [("west", "east"), ("west", "w2")]
    assert [ohm for _, _, ohm in written] == pytest.approx([0.9, 0.0])
    _assert_deck_reproduces(text, graph)


def test_two_names_on_one_electrode_are_a_deck_of_one_short(rail, tmp_path):
    twin = "name=w2,net=VDD,layer=metal0,edge=left"
    deck = tmp_path / "rail.spice"
    assert graph_of(extract(rail, [WEST, twin], deck))["status"] == "ok"
    assert [
        line for line in deck.read_text().splitlines() if not line.startswith("*")
    ] == [
        ".SUBCKT VDD_RAIL west w2",
        "R1 west w2 0",
        ".ENDS VDD_RAIL",
    ]


def test_export_preserves_overlapping_device_terminal_ports(tmp_path):
    deck = tmp_path / "row-rail.spice"
    ports = [_tie("row", "$1.S", "$2.S"), ROW_RAIL, _tie("sense", "$1.S")]
    graph = graph_of(extract(_row(tmp_path), ports, deck), "RAIL")
    assert graph["status"] == "ok"
    assert graph["terminals"] == ["row", "rail", "sense"]
    matrix = graph["pair_resistance_ohm"]
    assert matrix[0][1] > 0
    assert matrix[0][2] == 0

    text = deck.read_text()
    pins, written = blocks(text)["RAIL_RAIL"]
    assert pins == graph["terminals"]
    assert ("row", "sense", 0.0) in written
    _assert_deck_reproduces(text, graph, "RAIL_RAIL")


def test_ports_on_several_nets_give_one_subcircuit_per_net(tmp_path):
    deck = tmp_path / "rails.spice"
    report = extract(two_rails(tmp_path), [WEST, EAST, *VSS_PORTS], deck)
    assert {
        s["net"]: (s["name"], s["pins"], s["status"])
        for s in report["resistance_subcircuit"]["subcircuits"]
    } == {
        "VDD": ("VDD_RAIL", ["west", "east"], "written"),
        "VSS": ("VSS_RAIL", ["lo", "hi"], "written"),
    }
    assert [
        line for line in deck.read_text().splitlines() if not line.startswith("*")
    ] == [
        ".SUBCKT VDD_RAIL west east",
        "R1 west east 0.9",
        ".ENDS VDD_RAIL",
        ".SUBCKT VSS_RAIL lo hi",
        "R1 lo hi 0.9",
        ".ENDS VSS_RAIL",
    ]
    for net in ("VDD", "VSS"):
        _assert_deck_reproduces(deck.read_text(), graph_of(report, net), f"{net}_RAIL")


def test_no_resistor_floor_keeps_a_half_milliohm_segment():
    """The PEX emission floors cards at 1 mohm and fails this chain; the
    export takes no floor and writes both segments."""
    matrix = [[0.0, 0.0005, 0.7205], [0.0005, 0.0, 0.72], [0.7205, 0.72, 0.0]]
    assert reduce_terminal_network(matrix, minimum_ohm=1e-3) == (
        None,
        "singular_system",
    )
    graph = {
        "status": "ok",
        "terminals": ["a", "b", "c"],
        "pair_resistance_ohm": matrix,
        "diagnostics": [],
    }
    ports = [ResistancePort(n, "VDD", "metal0", edge="left") for n in "abc"]
    (sub,) = port_network_subcircuits(
        [{"net": "VDD", "resistance_graph": graph}], ports, []
    )
    assert sub["resistors"] == [
        {"a": "a", "b": "b", "resistance_ohm": 0.0005},
        {"a": "b", "b": "c", "resistance_ohm": 0.72},
    ]
    assert reproduces(
        [(r["a"], r["b"], r["resistance_ohm"]) for r in sub["resistors"]], graph
    )


def test_names_that_fold_onto_a_subcircuit_or_another_net_are_not_written():
    graph = {
        "status": "ok",
        "terminals": ["west", "east"],
        "pair_resistance_ohm": [[0.0, 0.9], [0.9, 0.0]],
        "diagnostics": [],
    }
    ports = [
        ResistancePort("west", "VDD", "metal0", edge="left"),
        ResistancePort("east", "VDD", "metal0", edge="right"),
    ]
    nets = [{"net": "VDD", "resistance_graph": graph}]
    (sub,) = port_network_subcircuits(nets, ports, ["RAIL"])
    assert sub["status"] == "written"
    (sub,) = port_network_subcircuits(nets, ports, ["RAIL", "vdd_rail"])
    assert (sub["status"], sub["reason"], sub["resistors"]) == (
        "not_written",
        "name_collision",
        [],
    )
    assert (
        "'VDD_RAIL'" in sub["message"]
        and "a subcircuit of this extraction" in sub["message"]
    )

    lower = [
        {"net": "VDD", "resistance_graph": graph},
        {"net": "vdd", "resistance_graph": graph},
    ]
    vdd_ports = [
        ResistancePort("w", "vdd", "metal0", edge="left"),
        ResistancePort("e", "vdd", "metal0", edge="right"),
    ]
    both = port_network_subcircuits(lower, ports + vdd_ports, [])
    assert [(s["status"], s["reason"]) for s in both] == [
        ("not_written", "name_collision")
    ] * 2
    assert all("another exported net" in s["message"] for s in both)

    skipped = {
        "status": "skipped",
        "terminals": [],
        "pair_resistance_ohm": [],
        "diagnostics": [],
    }
    mixed = port_network_subcircuits(
        [
            {"net": "VDD", "resistance_graph": graph},
            {"net": "vdd", "resistance_graph": skipped},
        ],
        ports + vdd_ports,
        [],
    )
    assert [(s["status"], s["reason"]) for s in mixed] == [
        ("written", None),
        ("not_written", "skipped"),
    ]


def test_names_that_fold_on_different_nets_are_kept_apart(tmp_path):
    """``A`` on VDD and ``a`` on VSS are pins of two subcircuits, which SPICE
    keeps apart; only names on one net fold onto each other."""
    deck = tmp_path / "rails.spice"
    ports = [
        "name=A,net=VDD,layer=metal0,edge=left",
        "name=B,net=VDD,layer=metal0,edge=right",
        "name=a,net=VSS,layer=metal0,edge=left",
        "name=b,net=VSS,layer=metal0,edge=right",
    ]
    report = extract(two_rails(tmp_path), ports, deck)
    assert [
        (s["name"], s["pins"], s["status"])
        for s in report["resistance_subcircuit"]["subcircuits"]
    ] == [
        ("VDD_RAIL", ["A", "B"], "written"),
        ("VSS_RAIL", ["a", "b"], "written"),
    ]
