"""Route the nets of one completed complementary CMOS row on its M1/M2 grid.

:func:`route_row` takes the completed ``klt.cmos_row.geometry/1`` document
and returns ``klt.cmos_row.routing/1``: the wires and vias that join every
net's terminals inside the cell, on sky130 or gf180mcu.
:func:`routing_shapes` gives the routed rectangles as geometry shapes and
:func:`routed_layout` writes the completed row with its routing as a
``klayout.db`` layout for DRC and extraction. It is a library call: no CLI
verb and no DRC run. The handoffs are specified in
docs/design/cmos-row-contract.md; the grid and the rules are
:mod:`klayout_tools.cmos_row_grid` and :mod:`klayout_tools.cmos_row_rules`,
each net's graph is :mod:`klayout_tools.cmos_row_route_graph`, the sharing
of the row between nets is :mod:`klayout_tools.cmos_row_negotiate` and the
document and its drawing are :mod:`klayout_tools.cmos_row_routing`.

Model
-----
* **Grid.** Each net has the grid its own handoff gives: the legal M1/M2
  nodes, wire edges and via edges for that net, clear of the row's static
  conductors.
* **Negotiation.** Each net first routes alone. While any two nets' metal
  or cuts break a clearance, every net is rerouted in lexical order with
  the others' latest routes priced into its grid: nets may share while they
  search, and the price of a shared place rises until no conflict remains,
  for at most 50 rounds
  (:mod:`~klayout_tools.cmos_row_negotiate`).
* **Terminals.** A net's terminals are its distinct access boxes. One that
  no track node lies in is reached by a **stub**: one or two wires on the
  pad's own layer from a track node beside the pad to the pad's centre,
  bending where the track meets the pad's centre line. A bend costs an
  extra pitch, so the search takes a straight stub over a bent one and a
  grid wire over either. A stub is drawn as ordinary wires.
* **Own metal.** A shape of a net must either join the net's own metal on
  that layer or keep the spacing rule from it: DRC does not know nets, so
  two shapes of one net closer than the rule without touching are a notch
  or an isolation violation. The same test applies to the net's terminals
  and to the shapes the router itself draws, and two cuts of one net keep
  the cut spacing from each other.
* **Search.** The terminals of a net are joined by a tree over the grid:
  from the first terminal, repeated shortest paths reach the nearest
  terminal not yet joined; a tree that runs into a dead end is grown again
  from each other terminal. A wire costs its length and a via one pitch, so
  a detour shorter than a pitch is preferred to a via. Ties break by node
  index, so identical input gives the identical route.
* **Failure.** A missing path, a rule violation or unresolved competition
  for metal fails the route. A net with a new boundary pad can retry at
  another candidate satisfying its constraints. The node-expansion budget
  spans all placements and negotiation rounds.
* **Checked.** Every merged same-net shape on each metal, routed metal
  together with the metal the geometry drew for that net, meets the rule's
  minimum area. No route is returned while a wire, pad or cut of one net
  is within the spacing rule of another net's.
* **Boundary ports.** Optional declarations reserve named access on the
  requested edge and X. A port on existing access uses that metal directly.
  Otherwise its inward-facing metal pad is another terminal of the net.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping, Sequence, Set
from itertools import combinations
from typing import Any

from .cmos_row import PortConstraint, RowError
from .cmos_row_clearance import Box, facing_gaps, union_area
from .cmos_row_geometry import GEOMETRY
from .cmos_row_grid import RowGridModel, build_row_grid, row_grid_model
from .cmos_row_negotiate import NetFailure, NetProblem, NetRoute, negotiate
from .cmos_row_ports import Slot, port_candidates, reserve_slots
from .cmos_row_route_graph import (
    Graph,
    Terminal,
    apart,
    build_graph,
    components,
    draw,
    edge_boxes,
)
from .cmos_row_routing import (
    SCHEMA_VERSION,
    Port,
    RowRouting,
    Via,
    Wire,
    routed_layout,
    routing_shapes,
    wire_box,
    write_row_routing,
)
from .cmos_row_rules import ROW_RULE_FAMILIES

__all__ = [
    "DEFAULT_MAX_NODES",
    "SCHEMA_VERSION",
    "Port",
    "RowRouting",
    "Via",
    "Wire",
    "route_row",
    "routed_layout",
    "routing_shapes",
    "wire_box",
    "write_row_routing",
]

DEFAULT_MAX_NODES = 100_000
_METALS = ("m1", "m2")


class _Budget:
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


def _handoff(geometry: object) -> tuple[str, float, list[int], list, list]:
    """The geometry document's routing inputs, or ``invalid_geometry``."""
    access = obstacles = None
    if isinstance(geometry, Mapping):
        access, obstacles = geometry.get("access"), geometry.get("obstacles")
    if (
        not isinstance(geometry, Mapping)
        or geometry.get("schema_version") != GEOMETRY
        or not isinstance(geometry.get("pdk"), str)
        or "dbu_um" not in geometry
        or "bounds_dbu" not in geometry
        or not isinstance(access, Sequence)
        or isinstance(access, (str, bytes))
        or not isinstance(obstacles, Sequence)
        or isinstance(obstacles, (str, bytes))
    ):
        raise RowError("invalid_geometry", f"Expected a {GEOMETRY} document")
    return (
        geometry["pdk"],
        geometry["dbu_um"],
        geometry["bounds_dbu"],
        list(access),
        list(obstacles),
    )


def _own_metal(
    model: RowGridModel,
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    net: str,
) -> dict[str, list[list[Box]]]:
    """The net's metal from the geometry on each routing layer, merged."""
    return {
        role: components(
            tuple(entry["box_dbu"])
            for entry in (*access, *obstacles)
            if entry.get("layer") == model.names[role] and entry.get("net") == net
        )
        for role in _METALS
    }


def _search(
    graph: Graph,
    sources: Iterable[int],
    targets: frozenset[int],
    budget: _Budget,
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
    budget: _Budget,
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
    budget: _Budget,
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
    minimum area, and its cuts keep their spacing."""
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


def _problems(
    base: Mapping[str, Any],
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    slots: Mapping[str, Slot],
) -> dict[str, NetProblem]:
    """The graph of every net with two or more distinct terminals, in
    lexical order."""
    obstacles = list(obstacles) + [
        {"net": name, "layer": slot.port["layer"], "box_dbu": slot.pad.box}
        for name, slot in slots.items()
        if slot.wire is not None
    ]
    entries = row_grid_model(**base, obstacles=obstacles, net=None).entries
    problems = {}
    for net in sorted({entry.net for entry in entries}):
        model = row_grid_model(**base, obstacles=obstacles, net=net)
        grid = build_row_grid(**base, obstacles=obstacles, net=net)
        slot = slots.get(net)
        boundary = slot.pad if slot and slot.wire is not None else None
        graph, terminals = build_graph(model, grid, access, boundary)
        if len(terminals) > 1:
            own = _own_metal(model, access, obstacles, net)
            problems[net] = NetProblem(model, graph, terminals, own)
    return problems


def _route_nets(
    problems: Mapping[str, NetProblem], slots: Mapping[str, Slot], budget: _Budget
) -> dict[str, NetRoute]:
    def draw_net(net: str, graph: Graph) -> NetRoute:
        problem = problems[net]
        model, own = problem.model, problem.own
        edges = _grow(graph, problem.terminals, budget, net, model, own)
        slot = slots.get(net)
        wires, vias, boxes = draw(model, graph, edges, net, slot.wire if slot else None)
        _check(model, net, boxes, own)
        return NetRoute(list(edges), wires, vias, boxes)

    return negotiate(problems, draw_net)


def route_row(
    geometry: Mapping,
    *,
    ports: Sequence[str] = (),
    port_constraints: Mapping[str, PortConstraint] | None = None,
    variant: str | None = None,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> RowRouting:
    """Route every net of the completed row ``geometry`` inside its cell box.

    Pass the normalized row's ``ports`` and ``port_constraints`` to route
    and label its declared ports. Nets negotiate until no two conflict. ``variant``
    is the PDK variant the rule citations name; it defaults to the family's
    first (``sky130A``; ``gf180mcuA``). ``max_nodes`` bounds the node
    expansions of the whole route. Raise :class:`RowError` with ``invalid_geometry``,
    ``unsupported_pdk``, ``unsupported_variant``, ``invalid_limit``,
    ``invalid_port_constraint``, ``infeasible_port``, ``unroutable``, ``search_limit``
    or a grid code. No partial route is returned.
    """
    pdk, dbu_um, bounds, access, obstacles = _handoff(geometry)
    family = ROW_RULE_FAMILIES.get(pdk)
    if family is None:
        raise RowError("unsupported_pdk", f"No row routing rules for {pdk!r}")
    if type(max_nodes) is not int or max_nodes < 0:
        raise RowError("invalid_limit", "max_nodes must be a non-negative int")
    base: dict[str, Any] = dict(
        pdk=pdk,
        variant=family.variants[0] if variant is None else variant,
        dbu_um=dbu_um,
        bounds_dbu=bounds,
        access=access,
    )
    choices = port_candidates(base, obstacles, ports, port_constraints)
    budget = _Budget(max_nodes)

    while True:
        slots = reserve_slots(choices)
        problems = _problems(base, access, obstacles, slots)
        try:
            routes = _route_nets(problems, slots, budget)
            break
        except NetFailure as failure:
            slot = slots.get(failure.net)
            message = f"Net {failure.net!r}: {failure.message}"
            if slot is None or slot.wire is None:
                raise RowError("unroutable", message) from None
            # A pad can fit on a legal layer yet be cut off from the net.
            # Retry the failing port's alternatives within the original budget.
            choices[failure.net].remove(slot)
            if not choices[failure.net]:
                raise RowError("infeasible_port", message) from None
    wires = [wire for route in routes.values() for wire in route.wires]
    vias = [via for route in routes.values() for via in route.vias]
    wires.sort(key=lambda w: (w["net"], w["layer"], w["start_dbu"], w["end_dbu"]))
    vias.sort(key=lambda v: (v["net"], v["cut_box_dbu"]))
    return RowRouting(
        schema_version=SCHEMA_VERSION,
        wires=wires,
        vias=vias,
        ports=[slots[name].port for name in ports],
    )
