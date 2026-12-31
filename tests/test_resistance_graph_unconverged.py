"""Numerical limits of effective resistance and the terminal-pair matrix.

The network has to be one the solver iterates on: a chain such as the single
strip of ``tests/test_resistance_graph_solve.py`` is series-reduced to an
exact solution in zero iterations (issue #11561), so no cap stops it.
"""

from __future__ import annotations

import pytest

from klayout_tools.extract_resistance_graph import (
    GraphEdge,
    GraphNode,
    ResistanceGraph,
    effective_resistance,
    terminal_resistance_matrix,
)


def _mesh(side: int) -> ResistanceGraph:
    """A ``side`` x ``side`` grid of 100 ohm edges, terminals at two opposite
    corners: it keeps a core of junctions after the reduction."""
    count = side * side
    nodes = tuple(GraphNode(f"port:{i}", "port", None) for i in range(count))
    edges = tuple(
        GraphEdge(f"port:{i}", f"port:{j}", 100.0, "in_plane")
        for i in range(count)
        for j in (i + 1, i + side)
        if j < count and (j == i + side or j % side)
    )
    terminals = (("A", "port:0"), ("B", f"port:{count - 1}"))
    return ResistanceGraph("ok", nodes, edges, terminals, ())


def test_effective_resistance_is_none_when_the_solve_does_not_converge():
    assert effective_resistance(_mesh(4), "A", "B") > 0.0
    assert effective_resistance(_mesh(4), "A", "B", max_iterations=1) is None


def _three_terminal_graph(second_arm: GraphEdge) -> ResistanceGraph:
    names = ("A", "B", "C")
    nodes = tuple(GraphNode(n, "port", None) for n in names)
    edges = (GraphEdge("A", "B", 1e308, "in_plane"), second_arm)
    return ResistanceGraph("ok", nodes, edges, tuple((n, n) for n in names), ())


def test_large_shared_voltage_cancels_before_pair_resistance_overflows():
    # A--B--C: the B and C transfer diagonals sum to more than float max,
    # but subtracting their common A--B drop leaves only the B--C arm.
    graph = _three_terminal_graph(GraphEdge("B", "C", 1e307, "in_plane"))
    pairs = terminal_resistance_matrix(graph).pair_resistance_ohm
    assert pairs[1][2] == pytest.approx(1e307)


def test_pair_resistance_that_exceeds_float_range_is_refused():
    # B--A--C: both finite arms contribute in series to the B--C pair.
    graph = _three_terminal_graph(GraphEdge("A", "C", 1e308, "in_plane"))
    with pytest.raises(OverflowError, match="non-finite terminal-pair resistance"):
        terminal_resistance_matrix(graph)
