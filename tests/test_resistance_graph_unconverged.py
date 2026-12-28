"""``effective_resistance`` on a solve that runs out of iterations.

The network has to be one the solver iterates on: a chain such as the single
strip of ``tests/test_resistance_graph_solve.py`` is series-reduced to an
exact solution in zero iterations (issue #11561), so no cap stops it.
"""

from __future__ import annotations

from klayout_tools.extract_resistance_graph import (
    GraphEdge,
    GraphNode,
    ResistanceGraph,
    effective_resistance,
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
