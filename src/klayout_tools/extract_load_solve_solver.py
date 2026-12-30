"""The DC operating point of a ``--load-solve`` network (issue #12099).

A rail is mostly long chains, which a sparse direct elimination solves with
little fill and the conjugate-gradient iteration of
:func:`~klayout_tools.ir_solver.solve_ir_drop` solves slowly: its iteration
count grows with the rail's length. So the network is factorised once
(:class:`~klayout_tools.ir_factor.FactoredNetwork`) and the whole load vector
substituted through it. A network that fills in past ``max_direct_work`` -- a
wide two-dimensional mesh -- goes to the iterative solver instead.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ._unionfind import UnionFind
from .ir_factor import EliminationBudgetError, FactoredNetwork
from .ir_solver import PAD_VOLTAGE_EPSILON, solve_ir_drop


@dataclass
class OperatingPoint:
    """``voltages`` has every solved node. ``reasons`` gives, for each other
    node, why its part of the network has none: ``no_pad``,
    ``conflicting_pad_voltage`` or ``not_converged``."""

    voltages: dict[str, float]
    reasons: dict[str, str]
    method: str
    iterations: int = 0
    residual: float | None = None


def _groups(node_ids: Sequence[str], edges: Sequence[Mapping[str, Any]]) -> Any:
    union = UnionFind(node_ids)
    for edge in edges:
        union.union(edge["from"], edge["to"])
    return union


def _references(
    node_ids: Sequence[str],
    edges: Sequence[Mapping[str, Any]],
    pads: Mapping[str, float],
) -> tuple[dict[str, float], dict[str, str]]:
    """For each node, the reference voltage of its connected part, or why that
    part cannot be solved."""
    parts = _groups(node_ids, edges)
    shorts = _groups(node_ids, [e for e in edges if e["resistance_ohm"] == 0.0])
    highest: dict[str, float] = {}
    held: dict[str, float] = {}
    conflicted: set[str] = set()
    for node, volts in pads.items():
        part = parts.find(node)
        highest[part] = max(volts, highest.get(part, volts))
        if abs(held.setdefault(shorts.find(node), volts) - volts) > PAD_VOLTAGE_EPSILON:
            conflicted.add(part)
    references: dict[str, float] = {}
    reasons: dict[str, str] = {}
    for node in node_ids:
        part = parts.find(node)
        if part in conflicted:
            reasons[node] = "conflicting_pad_voltage"
        elif part not in highest:
            reasons[node] = "no_pad"
        else:
            references[node] = highest[part]
    return references, reasons


def _direct(
    node_ids: Sequence[str],
    edges: Sequence[Mapping[str, Any]],
    pads: Mapping[str, float],
    injections: Mapping[str, float],
    references: Mapping[str, float],
    max_work: int,
) -> dict[str, float] | None:
    """The voltage of every node of ``references`` by one elimination, or
    ``None`` when it fills in past ``max_work`` or has no finite answer."""
    grounded = [node for node in pads if node in references]
    try:
        network = FactoredNetwork(
            node_ids,
            edges,
            grounded=grounded,
            keep=(),
            read=node_ids,
            max_work=max_work,
        )
    except EliminationBudgetError:
        return None
    # Solve for the deviation from each part's reference, so a millivolt of
    # droop is not resolved against the rail voltage it rides on. A pad below
    # the reference then drives its neighbours like a current source.
    shorts = _groups(node_ids, [e for e in edges if e["resistance_ohm"] == 0.0])
    held = {shorts.find(node): pads[node] - references[node] for node in grounded}
    rhs = {node: amps for node, amps in injections.items() if node in references}
    for edge in edges:
        if edge["resistance_ohm"] == 0.0 or edge["from"] not in references:
            continue
        ends = (edge["from"], edge["to"])
        for node, other in (ends, ends[::-1]):
            offset = held.get(shorts.find(other))
            if offset and shorts.find(node) not in held:
                rhs[node] = rhs.get(node, 0.0) + offset / edge["resistance_ohm"]
    deviations = network.solve(rhs)
    if deviations is None:
        return None
    voltages = {}
    for node, reference in references.items():
        offset = held.get(shorts.find(node))
        voltages[node] = reference + (deviations[node] if offset is None else offset)
    return voltages


def solve_network(
    node_ids: Sequence[str],
    edges: Sequence[Mapping[str, Any]],
    pads: Mapping[str, float],
    injections: Mapping[str, float],
    *,
    max_direct_work: int,
    max_iterations: int | None,
) -> OperatingPoint:
    """Solve the network with ``pads`` held and ``injections`` put into their
    nodes. Arguments are as for :func:`~klayout_tools.ir_solver.solve_ir_drop`."""
    references, reasons = _references(node_ids, edges, pads)
    if max_direct_work > 0:
        voltages = _direct(
            node_ids, edges, pads, injections, references, max_direct_work
        )
        if voltages is not None:
            return OperatingPoint(voltages, reasons, "direct")
    result = solve_ir_drop(
        node_ids,
        edges,
        pads=pads,
        injections=injections,
        max_iterations=max_iterations,
    )
    voltages = {}
    for node in references:
        value = result["voltages"][node]
        if value is None:
            reasons[node] = "not_converged"
        else:
            voltages[node] = value
    pinned = [c for c in result["components"] if c["pad_count"]]
    return OperatingPoint(
        voltages,
        reasons,
        "iterative",
        max((c["iterations"] for c in pinned), default=0),
        max((c["residual"] for c in pinned), default=0.0),
    )
