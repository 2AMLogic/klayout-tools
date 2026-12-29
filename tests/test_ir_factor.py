"""The factorise-once solver behind the terminal resistance matrix (issue
#11174): closed-form networks, agreement with ``solve_ir_drop``, one
factorisation per net however many terminals it has, and cut ends read rather
than kept (issue #11173)."""

from __future__ import annotations

import math
import random
from dataclasses import replace

import klayout.db as kdb
import pytest

from klayout_tools import _time_budget, ir_factor
from klayout_tools._time_budget import TimeBudgetExceeded, time_budget
from klayout_tools.extract_resistance_graph import (
    GraphEdge,
    GraphNode,
    LandingInput,
    PortInput,
    ResistanceGraph,
    RoleInput,
    build_resistance_graph,
    terminal_resistance_matrix,
)
from klayout_tools.ir_factor import FactoredNetwork
from klayout_tools.ir_solver import IRSolverError, solve_ir_drop
from test_extract_resistance_graph import DBU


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


def test_read_nodes_are_answered_without_a_dense_block():
    """Many nodes to read the voltage of must not be kept (issue #11173): the
    kept block is dense and its elimination costs the cube of its size."""
    nodes, edges = _random_mesh(9, 7)
    ground, source, *read = random.Random(7).sample(nodes, 14)
    asked = [source, *read]
    expected = solve_ir_drop(
        nodes, edges, pads={ground: 0.0}, injections={source: 1.0}
    )["voltages"]
    stored = FactoredNetwork(nodes, edges, grounded=[ground], keep=[source], read=read)
    kept = FactoredNetwork(nodes, edges, grounded=[ground], keep=asked)
    assert stored.transfer(source, asked) == pytest.approx(
        [expected[n] for n in asked], rel=1e-8, abs=1e-12
    )
    assert kept.transfer(source, asked) == pytest.approx(
        [expected[n] for n in asked], rel=1e-8, abs=1e-12
    )
    bare = FactoredNetwork(nodes, edges, grounded=[ground], keep=[source])
    assert stored.work == bare.work < kept.work
    assert stored.transfer(source, [ground]) == [0.0]
    # With every column stored, any node of a grounded component can be read.
    (other,) = [n for n in nodes if n not in asked and n != ground][:1]
    (voltage,) = stored.transfer(source, [other])
    assert voltage == pytest.approx(expected[other], rel=1e-8)
    # A kept node that is also read is kept, nothing else is stored for it.
    both = FactoredNetwork(
        nodes, edges, grounded=[ground], keep=[source], read=[source]
    )
    assert both.work == bare.work
    with pytest.raises(IRSolverError, match="was not kept"):
        both.transfer(source, read[:1])
    # The singular and unsolvable answers are the same for a read node.
    open_link = FactoredNetwork(
        ["g", "a", "b"],
        _edges(("g", "a", 1.0), ("a", "b", math.inf)),
        grounded=["g"],
        keep=["a"],
        read=["b"],
    )
    assert open_link.singular
    assert open_link.transfer("a", ["b"]) is None


def _ticking_clock(monkeypatch):
    """A clock that advances one second per reading, after the factorisation."""
    ticks = iter(range(10_000))
    eliminating = [True]
    real = ir_factor._eliminate

    def eliminate(rows, ground, last, **options):
        try:
            return real(rows, ground, last, **options)
        finally:
            eliminating[0] = False

    monkeypatch.setattr(ir_factor, "_eliminate", eliminate)
    monkeypatch.setattr(
        _time_budget, "clock", lambda: 0.0 if eliminating[0] else float(next(ticks))
    )


def test_storing_every_column_checks_the_budget(monkeypatch):
    """The columns a ``read`` set makes the network store are mapped one
    checkpoint at a time (issue #11175's budget, issue #11173's storage)."""
    nodes, edges = _random_mesh(9, 7)
    ground, source, *read = random.Random(7).sample(nodes, 14)
    _ticking_clock(monkeypatch)
    with pytest.raises(TimeBudgetExceeded), time_budget(5.0):
        FactoredNetwork(nodes, edges, grounded=[ground], keep=[source], read=read)
    _ticking_clock(monkeypatch)
    with time_budget(5.0):
        FactoredNetwork(nodes, edges, grounded=[ground], keep=[source])


def test_a_substitution_over_every_column_checks_the_budget(monkeypatch):
    nodes, edges = _random_mesh(9, 7)
    ground, source, *read = random.Random(7).sample(nodes, 14)
    factored = FactoredNetwork(
        nodes, edges, grounded=[ground], keep=[source], read=read
    )
    ticks = iter(range(10_000))
    monkeypatch.setattr(_time_budget, "clock", lambda: float(next(ticks)))
    with pytest.raises(TimeBudgetExceeded), time_budget(5.0):
        factored.transfer(source, read)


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

    def spy(rows, ground, last, **options):
        calls.append(len(rows))
        return real(rows, ground, last, **options)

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


def _via_lattice(n: int) -> ResistanceGraph:
    """Two square plates joined by an ``n x n`` via lattice, three taps on
    the lower one: many cuts, few terminals (issue #11173)."""
    pitch = 2000
    plate = (kdb.Polygon(kdb.Box(0, 0, n * pitch, n * pitch)),)
    return build_resistance_graph(
        [RoleInput("M1", 0.125, plate), RoleInput("M2", 0.125, plate)],
        [
            PortInput(f"t{k}", (("M1", kdb.Box(k * pitch, 0, k * pitch + 300, 300)),))
            for k in range(3)
        ],
        [
            LandingInput(
                "M1",
                "M2",
                kdb.Box(
                    i * pitch + 500, j * pitch + 500, i * pitch + 700, j * pitch + 700
                ),
                0.04,
                1.0,
            )
            for i in range(n)
            for j in range(n)
        ],
        DBU,
        max_cells=10**6,
        max_nodes=10**7,
        max_edges=10**8,
    )


def test_cut_endpoints_are_read_not_kept_on_a_via_lattice(monkeypatch):
    """The sheet/cut split reads the voltage at both ends of every cut. Those
    endpoints must not be kept for elimination last: a block over them fills
    in and costs the cube of the via count. Counted, not timed: the lattice
    factorises with only its terminals kept and with exactly the elimination
    work of the same lattice when no split is needed."""
    graph = _via_lattice(6)
    assert graph.status == "ok"
    runs = []
    real = ir_factor._eliminate

    def spy(rows, ground, last, **options):
        runs.append((len(last), real(rows, ground, last, **options)))
        return runs[-1][1]

    monkeypatch.setattr(ir_factor, "_eliminate", spy)
    result = terminal_resistance_matrix(graph)
    assert (result.status, result.solves) == ("ok", 2)
    for i, row in enumerate(result.pair_split_ohm):
        for j, (sheet, cut) in enumerate(row):
            assert sheet + cut == pytest.approx(result.pair_resistance_ohm[i][j])
            assert (sheet > 0.0 and cut > 0.0) == (i != j)
    terminal_resistance_matrix(
        replace(graph, edges=tuple(replace(e, kind="in_plane") for e in graph.edges))
    )
    assert [kept for kept, _ in runs] == [len(graph.terminals)] * 2
    assert runs[0][1][3] == runs[1][1][3]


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
