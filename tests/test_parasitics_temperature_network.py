"""The reduced terminal network at a temperature (issue #12122):
``klt pex --resistance-graph --resistance-network`` against an independent
solve of the temperature-adjusted unreduced graph.

The graph is captured from a run *without* the feature, each of its edges is
rescaled here by its own layer's factor, and the result is solved by this
module's own nodal solver. Nothing under test computes the expected values.
The stated tolerance is 1e-6 relative, the reduction's own acceptance bound.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract_resistance_graph
from klayout_tools.parasitics_temperature import ResistanceTemperature
from test_extract_resistance_network import (
    _run_pex_trunk,
    _trunk_leg_positions,
    _trunk_network_cards,
)
from test_parasitics_temperature import _tempco

TOLERANCE_REL = 1e-6
TEMPERATURES = (25.0, 75.0, -25.0)

#: Graph role -> tc1 per degree C. Poly and the poly contact are not named, so
#: they are held. li1 and met1 differ, so the current split between the two
#: parallel paths moves with temperature.
GRAPH_TC1 = {"metal0": 0.004, "metal1": 0.001, "mcon": -0.0005}
FILE_ROLES = {"metal0": "metals[0]", "metal1": "metals[1]", "mcon": "cuts[0]"}


def _strapped_layout() -> kdb.Layout:
    """Sky130 net ``NT``: three contacted poly resistor heads on an li1 trunk,
    with a met1 strap (two mcon landings) in parallel with the trunk between
    the outer two."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer: tuple[int, int], box: kdb.Box) -> None:
        top.shapes(layout.layer(*layer)).insert(box)

    def label(text: str, x: int, y: int) -> None:
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(text, kdb.Trans(x, y)))

    li1, poly, marker, licon = (67, 20), (66, 20), (66, 13), (66, 44)
    draw(li1, kdb.Box(1000, 2000, 11000, 2700))
    label("NT", 6000, 2350)
    for x, name in ((1500, "R1"), (10500, "R2"), (6000, "R3")):
        draw(poly, kdb.Box(x - 100, 1000, x + 100, 2370))
        draw(marker, kdb.Box(x - 100, 1200, x + 100, 1800))
        draw(licon, kdb.Box(x - 85, 2200, x + 85, 2370))
        draw(licon, kdb.Box(x - 85, 1000, x + 85, 1170))
        draw(li1, kdb.Box(x - 400, 1000, x + 400, 1600))
        label(name, x, 1300)
    draw((68, 20), kdb.Box(2200, 2300, 9800, 2600))  # met1
    for x in (2300, 9700):
        draw((67, 44), kdb.Box(x - 85, 2365, x + 85, 2535))  # mcon
    return layout


def _edge_scales(graph, delta_c: float) -> list[tuple[str, str, float]]:
    """``(a, b, ohms at T)`` for every edge of the reference-temperature graph."""
    role_of = {node.id: node.role for node in graph.nodes}
    for edge in graph.edges:  # a port node takes the role of its piece
        if edge.kind == "in_plane":
            for port, piece in ((edge.a, edge.b), (edge.b, edge.a)):
                if role_of[port] is None and role_of[piece] is not None:
                    role_of[port] = role_of[piece]
    scaled = []
    for edge in graph.edges:
        roles = {role_of[edge.a], role_of[edge.b]}
        if edge.kind == "via":
            key = "mcon" if roles == {"metal0", "metal1"} else "poly_contact"
            assert key == "mcon" or roles == {"poly", "metal0"}
        else:
            (key,) = roles
        factor = 1.0 + GRAPH_TC1.get(key, 0.0) * delta_c
        scaled.append((edge.a, edge.b, edge.resistance_ohm * factor))
    return scaled


_Edges = list[tuple[str, str, float]]


def _merge_shorts(edges: _Edges) -> Callable[[str], str]:
    """Each node's representative once zero-ohm edges are collapsed."""
    parent: dict[str, str] = {}

    def find(node: str) -> str:
        while parent.setdefault(node, node) != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for a, b, ohms in edges:
        if ohms == 0.0:
            parent[find(a)] = find(b)
    return find


def _conductance_rows(
    edges: _Edges, find: Callable[[str], str]
) -> dict[str, dict[str, float]]:
    rows: dict[str, dict[str, float]] = {}
    for a, b, ohms in edges:
        a, b = find(a), find(b)
        if a == b:
            continue
        for i, j in ((a, b), (b, a)):
            row = rows.setdefault(i, {})
            row[i] = row.get(i, 0.0) + 1.0 / ohms
            row[j] = row.get(j, 0.0) - 1.0 / ohms
    return rows


def _effective_resistance(edges: _Edges, source: str, ground: str) -> float:
    """Volts at ``source`` for 1 A in, ``ground`` at 0 V, all else open."""
    find = _merge_shorts(edges)
    rows = _conductance_rows(edges, find)
    source, ground = find(source), find(ground)
    for row in rows.values():
        row.pop(ground, None)
    del rows[ground]
    current = {node: float(node == source) for node in rows}
    # Sparse Gaussian elimination; the Laplacian is symmetric and, grounded,
    # positive definite, so no pivoting is needed.
    order = sorted(rows, key=lambda node: (node == source, len(rows[node])))
    for node in order[:-1]:
        row = rows.pop(node)
        pivot = row.pop(node)
        for other, value in row.items():
            factor = value / pivot
            target = rows[other]
            target.pop(node, None)
            for column, entry in row.items():
                target[column] = target.get(column, 0.0) - factor * entry
            current[other] -= factor * current[node]
    assert order[-1] == source
    return current[source] / rows[source][source]


def _reference_graph(tmp_path: Path, monkeypatch) -> tuple[object, list[str]]:
    """The unreduced graph of net ``NT`` from a run without the feature."""
    seen = []
    solve = extract_resistance_graph.terminal_resistance_matrix

    def spy(graph, **kwargs):
        seen.append(graph)
        return solve(graph, **kwargs)

    monkeypatch.setattr(extract_resistance_graph, "terminal_resistance_matrix", spy)
    report, _ = _run_pex_trunk(
        tmp_path,
        "baseline",
        _strapped_layout(),
        resistance_graph=True,
        resistance_network=True,
    )
    monkeypatch.undo()
    (graph,) = [g for g in seen if len(g.terminals) == 3]
    nets = report["extraction"]["resistance_graph"]["nets"]
    (trunk,) = [net for net in nets if net["net"] == "NT"]
    return graph, trunk["terminals"]


def _terminal_of_leg(path: Path, terminals: list[str]) -> dict[str, str]:
    """Netlist leg node -> the graph terminal at its device's placement."""
    at = {name: float(name.rsplit("@", 1)[1].split(",")[0]) for name in terminals}
    return {
        leg: min(at, key=lambda name: abs(at[name] - x))
        for leg, (x, _y) in _trunk_leg_positions(path).items()
    }


def test_reduced_network_matches_the_adjusted_unreduced_graph(tmp_path, monkeypatch):
    graph, terminals = _reference_graph(tmp_path, monkeypatch)
    node_of = dict(graph.terminals)
    tempco = _tempco(
        tmp_path,
        {FILE_ROLES[key]: {"tc1_per_c": tc1} for key, tc1 in GRAPH_TC1.items()},
    )
    solved: dict[float, dict[tuple[str, str], float]] = {}
    for temperature in TEMPERATURES:
        report, out = _run_pex_trunk(
            tmp_path,
            f"at_{temperature:g}",
            _strapped_layout(),
            resistance_graph=True,
            resistance_network=True,
            resistance_temperature=ResistanceTemperature(str(tempco), temperature),
        )
        nets = report["extraction"]["resistance_graph"]["nets"]
        (trunk,) = [net for net in nets if net["net"] == "NT"]
        assert trunk["network"] == {
            "written": "reduced",
            "resistor_count": 3,
            "fallback_reason": None,
        }
        leg_of = {
            terminal: leg for leg, terminal in _terminal_of_leg(out, terminals).items()
        }
        assert sorted(leg_of) == sorted(terminals)
        cards = [(a, b, ohms) for a, b, ohms in _trunk_network_cards(out).values()]
        adjusted = _edge_scales(graph, temperature - 25.0)
        solved[temperature] = {}
        for i, first in enumerate(terminals):
            for second in terminals[i + 1 :]:
                expected = _effective_resistance(
                    adjusted, node_of[first], node_of[second]
                )
                emitted = _effective_resistance(cards, leg_of[first], leg_of[second])
                assert emitted == pytest.approx(expected, rel=TOLERANCE_REL)
                solved[temperature][first, second] = expected

    # No single multiplier on the reference network reproduces a hot one: each
    # pair moves by its own ratio, far outside the tolerance.
    ratios = [solved[75.0][pair] / solved[25.0][pair] for pair in solved[25.0]]
    assert max(ratios) - min(ratios) > 100 * TOLERANCE_REL
