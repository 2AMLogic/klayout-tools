"""Find and validate a tree joining the terminals of one CMOS row net."""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping, Sequence, Set
from itertools import combinations

from .cmos_row import RowError
from .cmos_row_clearance import Box, facing_gaps, merged_defect, union_area
from .cmos_row_grid import RowGridModel
from .cmos_row_negotiate import NetFailure, NetProblem, NetRoute
from .cmos_row_route_graph import Graph, Terminal, apart, components, draw, edge_boxes
from .cmos_row_routing import Wire

_METALS = ("m1", "m2")


class NodeBudget:
    """Counts node expansions against ``max_nodes``."""

    def __init__(self, max_nodes: int):
        self.max_nodes = max_nodes
        self.left = max_nodes

    def consume(self, net: str) -> None:
        if not self.left:
            raise RowError(
                "search_limit",
                f"Search limit {self.max_nodes} reached while routing net "
                f"{net!r}; raise max_nodes",
            )
        self.left -= 1


def _search(
    graph: Graph,
    sources: Iterable[int],
    targets: frozenset[int],
    budget: NodeBudget,
    net: str,
) -> tuple[int | None, dict[int, int], int]:
    """The nearest target from the sources: its index, predecessors and the
    nodes expanded. Deterministic: equal costs expand the lower index first."""
    dist: dict[int, int] = dict.fromkeys(sources, 0)
    previous: dict[int, int] = {}
    queue = [(0, source) for source in dist]
    heapq.heapify(queue)
    done: set[int] = set()
    while queue:
        cost, node = heapq.heappop(queue)
        if node in done:
            continue
        done.add(node)
        budget.consume(net)
        if node in targets:
            return node, previous, len(done)
        for other, weight in graph.edges[node]:
            reach = cost + weight
            if other not in done and reach < dist.get(other, float("inf")):
                dist[other] = reach
                previous[other] = node
                heapq.heappush(queue, (reach, other))
    return None, previous, len(done)


def _path(previous: Mapping[int, int], hit: int, sources: Set[int]) -> list[int]:
    """The nodes of a found path from ``hit`` back to a source."""
    nodes = [hit]
    while nodes[-1] not in sources:
        nodes.append(previous[nodes[-1]])
    return nodes


def _crowded(model: RowGridModel, drawn: Iterable[tuple[str, Box]]) -> set[Box]:
    """The net's cuts that are closer than the cut spacing to another of its
    cuts. The grid keeps routed cuts off the geometry's, not off each other."""
    cuts = sorted({box for role, box in drawn if role == "via"})
    return {
        box
        for pair in combinations(cuts, 2)
        if not apart(*pair, model.rules.via_space)
        for box in pair
    }


def _culprits(
    model: RowGridModel,
    graph: Graph,
    path: Mapping[tuple[int, int], list[tuple[str, Box]]],
    metal: Mapping[str, list[Box]],
    crowded: Set[Box],
) -> list[tuple[int, int]]:
    """The path's edges behind a spacing gap in ``metal``: a landing pad or
    a wire running along the side of the net's metal, which no joining wire
    can repair; and those that draw a ``crowded`` cut. A grid edge or via
    goes before a stub, since a stub is a terminal's own reach; a thin wire
    in the gap goes last."""
    close = {
        edge
        for edge, boxes in path.items()
        if any(role == "via" and box in crowded for role, box in boxes)
    }
    found = list({e for e in close if e not in graph.stubs} or close)
    for role in _METALS:
        width = model.rules.layers[role].width
        for first, second in facing_gaps(metal[role], model.rules.layers[role].space):
            along = 1 if first[2] <= second[0] or second[2] <= first[0] else 0
            touching = set()
            thick = set()
            for edge, boxes in path.items():
                for layer, box in boxes:
                    if layer != role or not any(
                        box[0] < s[2]
                        and s[0] < box[2]
                        and box[1] < s[3]
                        and s[1] < box[3]
                        for s in (first, second)
                    ):
                        continue
                    touching.add(edge)
                    if (box[3] - box[1] if along else box[2] - box[0]) > width:
                        thick.add(edge)
            free = {e for e in thick if e not in graph.stubs} or thick
            found += free or {e for e in touching if e not in graph.stubs} or touching
    return sorted(set(found))


def _drop(graph: Graph, a: int, b: int) -> None:
    graph.edges[a] = [e for e in graph.edges[a] if e[0] != b]
    graph.edges[b] = [e for e in graph.edges[b] if e[0] != a]


def _join(
    graph: Graph,
    terminals: Sequence[Terminal],
    budget: NodeBudget,
    net: str,
    model: RowGridModel,
    own: Mapping[str, list[list[Box]]],
) -> dict[tuple[int, int], list[tuple[str, Box]]]:
    """The edges of a tree over the graph that joins every terminal, with
    the rectangles each draws.

    The first path starts from whichever access point of the first terminal
    serves it best: they all lie on one pad, but one may be a dead end. A
    terminal's nodes are alternatives, not a connected set: every other one
    is reached through a drawn path or not at all. A path that leaves a
    spacing gap in the net's metal loses the edges behind it and is searched
    again, so the tree never holds two shapes of the net closer than the
    rule without joining.
    """
    for terminal in terminals:
        if not terminal.nodes:
            raise NetFailure(
                net,
                f"no legal track node or stub reaches {terminal.label} on "
                f"{model.names[terminal.role]}",
            )
    tree: set[int] = set()
    reached = {0}
    used: dict[tuple[int, int], list[tuple[str, Box]]] = {}
    while len(reached) < len(terminals):
        targets = frozenset().union(
            *(t.nodes for i, t in enumerate(terminals) if i not in reached)
        )
        sources = tree or terminals[0].nodes
        while True:
            hit, previous, searched = _search(graph, sources, targets, budget, net)
            if hit is None:
                missing = next(t for i, t in enumerate(terminals) if i not in reached)
                raise NetFailure(
                    net,
                    f"no legal path on the grid joins {missing.label} to the rest of "
                    f"the net; the search expanded {searched} nodes",
                )
            nodes = _path(previous, hit, sources)
            path = {
                edge: edge_boxes(model, graph.points, *edge)
                for edge in zip(nodes, nodes[1:], strict=False)
            }
            drawn = [b for boxes in used.values() for b in boxes]
            drawn += [b for boxes in path.values() for b in boxes]
            metal = {
                role: [b for part in own[role] for b in part]
                + [b for r, b in drawn if r == role]
                for role in _METALS
            }
            culprits = _culprits(model, graph, path, metal, _crowded(model, drawn))
            if not culprits:
                break
            for a, b in culprits:
                _drop(graph, a, b)
        tree.update(nodes)
        used.update(path)
        reached |= {i for i, t in enumerate(terminals) if t.nodes & tree}
    return used


def _grow(
    graph: Graph,
    terminals: Sequence[Terminal],
    budget: NodeBudget,
    net: str,
    model: RowGridModel,
    own: Mapping[str, list[list[Box]]],
) -> dict[tuple[int, int], list[tuple[str, Box]]]:
    """The tree of :func:`_join`, grown again from each other terminal in
    turn while it runs into a dead end; the first failure is the error."""
    first = None
    for start in range(len(terminals)):
        # _join drops edges as it goes, so each try has its own copy.
        edges = {node: list(near) for node, near in graph.edges.items()}
        turned = [*terminals[start:], *terminals[:start]]
        trial = Graph(graph.points, edges, graph.stubs)
        try:
            return _join(trial, turned, budget, net, model, own)
        except NetFailure as failure:
            first = first or failure
    assert first is not None  # a routed net has two terminals or more
    raise first


def _check(
    model: RowGridModel,
    net: str,
    drawn: Sequence[tuple[str, Box]],
    own: Mapping[str, list[list[Box]]],
) -> None:
    """The net's metal on each layer, drawn and from the geometry, keeps the
    spacing rule wherever it does not merge, every merged shape meets the
    minimum width and area, encloses no undersized hole, and its cuts keep
    their spacing."""
    for box in sorted(_crowded(model, drawn)):
        raise NetFailure(
            net,
            f"the routed {model.names['via']} cut at {list(box)} is closer than "
            f"the {model.rules.via_space} DBU cut spacing to another of the net's",
        )
    for role in _METALS:
        layer = model.rules.layers[role]
        name = model.names[role]
        metal = [b for part in own[role] for b in part] + [
            b for r, b in drawn if r == role
        ]
        for a, b in facing_gaps(metal, layer.space):
            raise NetFailure(
                net,
                f"two routed {name} shapes at {list(a)} and {list(b)} are "
                f"closer than the {layer.space} DBU spacing without joining",
            )
        for part in components(metal):
            area = union_area(part)
            if area < layer.area:
                raise NetFailure(
                    net,
                    f"a routed {name} shape of {area} square DBU at "
                    f"{list(part[0])} is under the {layer.area} minimum area",
                )
        if defect := merged_defect(metal, layer.min_width, layer.hole_area):
            raise NetFailure(net, f"the routed {name} metal has {defect}")


def search_net(
    problem: NetProblem, graph: Graph, lead: Wire | None, budget: NodeBudget
) -> NetRoute:
    """Route one net over the supplied graph and check its drawn shapes."""
    model, own = problem.model, problem.own
    assert model.net is not None
    net = model.net
    edges = _grow(graph, problem.terminals, budget, net, model, own)
    wires, vias, boxes = draw(model, graph, edges, net, lead)
    _check(model, net, boxes, own)
    return NetRoute(list(edges), wires, vias, boxes)
