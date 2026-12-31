"""Write an admitted conductor mesh directly for large terminal sets."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from ._time_budget import checked
from ._unionfind import UnionFind
from .extract_base import _MIN_PARASITIC_R_OHM

if TYPE_CHECKING:
    from .extract_network_mapping import TerminalMapping
    from .extract_resistance_graph import ResistanceGraph

# Below this size the public pair measurements and the compact Kron network
# are useful. This crossover acts only after the user's size caps admit a net.
MESH_MIN_TERMINALS = 128


def large_terminal_set(count: int) -> bool:
    return count >= MESH_MIN_TERMINALS


@dataclass
class MeshCandidate:
    """Hold the admitted geometry for mapping when the card terminals are known."""

    graph: ResistanceGraph | None = None
    enabled: bool = True

    def retain(self, graph: ResistanceGraph) -> bool:
        if (
            self.enabled
            and graph.status == "ok"
            and large_terminal_set(len(graph.terminals))
        ):
            self.graph = graph
            return True
        return False


@dataclass(frozen=True)
class NetworkResistor:
    """One resistor between terminal indices or retained internal nodes."""

    terminal_a: int
    terminal_b: int
    resistance_ohm: float


@dataclass(frozen=True)
class ResistorNetwork:
    """A resistor plan with one representative per coincident terminal group.

    A mesh numbers internal nodes consecutively after all graph terminals.
    A Kron reduction contains only terminals.
    """

    resistors: tuple[NetworkResistor, ...]
    dropped_conductances: int
    coincident: tuple[tuple[int, ...], ...] = ()
    model: Literal["reduced", "mesh"] = "reduced"
    internal_node_count: int = 0


def _connected_faces(
    graph: ResistanceGraph,
    components: UnionFind,
    mapping: TerminalMapping,
    detail: dict[str, Any],
) -> tuple[str | None, TerminalMapping]:
    """Choose the terminal-bearing component. Only a lone device face with
    another connected face on the same card may be left out (#10576)."""
    groups: dict[str, list[int]] = defaultdict(list)
    for i, (_, node) in enumerate(graph.terminals):
        groups[components.find(node)].append(i)
    component = max(groups, key=lambda root: len(groups[root]))
    if len(groups) == 1:
        return component, mapping
    connected = set(groups.pop(component))
    spare_faces = {
        i
        for group in mapping.device_groups
        if not connected.isdisjoint(group)
        for i in group
        if graph.terminals[i][0].startswith("device@")
    }
    isolated = []
    for group in groups.values():
        if len(connected) < 2 or len(group) != 1 or group[0] not in spare_faces:
            detail.update(
                check="connected_ports",
                graph_ports=[
                    graph.terminals[min(connected)][0],
                    graph.terminals[group[0]][0],
                ],
            )
            return None, mapping
        isolated.extend(group)
    return component, replace(mapping, isolated_faces=tuple(sorted(isolated)))


def mesh_network(
    graph: ResistanceGraph, mapping: TerminalMapping, detail: dict[str, Any]
) -> tuple[ResistorNetwork | None, TerminalMapping, str | None]:
    """Quotient by ideal edges and mapped card shorts, then copy each branch.

    Check connectivity *before* applying card shorts: a device must not
    bridge disconnected conductors. Components with no ports draw no DC
    current. Copying every remaining edge preserves KCL at every retained
    node, including parallel paths, for arbitrary terminal currents.
    """
    if len(mapping.device_groups) + len(mapping.pin_indices) < 2:
        detail.update(
            check="distinct_endpoints",
            endpoint_count=len(mapping.device_groups) + len(mapping.pin_indices),
        )
        return None, mapping, "terminal_mismatch"
    components, shorts = UnionFind(), UnionFind()
    for edge in checked(graph.edges):
        components.union(edge.a, edge.b)
        if edge.resistance_ohm == 0:
            shorts.union(edge.a, edge.b)
    port_nodes = [node for _, node in graph.terminals]
    component, mapping = _connected_faces(graph, components, mapping, detail)
    if component is None:
        return None, mapping, "pair_resistance_unavailable"
    for group in mapping.connected_groups:
        for i in group[1:]:
            shorts.union(port_nodes[group[0]], port_nodes[i])

    holders: dict[str, list[int]] = defaultdict(list)
    for port in (*mapping.graph_indices, *mapping.pin_indices):
        holders[shorts.find(port_nodes[port])].append(port)
    pins = set(mapping.pin_indices)
    for held in holders.values():
        if len(pins.intersection(held)) > 1:
            detail.update(
                check="distinct_pins", graph_ports=[graph.terminals[i][0] for i in held]
            )
            return None, mapping, "coincident_labels"
    network, reason = _mesh_resistors(
        graph, components, component, shorts, holders, detail
    )
    return network, mapping, reason


def _mesh_resistors(
    graph: ResistanceGraph,
    components: UnionFind,
    component: str,
    shorts: UnionFind,
    holders: dict[str, list[int]],
    detail: dict[str, Any],
) -> tuple[ResistorNetwork | None, str | None]:
    nodes = {root: held[0] for root, held in holders.items()}
    internal = 0
    for vertex in checked(graph.nodes):
        root = shorts.find(vertex.id)
        if components.find(vertex.id) == component and root not in nodes:
            nodes[root] = len(graph.terminals) + internal
            internal += 1
    resistors = []
    for edge in checked(graph.edges):
        a, b = nodes.get(shorts.find(edge.a)), nodes.get(shorts.find(edge.b))
        if a is None or b is None or a == b:
            continue
        ohm = edge.resistance_ohm
        if not math.isfinite(ohm) or ohm < _MIN_PARASITIC_R_OHM:
            # Clamping this branch would change the graph being simulated.
            detail.update(
                check="writable_resistance",
                graph_nodes=[edge.a, edge.b],
                resistance_ohm=ohm if math.isfinite(ohm) else str(ohm),
                minimum_ohm=_MIN_PARASITIC_R_OHM,
            )
            return None, "singular_system"
        resistors.append(NetworkResistor(a, b, ohm))
    coincident = tuple(tuple(group) for group in holders.values() if len(group) > 1)
    return ResistorNetwork(tuple(resistors), 0, coincident, "mesh", internal), None
