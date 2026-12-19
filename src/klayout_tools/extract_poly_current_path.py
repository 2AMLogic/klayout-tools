"""Which nodes of a conductor graph can carry DC current between its ports
(issue #9918).

``klt extract --parasitics`` has to tell, inside one poly fragment, the poly
that joins two non-gate ports -- a strip between two resistor heads, however
it is routed -- from the poly that only hangs off that path: a gate finger,
the comb behind it, a stub. The first answer was the bounding box of the
ports, which is wrong both ways on any route that is not a straight strip: a
U-shaped route leaves the box, and a stub beside a raised head sits inside it.
The question is topological, and this module answers it on a graph, with no
geometry in it: the caller meshes the fragment into rectangles
(:func:`klayout_tools.resistor_mesh.decompose_manhattan_polygon`) and hands
over their adjacency and the cells its ports land on.

A node **carries current** when it lies on a simple path between two of the
ports. Removing any other node's branch cannot change the resistance between
any two ports, so that branch is dead-end. The test is the block structure of
the graph: tie every port to one extra node and a cell is on a path between
two ports exactly when it is in a biconnected block of that augmented graph
that contains the extra node -- a cycle through the extra node enters at one
port and leaves at another. A branch that hangs off a single cell of the path,
however large or loopy, is its own block and is dropped; a loop that rejoins
the path in two places is a parallel path, and stays.

The answer is deliberately one-sided. A dead-end branch whose attachment is
wider than one mesh cell shares an edge with the path and is kept, so a branch
is never reported dead unless every route from it to a port goes through one
cell of the path -- the direction that cannot remove real path resistance.

This is a **private implementation module, not part of the public API**, and
a leaf: it imports nothing from the package.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from collections.abc import Hashable, Iterable, Iterator, Mapping

    Node = TypeVar("Node", bound=Hashable)

#: One depth-first frame: the node, its parent (``None`` at the root) and the
#: iterator over the neighbours it has not yet tried.
_Frame = tuple[Any, Any, "Iterator[Any]"]


def _next_unseen(
    node: Any,
    parent: Any,
    neighbours: Iterator[Any],
    order: dict[Any, int],
    low: dict[Any, int],
) -> Any:
    """The next neighbour of ``node`` the search has not reached, or ``None``
    when they are all done. Every already-reached neighbour that is not the
    parent is a back edge, and lowers ``node``'s low point on the way."""
    for other in neighbours:
        if other not in order:
            return other
        if other != parent:
            low[node] = min(low[node], order[other])
    return None


def _pop_block(path: list[Any], top: Any, last: Any) -> set[Any]:
    """The block closed by the tree edge ``top`` -> ``last``: ``top`` and
    every node on ``path`` from ``last`` up, which it removes."""
    block = {top}
    while True:
        node = path.pop()
        block.add(node)
        if node == last:
            return block


def _blocks_at_root(graph: Mapping[Any, Iterable[Any]], root: Any) -> list[set[Any]]:
    """The biconnected blocks of ``graph`` that contain ``root``. Iterative
    Tarjan from ``root``: the root has the smallest discovery number, so a
    block holds it exactly when it closes at the root. A fragment's mesh runs
    to a few thousand cells, so no recursion."""
    order: dict[Any, int] = {root: 0}
    low: dict[Any, int] = {root: 0}
    path: list[Any] = [root]
    frames: list[_Frame] = [(root, None, iter(graph[root]))]
    blocks: list[set[Any]] = []
    while frames:
        node, parent, neighbours = frames[-1]
        child = _next_unseen(node, parent, neighbours, order, low)
        if child is not None:
            order[child] = low[child] = len(order)
            path.append(child)
            frames.append((child, node, iter(graph[child])))
            continue
        frames.pop()
        if parent is None:
            continue
        low[parent] = min(low[parent], low[node])
        if low[node] >= order[parent]:
            block = _pop_block(path, parent, node)
            if parent is root:
                blocks.append(block)
    return blocks


def current_carrying_nodes(
    adjacency: Mapping[Node, Iterable[Node]], ports: Iterable[Node]
) -> set[Node]:
    """The nodes of ``adjacency`` that lie on a simple path between two
    distinct ``ports`` -- every port itself included, a port being where the
    current enters. ``adjacency`` maps each node to its neighbours and must
    be symmetric. A port that is not a node is ignored; no ports at all, or
    ports in separate components, leave just the ports themselves.

    Two ports in one node mean there is nothing to cross: that node is the
    whole answer. Callers that must treat "fewer than two ports" as "no path"
    count ports before they mesh.
    """
    graph: dict[Any, set[Any]] = {
        node: set(neighbours) for node, neighbours in adjacency.items()
    }
    sink = object()  # one extra node, tied to every port
    graph[sink] = {port for port in ports if port in adjacency}
    for port in graph[sink]:
        graph[port].add(sink)
    carrying: set[Any] = set()
    for block in _blocks_at_root(graph, sink):
        carrying |= block
    carrying.discard(sink)
    return carrying
