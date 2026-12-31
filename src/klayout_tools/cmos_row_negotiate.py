"""Negotiated congestion between the nets of one CMOS row.

Each net routes as a tree over its own graph, which keeps clear of the row's
static conductors only, so two nets may draw metal that conflicts.
:func:`negotiate` routes every net alone and then, while any two routes
conflict, reroutes every net with the others' metal priced into its graph
(PathFinder negotiated congestion). :mod:`klayout_tools.cmos_row_router`
supplies the graphs and draws each net's tree.

* **Conflict.** An edge conflicts with another net when a rectangle it draws
  does not clear that net's metal, drawn or from the geometry, or its cuts.
  The test is the grid's own,
  :class:`~klayout_tools.cmos_row_clearance.RowClearance`.
* **Price.** An edge of weight ``w`` costs
  ``w * (1 + h(a) + h(b)) * (4 + (round + 3) * c)``. ``c`` is the number of
  other nets the edge conflicts with, and ``h(p)`` counts the conflicting
  edges that have ended at the point ``p`` in the rounds before. ``h`` is
  shared by all nets and only grows, so a contested place gets dearer until a
  net that has another way takes it.
* **Order and bound.** Nets reroute in the given order, each against the
  others' latest routes, for at most :data:`MAX_ROUNDS` rounds after the
  first. Prices are integers and nothing is random.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .cmos_row_clearance import Box, Obstacle, RowClearance
from .cmos_row_grid import RowGridModel
from .cmos_row_route_graph import Graph, Point, Terminal, edge_boxes
from .cmos_row_routing import Via, Wire

#: Rounds of rerouting after every net has routed alone.
MAX_ROUNDS = 50


class NetFailure(Exception):
    """A net that cannot be routed, with the evidence."""

    def __init__(self, net: str, message: str, *, rivals: Sequence[str] = ()):
        super().__init__(message)
        self.net = net
        self.message = message
        self.rivals = rivals


@dataclass(frozen=True)
class NetProblem:
    """One net to route. ``graph`` is never changed; ``own`` is the net's
    metal from the geometry on each routing layer."""

    model: RowGridModel
    graph: Graph
    terminals: Sequence[Terminal]
    own: Mapping[str, list[list[Box]]]


@dataclass(frozen=True)
class NetRoute:
    """One net's tree: the graph edges it uses and what they draw."""

    edges: list[tuple[int, int]]
    wires: list[Wire]
    vias: list[Via]
    boxes: list[tuple[str, Box]]


def _claims(
    problems: Mapping[str, NetProblem], routes: Mapping[str, NetRoute], net: str
) -> dict[str, RowClearance]:
    """Per other routed net, the clearance ``net`` must keep from its metal."""
    claims = {}
    for other, route in routes.items():
        if other == net:
            continue
        shapes = [
            (role, box)
            for role, parts in problems[other].own.items()
            for part in parts
            for box in part
        ]
        claims[other] = RowClearance(
            problems[net].model.rules,
            [Obstacle(role, box, other) for role, box in (*shapes, *route.boxes)],
            net,
        )
    return claims


def _clears(claim: RowClearance, role: str, box: Box) -> bool:
    if role == "via":
        return claim.cut_clear(box)
    return claim.metals[role].clears(box, min(box[2] - box[0], box[3] - box[1]))


def _rivals(
    problem: NetProblem, claims: Mapping[str, RowClearance], a: int, b: int
) -> list[str]:
    """The other nets whose claim the edge from ``a`` to ``b`` does not clear."""
    boxes = edge_boxes(problem.model, problem.graph.points, a, b)
    return [
        other
        for other, claim in claims.items()
        if not all(_clears(claim, role, box) for role, box in boxes)
    ]


def _priced(
    problem: NetProblem,
    claims: Mapping[str, RowClearance],
    history: Mapping[Point, int],
    round_: int,
) -> Graph:
    """A copy of the net's graph with its edges priced by congestion."""
    points = problem.graph.points
    crowd: dict[tuple[int, int], int] = {}
    edges: dict[int, list[tuple[int, int]]] = {}
    for a, near in problem.graph.edges.items():
        edges[a] = []
        for b, weight in near:
            key = (min(a, b), max(a, b))
            if key not in crowd:
                crowd[key] = len(_rivals(problem, claims, *key)) if claims else 0
            past = 1 + history.get(points[a], 0) + history.get(points[b], 0)
            edges[a].append((b, weight * past * (4 + (round_ + 3) * crowd[key])))
    return Graph(points, edges, problem.graph.stubs)


def _conflicts(
    problems: Mapping[str, NetProblem], routes: Mapping[str, NetRoute]
) -> list[tuple[str, tuple[int, int], list[str]]]:
    """Every used edge that conflicts: its net, itself and the other nets."""
    found = []
    for net, route in routes.items():
        claims = _claims(problems, routes, net)
        for a, b in route.edges:
            rivals = _rivals(problems[net], claims, a, b)
            if rivals:
                found.append((net, (a, b), rivals))
    return found


def negotiate(
    problems: Mapping[str, NetProblem],
    draw_net: Callable[[str, Graph], NetRoute],
) -> dict[str, NetRoute]:
    """Routes for every net of ``problems`` with no conflict between them.

    ``draw_net`` routes one net over a priced copy of its graph and raises
    :class:`NetFailure` where it cannot. In the first round every net routes
    alone and that failure is final. Later, a net whose prices leave it no
    legal tree keeps its last route. Raise :class:`NetFailure` for a net that
    cannot route alone, or that still conflicts after :data:`MAX_ROUNDS`
    rounds.
    """
    routes: dict[str, NetRoute] = {}
    history: Counter[Point] = Counter()
    for round_ in range(MAX_ROUNDS + 1):
        for net, problem in problems.items():
            claims = _claims(problems, routes, net) if round_ else {}
            graph = _priced(problem, claims, history, round_)
            try:
                routes[net] = draw_net(net, graph)
            except NetFailure:
                if not round_:
                    raise
        conflicts = _conflicts(problems, routes)
        if not conflicts:
            return routes
        for net, edge, _ in conflicts:
            history.update(problems[net].graph.points[end] for end in edge)
    net, (a, b), rivals = conflicts[0]
    (role, *start), (_, *end) = (problems[net].graph.points[i] for i in (a, b))
    raise NetFailure(
        net,
        f"its route still conflicts with net {rivals[0]!r} after {MAX_ROUNDS} "
        f"rounds of negotiation, on the {problems[net].model.names[role]} edge "
        f"from {start} to {end}",
        rivals=rivals,
    )
