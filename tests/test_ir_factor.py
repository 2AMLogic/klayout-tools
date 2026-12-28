"""The factorise-once solver behind the terminal resistance matrix (issue
#11174): closed-form networks, agreement with ``solve_ir_drop``, and one
factorisation per net however many terminals it has."""

from __future__ import annotations

import math
import random

import pytest

from klayout_tools import ir_factor
from klayout_tools.extract_resistance_graph import (
    GraphEdge,
    GraphNode,
    ResistanceGraph,
    terminal_resistance_matrix,
)
from klayout_tools.ir_factor import FactoredNetwork
from klayout_tools.ir_solver import IRSolverError, solve_ir_drop


def _edges(*triples):
    return [
        {"id": f"e{i}", "from": a, "to": b, "resistance_ohm": r}
        for i, (a, b, r) in enumerate(triples)
    ]


def _random_mesh(size: int, seed: int):
    """A ``size x size`` mesh with resistances over four decades, a few ideal
    shorts and a few long chords."""
    rng = random.Random(seed)
    nodes = [f"n{i}_{j}" for i in range(size) for j in range(size)]
    links = []
    for i in range(size):
        for j in range(size):
            for di, dj in ((1, 0), (0, 1)):
                if i + di < size and j + dj < size:
                    r = 0.0 if rng.random() < 0.05 else 10 ** rng.uniform(-2, 2)
                    links.append((f"n{i}_{j}", f"n{i + di}_{j + dj}", r))
    links += [(*rng.sample(nodes, 2), rng.uniform(1.0, 50.0)) for _ in range(size)]
    return nodes, _edges(*links)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_transfer_matches_solve_ir_drop_for_every_injection(seed):
    nodes, edges = _random_mesh(9, seed)
    ground, *terminals = random.Random(seed).sample(nodes, 6)
    asked = [ground, *terminals]
    factored = FactoredNetwork(nodes, edges, grounded=[ground], keep=asked)
    for source in asked:
        expected = solve_ir_drop(
            nodes, edges, pads={ground: 0.0}, injections={source: 1.0}
        )["voltages"]
        assert factored.transfer(source, asked) == pytest.approx(
            [expected[t] for t in asked], rel=1e-8, abs=1e-12
        )


def test_series_chain_and_parallel_branches_have_closed_forms():
    nodes = ["g", "a", "b", "c"]
    edges = _edges(("g", "a", 2.0), ("a", "b", 3.0), ("a", "c", 6.0), ("b", "c", 0.0))
    factored = FactoredNetwork(nodes, edges, grounded=["g"], keep=["a", "b", "c"])
    # 3 ohm in parallel with 6 ohm is 2 ohm, after 2 ohm to ground.
    assert factored.transfer("b", ["g", "a", "b", "c"]) == pytest.approx(
        [0.0, 2.0, 4.0, 4.0]
    )
    assert factored.transfer("g", ["a", "b"]) == [0.0, 0.0]


def test_widely_different_resistances_keep_full_precision():
    """A diagonal with terms subtracted from it would lose the small ones."""
    nodes = ["g", "a", "b", "c"]
    edges = _edges(("g", "a", 1e9), ("a", "b", 1e-8), ("b", "c", 1e9))
    factored = FactoredNetwork(nodes, edges, grounded=["g"], keep=["c"])
    (value,) = factored.transfer("c", ["c"])
    assert value == pytest.approx(2e9, rel=1e-14)


def test_each_component_is_grounded_on_its_own_and_the_rest_left_out():
    nodes = ["g", "a", "h", "b", "loose", "end"]
    edges = _edges(("g", "a", 5.0), ("h", "b", 7.0), ("loose", "end", 1.0))
    factored = FactoredNetwork(nodes, edges, grounded=["g", "h"], keep=["a", "b"])
    assert factored.transfer("a", ["a", "b"]) == [5.0, 0.0]
    assert factored.transfer("b", ["a", "b"]) == [0.0, 7.0]
    for name in ("loose", "missing"):
        with pytest.raises(IRSolverError, match="no path to ground"):
            factored.transfer(name, ["a"])
        with pytest.raises(IRSolverError, match="no path to ground"):
            factored.transfer("a", [name])


def test_only_kept_and_grounded_nodes_can_be_asked_about():
    nodes = ["g", "inner", "end"]
    edges = _edges(("g", "inner", 1.0), ("inner", "end", 2.0))
    factored = FactoredNetwork(nodes, edges, grounded=["g"], keep=["end"])
    assert factored.transfer("end", ["end", "g"]) == [3.0, 0.0]
    with pytest.raises(IRSolverError, match="was not kept"):
        factored.transfer("end", ["inner"])


def test_unsolvable_networks_give_none_rather_than_numbers():
    nodes = ["g", "a", "b"]
    edges = _edges(("g", "a", 1.0), ("a", "b", math.inf))
    open_link = FactoredNetwork(nodes, edges, grounded=["g"], keep=["a"])
    assert open_link.singular
    assert open_link.transfer("a", ["a"]) is None
    # Finite pivots whose voltages overflow.
    edges = _edges(("g", "a", 1e308), ("a", "b", 1e308))
    huge = FactoredNetwork(nodes, edges, grounded=["g"], keep=["b"])
    assert not huge.singular
    assert huge.transfer("b", ["b"]) is None


def test_a_malformed_network_is_rejected_like_solve_ir_drop():
    edges = _edges(("g", "a", 1.0))
    with pytest.raises(IRSolverError, match="unknown node"):
        FactoredNetwork(["g", "a"], edges, grounded=["z"], keep=["a"])
    with pytest.raises(IRSolverError, match="negative/NaN"):
        edges = _edges(("g", "a", -1.0))
        FactoredNetwork(["g", "a"], edges, grounded=["g"], keep=["a"])


def test_a_terminal_matrix_factorises_its_net_once(monkeypatch):
    calls = []
    real = ir_factor._eliminate

    def spy(rows, ground, last):
        calls.append(len(rows))
        return real(rows, ground, last)

    monkeypatch.setattr(ir_factor, "_eliminate", spy)
    names = [f"t{k}" for k in range(6)]
    graph = ResistanceGraph(
        "ok",
        tuple(GraphNode(f"port:{k}", "port", None) for k in range(6)),
        tuple(
            GraphEdge(f"port:{k}", f"port:{k + 1}", 2.0, "in_plane") for k in range(5)
        ),
        tuple((name, f"port:{k}") for k, name in enumerate(names)),
        (),
    )
    matrix = terminal_resistance_matrix(graph)
    assert matrix.solves == 5
    assert len(calls) == 1
    for i, row in enumerate(matrix.pair_resistance_ohm):
        assert row == pytest.approx([2.0 * abs(i - j) for j in range(6)])


@pytest.mark.parametrize("kind", ["in_plane", "via", "mixed"])
def test_one_transfer_per_tap_serves_both_matrices(monkeypatch, kind):
    # 64 taps on a 4095-ohm rail, with one cut in the mixed case.
    nodes = tuple(GraphNode(f"n{i}", "port", None) for i in range(4096))
    kinds = ["via", *(["in_plane"] * 4094)] if kind == "mixed" else [kind] * 4095
    edges = tuple(
        GraphEdge(nodes[i].id, nodes[i + 1].id, 1.0, edge_kind)
        for i, edge_kind in enumerate(kinds)
    )
    terminals = tuple((f"tap{i:02}", nodes[65 * i].id) for i in range(64))
    widths = []
    transfer = FactoredNetwork.transfer

    def counted(self, source, targets):
        widths.append(len(targets))
        return transfer(self, source, targets)

    monkeypatch.setattr(FactoredNetwork, "transfer", counted)
    result = terminal_resistance_matrix(
        ResistanceGraph("ok", nodes, edges, terminals, ())
    )
    assert result.solves == len(widths) == 63
    assert max(widths) == (65 if kind == "mixed" else 64)
    assert result.pair_resistance_ohm[0][-1] == pytest.approx(4095)
    cut = {"in_plane": 0, "via": 4095, "mixed": 1}[kind]
    assert result.pair_split_ohm[0][-1] == pytest.approx((4095 - cut, cut))


def test_mixed_mesh_splits_each_pair_by_its_own_current():
    graph = ResistanceGraph(
        "ok",
        tuple(GraphNode(t, "port", None) for t in "ABC"),
        (
            GraphEdge("A", "B", 4.0, "in_plane"),
            GraphEdge("B", "C", 1.0, "via"),
            GraphEdge("C", "A", 3.0, "in_plane"),
        ),
        tuple((t, t) for t in "ABC"),
        (),
    )
    result = terminal_resistance_matrix(graph)
    # Opposite paths in this triangle split the ampere inversely with resistance.
    for i, j, ohm, cut_amps in [
        (0, 1, 2, 1 / 2),
        (0, 2, 15 / 8, 3 / 8),
        (1, 2, 7 / 8, 7 / 8),
    ]:
        cut_ohm = cut_amps**2  # one 1-ohm cut
        assert result.pair_split_ohm[i][j] == pytest.approx((ohm - cut_ohm, cut_ohm))
        assert result.pair_split_ohm[j][i] == result.pair_split_ohm[i][j]
