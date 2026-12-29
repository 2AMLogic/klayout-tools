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
each net's graph is :mod:`klayout_tools.cmos_row_route_graph` and the
document and its drawing are :mod:`klayout_tools.cmos_row_routing`.

Model
-----
* **Grid.** Nets route one at a time, each on the grid its own handoff
  gives: the legal M1/M2 nodes, wire edges and via edges for that net, with
  every wire, pad and cut already drawn for another net fed back as an
  obstacle. The first order is lexical; a net that order cannot route goes
  to the front and the row routes again, until an order routes every net or
  the orders repeat.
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
  and to the shapes the router itself draws.
* **Search.** The terminals of a net are joined by a tree over the grid:
  from the first terminal, repeated shortest paths reach the nearest
  terminal not yet joined. A wire costs its length and a via one pitch, so
  a detour shorter than a pitch is preferred to a via. Ties break by node
  index, so identical input gives the identical route.
* **Failure.** A net is ``unroutable`` when a terminal has no node and no
  legal stub, when the search over the whole grid joins no path to a
  terminal, or when a shape it drew breaks the spacing or minimum-area
  rule against its own net. The message names the net and the terminal.
  ``max_nodes`` bounds the node expansions of the whole route; a search
  that runs past it is ``search_limit``. No partial route is returned.
* **Checked.** Every merged same-net shape on each metal, routed metal
  together with the metal the geometry drew for that net, meets the rule's
  minimum area. Spacing to other nets and via legality hold by
  construction: each wire and via was checked against the union of the
  other nets' metal, and adjacent tracks clear each other by the pitch.
* **Not done here.** Boundary ports and off-grid port jogs (#11301), via
  arrays, and any routing outside the cell box.
"""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .cmos_row import RowError
from .cmos_row_clearance import Box, facing_gaps, union_area
from .cmos_row_geometry import GEOMETRY
from .cmos_row_grid import RowGridModel, build_row_grid, row_grid_model
from .cmos_row_route_graph import (
    EdgeKey,
    Graph,
    History,
    Terminal,
    build_graph,
    components,
    draw,
    edge_boxes,
    edge_key,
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


class _Failure(Exception):
    """A net the current net order could not route, with the evidence and
    the edges the nets before it drew."""

    def __init__(
        self, net: str, message: str, used: dict[str, list[EdgeKey]] | None = None
    ):
        super().__init__(message)
        self.net = net
        self.message = message
        self.used = used or {}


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


def _path(previous: Mapping[int, int], hit: int, tree: set[int]) -> list[int]:
    """The nodes of a found path from ``hit`` back to the tree."""
    nodes = [hit]
    while nodes[-1] not in tree:
        nodes.append(previous[nodes[-1]])
    return nodes


def _culprits(
    model: RowGridModel,
    graph: Graph,
    path: Mapping[tuple[int, int], list[tuple[str, Box]]],
    metal: Mapping[str, list[Box]],
) -> list[tuple[int, int]]:
    """The path's edges behind a spacing gap in ``metal``: a landing pad or
    a wire running along the side of the net's metal, which no joining wire
    can repair. A grid edge or via goes before a stub, since a stub is a
    terminal's own reach; a thin wire in the gap goes last."""
    found: list[tuple[int, int]] = []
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

    One access point of the first terminal seeds the tree. A terminal's
    nodes are alternatives, not a connected set: each is reached through a
    drawn path or not at all. A path that leaves a spacing gap in the net's
    metal loses the edges behind it and is searched again, so the tree
    never holds two shapes of the net closer than the rule without
    joining.
    """
    for terminal in terminals:
        if not terminal.nodes:
            raise _Failure(
                net,
                f"no legal track node or stub reaches {terminal.label} on "
                f"{model.names[terminal.role]}",
            )
    tree = {min(terminals[0].nodes)}
    reached = {0}
    used: dict[tuple[int, int], list[tuple[str, Box]]] = {}
    while len(reached) < len(terminals):
        targets = frozenset().union(
            *(t.nodes for i, t in enumerate(terminals) if i not in reached)
        )
        while True:
            hit, previous, searched = _search(graph, tree, targets, budget, net)
            if hit is None:
                missing = next(t for i, t in enumerate(terminals) if i not in reached)
                raise _Failure(
                    net,
                    f"no legal path on the grid joins {missing.label} to the rest of "
                    f"the net; the search expanded {searched} nodes",
                )
            nodes = _path(previous, hit, tree)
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
            culprits = _culprits(model, graph, path, metal)
            if not culprits:
                break
            for a, b in culprits:
                _drop(graph, a, b)
        tree.update(nodes)
        used.update(path)
        reached |= {i for i, t in enumerate(terminals) if t.nodes & tree}
    return used


def _check(
    model: RowGridModel,
    net: str,
    drawn: Sequence[tuple[str, Box]],
    own: Mapping[str, list[list[Box]]],
) -> None:
    """The net's metal on each layer, drawn and from the geometry, keeps the
    spacing rule wherever it does not merge, and every merged shape meets
    the minimum area."""
    for role in _METALS:
        layer = model.rules.layers[role]
        name = model.names[role]
        metal = [b for part in own[role] for b in part] + [
            b for r, b in drawn if r == role
        ]
        for a, b in facing_gaps(metal, layer.space):
            raise _Failure(
                net,
                f"two routed {name} shapes at {list(a)} and {list(b)} are "
                f"closer than the {layer.space} DBU spacing without joining",
            )
        for part in components(metal):
            area = union_area(part)
            if area < layer.area:
                raise _Failure(
                    net,
                    f"a routed {name} shape of {area} square DBU at "
                    f"{list(part[0])} is under the {layer.area} minimum area",
                )


def _route(
    base: Mapping[str, Any],
    obstacles: Sequence[Mapping],
    access: Sequence[Mapping],
    order: Sequence[str],
    budget: _Budget,
    history: History,
) -> tuple[list[Wire], list[Via]]:
    """Route every net in ``order``, each on a grid that blocks the metal the
    nets before it drew and prices its own edges by ``history``."""
    wires: list[Wire] = []
    vias: list[Via] = []
    drawn: list[dict] = []
    used: dict[str, list[EdgeKey]] = {}
    for net in order:
        claimed = [*obstacles, *drawn]
        model = row_grid_model(**base, obstacles=claimed, net=net)
        grid = build_row_grid(**base, obstacles=claimed, net=net)
        graph, terminals = build_graph(model, grid, access, history)
        if len(terminals) < 2:
            continue
        own = _own_metal(model, access, obstacles, net)
        try:
            edges = _join(graph, terminals, budget, net, model, own)
        except _Failure as failure:
            failure.used = used
            raise
        used[net] = sorted(edge_key(graph.points, a, b) for a, b in edges)
        net_wires, net_vias, boxes = draw(model, graph, edges, net)
        _check(model, net, boxes, own)
        wires += net_wires
        vias += net_vias
        drawn += [
            {"layer": model.names[role], "box_dbu": list(box), "net": net}
            for role, box in boxes
        ]
    wires.sort(key=lambda w: (w["net"], w["layer"], w["start_dbu"], w["end_dbu"]))
    vias.sort(key=lambda v: (v["net"], v["cut_box_dbu"]))
    return wires, vias


def route_row(
    geometry: Mapping,
    *,
    variant: str | None = None,
    max_nodes: int = DEFAULT_MAX_NODES,
) -> RowRouting:
    """Route every net of the completed row ``geometry`` inside its cell box.

    Nets route in lexical order. A net that order cannot route goes to the
    front and the row routes again, until an order routes every net or the
    orders repeat; the last failure is the error. ``variant`` is the PDK
    variant the rule citations name; it defaults to the family's first
    (``sky130A``; ``gf180mcuA``). ``max_nodes`` bounds the node expansions
    of the whole route. Raise :class:`RowError` with ``invalid_geometry``,
    ``unsupported_pdk``, ``unsupported_variant``, ``invalid_limit``,
    ``unroutable``, ``search_limit`` or a grid code; no partial route is
    returned.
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
    nets = sorted(
        {
            entry.net
            for entry in row_grid_model(**base, obstacles=obstacles, net=None).entries
        }
    )
    budget = _Budget(max_nodes)
    history: History = {}
    order = nets
    attempts = 0
    for _ in range(3 * len(nets) + 1):
        attempts += 1
        try:
            wires, vias = _route(base, obstacles, access, order, budget, history)
        except _Failure as failure:
            last = f"net {failure.net!r}: {failure.message}"
            if failure.net == order[0]:
                raise RowError(
                    "unroutable", f"Net {failure.net!r}: {failure.message}"
                ) from None
            for net, keys in failure.used.items():
                for key in keys:
                    history[(net, key)] = history.get((net, key), 0) + 1
            order = [failure.net, *(n for n in order if n != failure.net)]
            continue
        return RowRouting(
            schema_version=SCHEMA_VERSION, wires=wires, vias=vias, ports=[]
        )
    raise RowError(
        "unroutable",
        f"No net order routed every net within {attempts} attempts; the last "
        f"failure was {last}",
    )
