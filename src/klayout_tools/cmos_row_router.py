"""Route the nets of one completed complementary CMOS row on its M1/M2 grid.

:func:`route_row` takes the completed ``klt.cmos_row.geometry/1`` document
and returns ``klt.cmos_row.routing/1``: the wires and vias that join every
net's terminals inside the cell, on sky130 or gf180mcu.
:func:`routing_shapes` gives the routed rectangles as geometry shapes and
:func:`routed_layout` writes the completed row with its routing as a
``klayout.db`` layout for DRC and extraction. It is a library call that runs
no DRC; ``klt gen cmos_row`` is the command that reaches it. The handoffs are
specified in docs/design/cmos-row-contract.md; the grid and the rules are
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
  pad's own layer from a track node beside the pad to its nearest legal
  centre, bending where the track meets that centre line. A bend costs an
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
  for metal fails a placement. A pad on the failing net or blocking another
  net can retry at another candidate satisfying its constraints. The
  node-expansion budget spans all placements, probes and negotiation rounds.
* **Checked.** Every merged same-net shape on each metal, routed metal and
  port pads together with the metal the geometry drew for that net, meets the
  rule's minimum width and area and encloses no hole under the minimum hole
  area. No route is returned while a wire, pad or cut of one net is within
  the spacing rule of another net's.
* **Boundary ports.** Optional declarations reserve named access on the
  requested edge and X. A port on existing access uses that metal directly.
  Otherwise its inward-facing metal pad is another terminal of the net.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .cmos_row import PortConstraint, RowError
from .cmos_row_clearance import Box
from .cmos_row_geometry import GEOMETRY
from .cmos_row_grid import RowGridModel, build_row_grid, row_grid_model
from .cmos_row_negotiate import NetFailure, NetProblem, NetRoute, negotiate
from .cmos_row_ports import Slot, port_candidates, reserve_slots
from .cmos_row_route_graph import Graph, build_graph, components
from .cmos_row_route_search import NodeBudget, search_net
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


def _placed_obstacles(
    obstacles: Sequence[Mapping], slots: Mapping[str, Slot]
) -> list[Mapping]:
    return list(obstacles) + [
        {"net": name, "layer": slot.port["layer"], "box_dbu": slot.pad.box}
        for name, slot in slots.items()
        if slot.wire is not None
    ]


def _problem(
    base: Mapping[str, Any],
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    net: str,
    slot: Slot | None,
) -> NetProblem:
    model = row_grid_model(**base, obstacles=obstacles, net=net)
    grid = build_row_grid(**base, obstacles=obstacles, net=net)
    boundary = slot.pad if slot and slot.wire is not None else None
    graph, terminals = build_graph(model, grid, access, boundary)
    return NetProblem(
        model, graph, terminals, _own_metal(model, access, obstacles, net)
    )


def _problems(
    base: Mapping[str, Any],
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    slots: Mapping[str, Slot],
) -> dict[str, NetProblem]:
    """The graph of every net with two or more distinct terminals, in lexical order."""
    obstacles = _placed_obstacles(obstacles, slots)
    entries = row_grid_model(**base, obstacles=obstacles, net=None).entries
    problems = {}
    for net in sorted({entry.net for entry in entries}):
        problem = _problem(base, access, obstacles, net, slots.get(net))
        if len(problem.terminals) > 1:
            problems[net] = problem
    return problems


def _route_nets(
    problems: Mapping[str, NetProblem], slots: Mapping[str, Slot], budget: NodeBudget
) -> dict[str, NetRoute]:
    def draw_net(net: str, graph: Graph) -> NetRoute:
        slot = slots.get(net)
        return search_net(problems[net], graph, slot.wire if slot else None, budget)

    return negotiate(problems, draw_net)


def _blocking_ports(
    base: Mapping[str, Any],
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    net: str,
    pads: Mapping[str, Slot],
    budget: NodeBudget,
) -> list[str]:
    """Find foreign pads that obstruct a route feasible before their placement."""
    foreign = {name: slot for name, slot in pads.items() if name != net}
    if not foreign:
        return []
    own = pads.get(net)
    relaxed = _placed_obstacles(obstacles, {net: own} if own else {})
    problem = _problem(base, access, relaxed, net, own)
    try:
        route = search_net(problem, problem.graph, own.wire if own else None, budget)
    except NetFailure:
        return []

    blockers = []
    for name, slot in foreign.items():
        placed = _placed_obstacles(relaxed, {name: slot})
        model = row_grid_model(**base, obstacles=placed, net=net)
        if any(
            not model.blocking.metals[role].clears(
                box, min(box[2] - box[0], box[3] - box[1])
            )
            for role, box in route.boxes
            if role in _METALS
        ):
            blockers.append(name)
    return blockers


def _route_with_ports(
    base: Mapping[str, Any],
    access: Sequence[Mapping],
    obstacles: Sequence[Mapping],
    choices: dict[str, list[Slot]],
    budget: NodeBudget,
) -> tuple[dict[str, Slot], dict[str, NetRoute]]:
    while True:
        slots = reserve_slots(choices)
        problems = _problems(base, access, obstacles, slots)
        try:
            return slots, _route_nets(problems, slots, budget)
        except NetFailure as failure:
            pads = {name: slot for name, slot in slots.items() if slot.wire is not None}
            implicated = [
                name for name in (failure.net, *failure.rivals) if name in pads
            ]
            if not failure.rivals:
                implicated = (
                    _blocking_ports(base, access, obstacles, failure.net, pads, budget)
                    + implicated
                )
            # If several pads are implicated, try one that can still move first.
            port = min(
                implicated, key=lambda name: len(choices[name]) == 1, default=None
            )
            if port is None:
                raise RowError(
                    "unroutable", f"Net {failure.net!r}: {failure.message}"
                ) from None
            choices[port].remove(slots[port])
            if not choices[port]:
                raise RowError(
                    "infeasible_port",
                    f"Port {port!r} exhausted its access candidates while routing "
                    f"net {failure.net!r}: {failure.message}",
                ) from None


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
    slots, routes = _route_with_ports(
        base, access, obstacles, choices, NodeBudget(max_nodes)
    )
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
