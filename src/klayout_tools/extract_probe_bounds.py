"""Resistance bounds for a finite electrode on a rectangular sheet mesh.

A probe on a single mesh still has discretisation error. Constraining the
sheet voltage field gives a lower resistance bound for each terminal pair.
Constraining the current field gives an upper bound. The
physical tolerance must hold at both ends. Only the square-pad check uses
these auxiliary networks.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from math import inf
from typing import TYPE_CHECKING, Any, Literal

from ._time_budget import checked
from .extract_resistance_graph import (
    MAX_GRAPH_EDGES,
    MAX_GRAPH_NODES,
    GraphEdge,
    GraphNode,
    ResistanceGraph,
    _too_large,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .extract_resistance_graph import RoleInput


POINT_TOLERANCE = 0.30


def _voltage_mesh(
    graph: ResistanceGraph, roles: Sequence[RoleInput], caps: Mapping[str, int]
) -> ResistanceGraph:
    """Linear voltages on two right triangles per cell restrict the sheet's
    voltage field. At fixed terminal voltages its minimum power is therefore
    at least the physical power (higher conductance, lower resistance).

    Each triangle contributes along its two perpendicular legs. A rectangle
    of width w and height h gives h/(2 w Rs) along each horizontal side and
    w/(2 h Rs) along each vertical side. The diagonal carries no current.
    """
    sheet = {role.name: role.sheet_res_ohm for role in roles}
    nodes = {node.id: node for node in graph.nodes if node.kind == "port"}
    corners: dict[str, tuple[str, ...]] = {}
    conductance: dict[tuple[str, str], float] = defaultdict(float)
    for piece in checked(graph.nodes):
        if piece.bbox is None:
            continue
        x, y, right, top = piece.bbox
        assert piece.role is not None
        rs = sheet[piece.role]
        assert rs is not None  # the cell-centred graph already solved this role
        vertices = corners[piece.id] = tuple(
            f"{piece.role}@{i},{j}"
            for i, j in ((x, y), (right, y), (x, top), (right, top))
        )
        for vertex in vertices:
            nodes.setdefault(vertex, GraphNode(vertex, "vertex", piece.role))
        rx = 2 * rs * (right - x) / (top - y)
        ry = 2 * rs * (top - y) / (right - x)
        bl, br, tl, tr = vertices
        for start, end, resistance in (
            (bl, br, rx),
            (tl, tr, rx),
            (bl, tl, ry),
            (br, tr, ry),
        ):
            conductance[start, end] += 1 / resistance if resistance else inf

    edges = [
        GraphEdge(start, end, 1 / g, "in_plane")
        for (start, end), g in conductance.items()
    ]
    # The builder orders pieces before ports on every attachment edge. Clamp
    # each contacted cell's four corners. For an edge electrode this enlarges
    # the electrode, which can only lower the resistance further.
    ties: set[tuple[str, str]] = set()
    for edge in checked(graph.edges):
        if edge.kind == "via":
            edges.append(edge)
        elif edge.b not in corners:
            ties.update((v, edge.b) for v in corners[edge.a])
    edges.extend(GraphEdge(v, port, 0.0, "in_plane") for v, port in sorted(ties))

    max_nodes = caps.get("max_nodes", MAX_GRAPH_NODES)
    max_edges = caps.get("max_edges", MAX_GRAPH_EDGES)
    if len(nodes) > max_nodes or len(edges) > max_edges:
        return _too_large(
            "the voltage mesh for the point probe exceeds the graph cap",
            {
                "nodes": len(nodes),
                "edges": len(edges),
                "max_nodes": max_nodes,
                "max_edges": max_edges,
            },
        )
    return ResistanceGraph(
        "ok", tuple(nodes.values()), tuple(edges), graph.terminals, graph.diagnostics
    )


def _current_mesh(graph: ResistanceGraph) -> ResistanceGraph:
    """Upper bound from feasible unit-current flows on the cell-centred graph.

    Interpolate the normal current linearly between opposite faces of each
    cell. Kirchhoff balance gives zero divergence outside the electrodes,
    and the half-cell resistors charge the trapezoidal upper sum for its
    squared magnitude. An area electrode can absorb current at its boundary.

    A line electrode inside the sheet already joins the cells on its two
    sides. Omit their direct mesh edge so its face current is counted once.
    Where several contact edges feed one cell, their sum squared is at most
    their count times the sum of squares, even if they share a face.
    """
    ports = {node.id for node in graph.nodes if node.kind == "port"}
    contacts: dict[str, list[str]] = defaultdict(list)
    for edge in checked(graph.edges):
        if edge.b in ports and edge.kind == "in_plane" and edge.resistance_ohm > 0:
            contacts[edge.a].append(edge.b)
    if not contacts:
        return graph

    edges = []
    for edge in checked(graph.edges):
        attached = contacts.get(edge.a, ())
        if edge.b in attached:
            edges.append(
                replace(edge, resistance_ohm=edge.resistance_ohm * len(attached))
            )
        elif not any(port in attached for port in contacts.get(edge.b, ())):
            edges.append(edge)
    return replace(graph, edges=tuple(edges))


def probe_mesh(
    graph: ResistanceGraph,
    roles: Sequence[RoleInput],
    caps: Mapping[str, int] | None,
    bound: Literal["upper", "lower"],
) -> ResistanceGraph:
    """Build the auxiliary network for one end of the resistance interval."""
    if graph.status != "ok" or any(
        d.code == "spreading_mesh_reduced" for d in graph.diagnostics
    ):
        return graph
    if bound == "upper":
        return _current_mesh(graph)
    return _voltage_mesh(graph, roles, caps or {})


def probe_pair_reason(graph: Mapping[str, Any], probe: Mapping[str, Any]) -> str | None:
    """Check every pair against one end of the physical resistance interval."""
    terminals = graph["terminals"]
    if terminals != probe["terminals"]:
        return "terminal_mismatch"
    for i, j in checked(combinations(range(len(terminals)), 2)):
        point = graph["pair_resistance_ohm"][i][j]
        reference = probe["pair_resistance_ohm"][i][j]
        if point is None and reference is None:
            # Reduction decides whether the open path is to an isolated face.
            continue
        if (
            point is None
            or reference is None
            or not (0 <= point < inf and 0 <= reference < inf)
        ):
            return "pair_resistance_unavailable"
        minimum = (1 - POINT_TOLERANCE) * reference
        maximum = (1 + POINT_TOLERANCE) * reference
        if not minimum <= point <= maximum:
            return "point_label_spreading"
    return None
