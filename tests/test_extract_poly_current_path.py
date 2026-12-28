"""Which nodes of a conductor graph carry current between its ports (#9918).

`klayout_tools.extract_poly_current_path.current_carrying_nodes` is the
topological half of the dead-end rule: given the adjacency of a fragment's
mesh cells and the cells its non-gate ports land on, it keeps the cells on a
simple path between two ports and drops the branches that only hang off one.
No geometry here -- `tests/test_extract_poly_dead_end.py` meshes real
fragments, and `tests/test_extract_star_gate_poly_routes.py` runs the rule
through `klt extract`.
"""

from __future__ import annotations

from klayout_tools.extract_poly_current_path import current_carrying_nodes


def _graph(*edges):
    adjacency: dict[str, set[str]] = {}
    for a, b in edges:
        adjacency.setdefault(a, set()).add(b)
        adjacency.setdefault(b, set()).add(a)
    return adjacency


def test_a_chain_between_two_ports_is_all_path():
    graph = _graph(("a", "b"), ("b", "c"), ("c", "d"))
    assert current_carrying_nodes(graph, {"a", "d"}) == {"a", "b", "c", "d"}


def test_a_branch_off_the_path_is_dropped_at_any_length():
    graph = _graph(("a", "b"), ("b", "c"), ("b", "x"), ("x", "y"), ("y", "z"))
    assert current_carrying_nodes(graph, {"a", "c"}) == {"a", "b", "c"}


def test_a_dead_end_loop_is_dropped_too():
    """A closed loop off one cell of the path has no way back to a port but
    the cell it came from: a gate comb with a ring in it is still dead-end."""
    graph = _graph(
        ("a", "b"), ("b", "c"), ("b", "x"), ("x", "y"), ("y", "z"), ("z", "x")
    )
    assert current_carrying_nodes(graph, {"a", "c"}) == {"a", "b", "c"}


def test_a_loop_that_rejoins_the_path_is_a_parallel_path_and_stays():
    graph = _graph(("a", "b"), ("b", "c"), ("b", "x"), ("x", "c"), ("c", "d"))
    assert current_carrying_nodes(graph, {"a", "d"}) == {"a", "b", "c", "d", "x"}


def test_a_detour_is_path_and_so_is_everything_it_runs_through():
    """The U-shaped route: the only way between the ports is the long way
    round, so every cell of it carries the current -- wherever the cells
    are relative to the ports."""
    ring = [f"u{i}" for i in range(8)]
    graph = _graph(("a", ring[0]), *zip(ring, ring[1:], strict=False), (ring[-1], "b"))
    assert current_carrying_nodes(graph, {"a", "b"}) == {"a", "b", *ring}


def test_a_port_on_a_branch_makes_the_branch_a_path():
    graph = _graph(("a", "b"), ("b", "c"), ("b", "x"), ("x", "y"))
    assert current_carrying_nodes(graph, {"a", "c", "y"}) == {"a", "b", "c", "x", "y"}


def test_a_branch_attached_through_two_adjacent_cells_is_kept():
    """One-sided by design: a two-cell-wide branch shares an edge with the
    path (two adjacent path cells both touch it) and rung after rung with
    itself, so it is indistinguishable here from a parallel path and is kept
    whole -- the direction that cannot remove real resistance."""
    graph = _graph(
        ("a", "b"), ("b", "c"), ("c", "d"),  # the path
        ("b", "x1"), ("c", "x2"), ("x1", "x2"),  # the neck
        ("x1", "y1"), ("x2", "y2"), ("y1", "y2"),  # the rest of the branch
    )  # fmt: skip
    assert current_carrying_nodes(graph, {"a", "d"}) == set(graph)


def test_a_single_cell_tail_beyond_a_wide_neck_is_dropped():
    graph = _graph(
        ("a", "b"), ("b", "c"), ("c", "d"), ("b", "x"), ("c", "x"), ("x", "y")
    )  # fmt: skip
    assert current_carrying_nodes(graph, {"a", "d"}) == {"a", "b", "c", "d", "x"}


def test_two_ports_in_one_node_are_that_node_alone():
    graph = _graph(("a", "b"), ("b", "c"))
    assert current_carrying_nodes(graph, ["b", "b"]) == {"b"}


def test_no_ports_and_a_single_port_leave_at_most_the_port():
    graph = _graph(("a", "b"), ("b", "c"))
    assert current_carrying_nodes(graph, []) == set()
    assert current_carrying_nodes(graph, {"a"}) == {"a"}


def test_ports_in_separate_components_are_not_joined():
    graph = _graph(("a", "b"), ("c", "d"))
    assert current_carrying_nodes(graph, {"a", "d"}) == {"a", "d"}


def test_a_port_that_is_not_a_node_is_ignored():
    graph = _graph(("a", "b"), ("b", "c"))
    assert current_carrying_nodes(graph, {"a", "c", "nowhere"}) == {"a", "b", "c"}


def test_the_input_graph_is_not_modified():
    graph = _graph(("a", "b"), ("b", "c"), ("b", "x"))
    before = {node: set(neighbours) for node, neighbours in graph.items()}
    current_carrying_nodes(graph, {"a", "c"})
    assert graph == before


def test_a_long_chain_does_not_recurse():
    """A fragment's mesh runs to thousands of cells; the search is iterative."""
    n = 6000
    edges = [(i, i + 1) for i in range(n)] + [(n // 2, "t0")]
    edges += [(f"t{i}", f"t{i + 1}") for i in range(n // 2)]
    result = current_carrying_nodes(_graph(*edges), {0, n})
    assert result == set(range(n + 1))
