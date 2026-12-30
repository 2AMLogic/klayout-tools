"""The ``--load-solve`` report: the boundary conditions of the one DC solve and
what comes out of it (issue #12099).

Sign convention: every current is the current **into the net**. A load that
draws from a supply rail is negative and one that returns current to a ground
rail is positive; a port's current is what the port itself delivers, so the
port and load currents of a solved network sum to zero.

A terminal without a voltage carries ``null`` and a status saying why. It is
never reported as ``0.0`` and never left out.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ._unionfind import UnionFind
from .extract_load_solve_solver import OperatingPoint, solve_network

if TYPE_CHECKING:
    from .extract_load_solve import LoadCase
    from .extract_load_solve_network import LoadNetwork
    from .extract_resistance_graph import ResistanceGraph

#: Why a part of the network has no voltages -> the status of its entries.
_STATUS_OF_REASON = {
    "no_pad": "no_path_to_port",
    "not_converged": "not_converged",
    "conflicting_pad_voltage": "conflicting_port_voltage",
}


def _diagnostic(code: str, message: str, **detail: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "detail": detail}


def _status(
    name: str, network: LoadNetwork, point: OperatingPoint | None
) -> tuple[str, float | None]:
    """``(status, voltage)`` of one declared name."""
    if name in network.unattached:
        return "unattached", None
    if point is None:
        return "not_solved", None
    node = network.node_of[name]
    if node in point.voltages:
        return "ok", point.voltages[node]
    return _STATUS_OF_REASON[point.reasons[node]], None


def _electrode_currents(
    graph: ResistanceGraph,
    voltages: dict[str, float],
    injections: dict[str, float],
    nodes: Sequence[str],
) -> dict[str, tuple[str, float]]:
    """For each of the port ``nodes``, the electrode it is on (the nodes joined
    to it by 0 ohm) and the current the pads deliver into that electrode: what
    leaves it through its resistors, less what the loads inject there."""
    electrodes = UnionFind(node.id for node in graph.nodes)
    for edge in graph.edges:
        if edge.resistance_ohm == 0.0:
            electrodes.union(edge.a, edge.b)
    wanted = {electrodes.find(node) for node in nodes}
    current = dict.fromkeys(wanted, 0.0)
    for node, amps in injections.items():
        root = electrodes.find(node)
        if root in wanted:
            current[root] -= amps
    for edge in graph.edges:
        if edge.resistance_ohm == 0.0 or edge.a not in voltages:
            continue
        a, b = electrodes.find(edge.a), electrodes.find(edge.b)
        if a == b or (a not in wanted and b not in wanted):
            continue
        amps = (voltages[edge.a] - voltages[edge.b]) / edge.resistance_ohm
        if a in wanted:
            current[a] += amps
        if b in wanted:
            current[b] -= amps
    return {node: (electrodes.find(node), current[electrodes.find(node)])
            for node in nodes}  # fmt: skip


def _solve(
    case: LoadCase, network: LoadNetwork
) -> tuple[OperatingPoint, dict[str, float]]:
    """The operating point and the current injected at each graph node."""
    node_of = network.node_of
    injections: dict[str, float] = {}
    for load, amps in zip(case.loads, case.load_currents_a, strict=True):
        if load.name in node_of:
            node = node_of[load.name]
            injections[node] = injections.get(node, 0.0) + amps
    pads: dict[str, float] = {}
    edges = [
        {"id": f"e{i}", "from": e.a, "to": e.b, "resistance_ohm": e.resistance_ohm}
        for i, e in enumerate(network.graph.edges)
    ]
    for index, (port, volts) in enumerate(
        zip(case.ports, case.port_voltages_v, strict=True)
    ):
        node = node_of[port.name]
        if pads.setdefault(node, volts) != volts:
            # Two ports on one node at two voltages: give the second its own
            # node, shorted on, so the solver sees the contradiction.
            extra = f"conflict:{index}"
            edges.append(
                {"id": extra, "from": node, "to": extra, "resistance_ohm": 0.0}
            )
            pads[extra] = volts
    node_ids = [n.id for n in network.graph.nodes]
    node_ids += [node for node in pads if node.startswith("conflict:")]
    point = solve_network(
        node_ids,
        edges,
        pads,
        injections,
        max_direct_work=case.limits.max_direct_work,
        max_iterations=case.limits.max_iterations,
    )
    return point, injections


def _refusal(case: LoadCase, network: LoadNetwork) -> list[dict[str, Any]] | None:
    """Why nothing can be solved, or ``None``. A port that reaches no metal
    refuses the run: every voltage would rest on a boundary the caller did not
    ask for."""
    if network.graph.status != "ok":
        return []
    missing = [port.name for port in case.ports if port.name in network.unattached]
    if not missing:
        return None
    return [
        _diagnostic(
            "reference_port_unattached",
            f"reference port(s) {', '.join(missing)} reach no conductor of net "
            f"{case.net!r}; nothing is solved",
            ports=missing,
        )
    ]


def _overall(statuses: set[str]) -> str:
    if "not_converged" in statuses:
        return "not_converged"
    if "conflicting_port_voltage" in statuses:
        return "unsupported"
    return "ok" if statuses <= {"ok"} else "incomplete"


def _solve_diagnostics(statuses: dict[str, list[str]]) -> list[dict[str, Any]]:
    """One diagnostic per way the solve left loads without a voltage."""
    messages = {
        "no_path_to_port": "have no conducting path to any reference port, so "
        "they have no voltage",
        "not_converged": "are on a part of the net whose solve did not converge "
        "(limits.max_iterations caps it)",
        "conflicting_port_voltage": "are on a part of the net where reference "
        "ports at different voltages are shorted together",
    }
    return [
        _diagnostic(
            status,
            f"{len(names)} load(s) {messages[status]}",
            count=len(names),
            names=names[:20],
        )
        for status, names in statuses.items()
        if status in messages
    ]


def _load_entries(
    case: LoadCase, network: LoadNetwork, point: OperatingPoint | None
) -> list[dict[str, Any]]:
    entries = []
    for load, amps in zip(case.loads, case.load_currents_a, strict=True):
        status, volts = _status(load.name, network, point)
        entries.append(
            {
                "name": load.name,
                "current_into_net_a": amps,
                "voltage_v": volts,
                "status": status,
            }
        )
    return entries


def _port_entries(
    case: LoadCase,
    network: LoadNetwork,
    point: OperatingPoint | None,
    injections: dict[str, float],
) -> tuple[list[dict[str, Any]], float]:
    """The ``ports[]`` entries and the current all ports deliver together."""
    currents: dict[str, tuple[str, float]] = {}
    held: list[str] = []
    if point is not None:
        held = [network.node_of[port.name] for port in case.ports]
        currents = _electrode_currents(network.graph, point.voltages, injections, held)
    sharing = Counter(currents[node][0] for node in held)
    entries = []
    delivered: dict[str, float] = {}
    for port, volts in zip(case.ports, case.port_voltages_v, strict=True):
        status, _ = _status(port.name, network, point)
        amps = None
        if status == "ok":
            electrode, total = currents[network.node_of[port.name]]
            delivered[electrode] = total
            # Ports on one electrode have no defined share of its current.
            amps = total if sharing[electrode] == 1 else None
        entries.append(
            {
                "name": port.name,
                "voltage_v": volts,
                "current_into_net_a": amps,
                "status": status,
            }
        )
    return entries, sum(delivered.values(), 0.0)


def solve_report(case: LoadCase, network: LoadNetwork) -> dict[str, Any]:
    """The ``load_solve`` block for ``case`` on ``network``."""
    refusal = _refusal(case, network)
    point, injections = (None, {}) if refusal is not None else _solve(case, network)
    loads = _load_entries(case, network, point)
    ports, port_a = _port_entries(case, network, point, injections)

    by_status: dict[str, list[str]] = {}
    for entry in loads:
        by_status.setdefault(entry["status"], []).append(entry["name"])
    status, conservation, solver = "unsupported", None, None
    if point is not None:
        status = _overall(set(by_status) | {port["status"] for port in ports})
        solved = [t["current_into_net_a"] for t in loads if t["status"] == "ok"]
        unsolved = [t["current_into_net_a"] for t in loads if t["status"] != "ok"]
        terminal_a = sum(solved, 0.0)
        conservation = {
            "terminal_current_into_net_a": terminal_a,
            "port_current_into_net_a": port_a,
            "residual_a": terminal_a + port_a,
            "unsolved_current_into_net_a": sum(unsolved, 0.0),
        }
        solver = {
            "method": point.method,
            "iterations": point.iterations,
            "residual": point.residual,
        }
    return {
        "status": status,
        "net": case.net,
        "ports": ports,
        "terminals": loads,
        "conservation": conservation,
        "solver": solver,
        "nodes": len(network.graph.nodes),
        "edges": len(network.graph.edges),
        "diagnostics": [
            *network.diagnostics,
            *(refusal or []),
            *_solve_diagnostics(by_status),
        ],
    }
