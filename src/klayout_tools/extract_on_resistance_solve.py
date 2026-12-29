"""One-excitation solve of a two-port resistor network (issue #12011).

Geometry-free: the input is node ids and ``(node, node, ohm)`` edges. One
ampere is injected at ``source`` with ``sink`` held at 0 V, on one
factorisation (:class:`klayout_tools.ir_factor.FactoredNetwork`), so the cost
of a two-port request does not depend on how many devices or contacts the
network holds. The port resistance is the source voltage, and every edge
current follows from the node voltages.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from ._time_budget import checked
from ._unionfind import UnionFind
from .ir_factor import FactoredNetwork


class SingularNetworkError(Exception):
    """The network between the two ports has no finite solution."""


@dataclass(frozen=True)
class PortPairSolution:
    """``resistance_ohm`` between the ports, and in edge order the current
    each edge carries from its first to its second node for 1 A into the
    source. ``None`` marks a ``0.0`` ohm edge, whose current node voltages do
    not determine; an edge outside the ports' component carries ``0.0``."""

    resistance_ohm: float
    edge_current_a: list[float | None]
    max_current_imbalance_a: float


def solve_port_pair(
    node_ids: Sequence[str],
    edges: Sequence[tuple[str, str, float]],
    source: str,
    sink: str,
) -> PortPairSolution | None:
    """The solution between ``source`` and ``sink``, or ``None`` when no
    conducting path joins them."""
    index = {node: i for i, node in enumerate(node_ids)}
    joined = UnionFind(range(len(index)))
    # Kirchhoff's current law applies to the whole equipotential node.
    # Its individual mesh pieces exchange unknown currents over ideal edges.
    for a, b, ohm in checked(edges):
        if ohm == 0:
            joined.union(index[a], index[b])
    electrical_node = {node: joined.find(i) for node, i in index.items()}
    for a, b, _ohm in checked(edges):
        joined.union(index[a], index[b])
    root = joined.find(index[source])
    if joined.find(index[sink]) != root:
        return None
    inside = [node for node in node_ids if joined.find(index[node]) == root]
    members = set(inside)
    network = FactoredNetwork(
        inside,
        [
            {"id": str(i), "from": a, "to": b, "resistance_ohm": ohm}
            for i, (a, b, ohm) in enumerate(edges)
            if a in members
        ],
        grounded=[sink],
        keep=[source],
        read=inside,
    )
    volts = network.transfer(source, inside)
    if volts is None:
        raise SingularNetworkError
    voltage = dict(zip(inside, volts, strict=True))
    residual = [0.0] * len(index)
    residual[electrical_node[source]] -= 1.0
    residual[electrical_node[sink]] += 1.0
    currents: list[float | None] = []
    for a, b, ohm in checked(edges):
        if ohm == 0.0:
            currents.append(None)
            continue
        current = (voltage[a] - voltage[b]) / ohm if a in members else 0.0
        if not math.isfinite(current):
            raise SingularNetworkError
        residual[electrical_node[a]] += current
        residual[electrical_node[b]] -= current
        currents.append(current)
    return PortPairSolution(voltage[source], currents, max(map(abs, residual)))
