"""The ``on_resistance`` report block (issue #12011): port resistance, where
its dissipation falls, and the largest load on a cut, a routing layer and a
channel.

The network is solved once, for 1 A. ``R`` is then ``sum(I_e^2 r_e)`` over
its elements, so each element group's share of ``R`` is its dissipation per
squared ampere, and every load scales linearly to the stated port current.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ._time_budget import checked
from .extract_on_resistance_devices import Refusal
from .extract_on_resistance_network import OnResistanceNetwork, base_role
from .extract_on_resistance_solve import SingularNetworkError, solve_port_pair

if TYPE_CHECKING:
    from .extract_on_resistance import OnResistanceRequest
    from .extract_resistance_graph import GraphNode

#: Largest accepted ``|sum of contributions - R| / R``.
BALANCE_TOLERANCE = 1e-6
#: Largest accepted node current mismatch as a fraction of the injected ampere.
CURRENT_TOLERANCE = 1e-6


def _model() -> dict[str, Any]:
    return {
        "channel": "ohm_um_over_width",
        "diffusion": "ideal",
        "gate_poly": "poly_sheet",
        "unselected_channels": "open",
        "current_density_basis": "conductor_width",
    }


def _block(request: OnResistanceRequest) -> dict[str, Any]:
    """Every key of the block, as it reads when nothing was measured."""
    return {
        "status": "unsupported",
        "current_a": request.current_a,
        "resistance_ohm": None,
        "voltage_v": None,
        "contributions_ohm": None,
        "ports": [{"name": p.name, "net": p.net} for p in request.ports],
        "model": _model(),
        "channels": [],
        "open_channels": None,
        "conductors": [],
        "cuts": [],
        "unresolved_loads": [],
        "balance": None,
        "network": None,
        "diagnostics": [],
    }


def unsupported_report(
    request: OnResistanceRequest, diagnostics: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    return {**_block(request), "diagnostics": list(diagnostics)}


def _um(x: float, y: float, dbu: float) -> list[float]:
    return [round(x * dbu, 6), round(y * dbu, 6)]


def _interface(
    a: GraphNode, b: GraphNode, ohm: float, sheet: float
) -> tuple[float, float, float]:
    """``(width, x, y)`` in dbu of the cross section an in-plane edge stands
    for: the side two mesh pieces share, or the side of a piece a port meets."""
    if a.bbox is not None and b.bbox is not None:
        x0, x1 = max(a.bbox[0], b.bbox[0]), min(a.bbox[2], b.bbox[2])
        y0, y1 = max(a.bbox[1], b.bbox[1]), min(a.bbox[3], b.bbox[3])
        return max(x1 - x0, y1 - y0), (x0 + x1) / 2, (y0 + y1) / 2
    box = a.bbox if a.bbox is not None else b.bbox
    assert box is not None
    width, height = box[2] - box[0], box[3] - box[1]
    squares = ohm / sheet  # half a piece: length / (2 * contact width)
    vertical = abs(squares - width / (2 * height)) <= abs(
        squares - height / (2 * width)
    )
    across = height if vertical else width
    return across, (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _cut_centre(
    lower: Sequence[GraphNode], upper: Sequence[GraphNode]
) -> tuple[float, float]:
    """The centre of the overlap of the mesh pieces a cut joins, in dbu."""
    boxes = []
    for pieces in (lower, upper):
        sides = list(zip(*(p.bbox for p in pieces if p.bbox is not None), strict=True))
        boxes.append((min(sides[0]), min(sides[1]), max(sides[2]), max(sides[3])))
    x = max(boxes[0][0], boxes[1][0]) + min(boxes[0][2], boxes[1][2])
    y = max(boxes[0][1], boxes[1][1]) + min(boxes[0][3], boxes[1][3])
    return x / 2, y / 2


def _level(role: str) -> tuple[int, str]:
    """Stack order of a conductor role."""
    if role.startswith("metal") and role[5:].isdecimal():
        return 2 + int(role[5:]), role
    return (0 if role in ("nfet_sd", "pfet_sd") else 1), role


class _Loads:
    """Dissipation and peak loads of the mesh edges, for 1 A."""

    def __init__(self, network: OnResistanceNetwork, dbu: float) -> None:
        self.network = network
        self.dbu = dbu
        self.nodes = {node.id: node for node in network.graph.nodes}
        #: The mesh pieces each port node sits on.
        self.under: dict[str, list[GraphNode]] = {}
        for edge in network.graph.edges:
            if edge.kind == "in_plane":
                a, b = self.nodes[edge.a], self.nodes[edge.b]
                for port, piece in ((a, b), (b, a)):
                    if port.kind == "port":
                        self.under.setdefault(port.id, []).append(piece)
        self.cuts: dict[tuple[str, str], dict[str, Any]] = {}
        self.ideal_cuts: set[tuple[str, str]] = set()
        self.layers: dict[str, dict[str, Any]] = {}

    def role(self, node: GraphNode) -> str:
        role = node.role if node.role else self.under[node.id][0].role
        assert role is not None
        return base_role(role)

    def cut(self, a: str, b: str, ohm: float, current: float | None) -> None:
        pair = (self.role(self.nodes[a]), self.role(self.nodes[b]))
        if pair not in self.network.cut_types:
            pair = (pair[1], pair[0])
            a, b = b, a
        kind = self.network.cut_types[pair]
        entry = self.cuts.setdefault(
            pair,
            {
                "cut": kind.name,
                "lower": pair[0],
                "upper": pair[1],
                "ohm_per_cut": kind.ohm_per_cut,
                "source": kind.source,
                "count": 0,
                "resistance_ohm": 0.0,
                "peak_current_a": None,
                "peak_at_um": None,
            },
        )
        # An edge stands for more than one cut only where a merged cut shape
        # held several cut areas.
        cuts = max(1, round(kind.ohm_per_cut / ohm)) if ohm else 1
        entry["count"] += cuts
        if current is None:  # an ideal cut: its load is not determined
            self.ideal_cuts.add(pair)
            entry["peak_current_a"] = entry["peak_at_um"] = None
            return
        entry["resistance_ohm"] += current * current * ohm
        load = abs(current) / cuts
        if pair not in self.ideal_cuts and (
            entry["peak_current_a"] is None or load > entry["peak_current_a"]
        ):
            entry["peak_current_a"] = load
            centre = _cut_centre(self.under[a], self.under[b])
            entry["peak_at_um"] = _um(*centre, self.dbu)

    def conductor(self, a: str, b: str, ohm: float, current: float | None) -> None:
        if current is None:  # held at one potential
            return
        node_a, node_b = self.nodes[a], self.nodes[b]
        role = self.role(node_a)
        sheet = self.network.sheet_ohm_sq[role]
        entry = self.layers.setdefault(
            role,
            {
                "layer": role,
                "sheet_res_ohm_sq": sheet,
                "resistance_ohm": 0.0,
                "peak_current_density_a_per_um": 0.0,
                "peak_width_um": None,
                "peak_current_a": None,
                "peak_at_um": None,
            },
        )
        entry["resistance_ohm"] += current * current * ohm
        width, x, y = _interface(node_a, node_b, ohm, sheet)
        density = abs(current) / (width * self.dbu)
        if density > entry["peak_current_density_a_per_um"]:
            entry["peak_current_density_a_per_um"] = density
            entry["peak_width_um"] = round(width * self.dbu, 6)
            entry["peak_current_a"] = abs(current)
            entry["peak_at_um"] = _um(x, y, self.dbu)


def _scaled(entry: dict[str, Any], current_a: float) -> dict[str, Any]:
    """``entry`` with its 1 A peaks scaled to ``current_a``."""
    for key in ("peak_current_a", "peak_current_density_a_per_um"):
        if entry.get(key) is not None:
            entry[key] *= current_a
    return entry


def _finite(value: Any) -> bool:
    """Whether every number in ``value`` can be written as JSON."""
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(map(_finite, value.values()))
    if isinstance(value, list):
        return all(map(_finite, value))
    return True


def _refusal(
    network: OnResistanceNetwork,
    code: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> Refusal:
    """A :class:`Refusal` that keeps the network's own diagnostics."""
    refusal = Refusal(code, message, detail)
    refusal.diagnostics += network.diagnostics
    return refusal


def _channel_entries(
    request: OnResistanceRequest,
    network: OnResistanceNetwork,
    currents: Sequence[float | None],
) -> list[dict[str, Any]]:
    entries = []
    for model in request.channels:
        mine = [
            (channel, abs(current or 0.0))
            for channel, current in zip(network.channels, currents, strict=True)
            if channel.device_class == model.device_class
        ]
        role = network.class_roles[model.device_class]
        contact = next(
            (cut for (lower, _), cut in network.cut_types.items() if lower == role),
            None,
        )
        # A requested class may have no finger between the port nets.
        worst = max(mine, key=lambda item: item[1] / item[0].width_um, default=None)
        entries.append(
            _scaled(
                {
                    "class": model.device_class,
                    "ohm_um": model.ohm_um,
                    "contact_ohm_per_cut": contact.ohm_per_cut if contact else None,
                    "contact_source": contact.source if contact else None,
                    "count": len(mine),
                    "total_width_um": math.fsum(c.width_um for c, _ in mine),
                    "resistance_ohm": math.fsum(i * i * c.ohm for c, i in mine),
                    "peak_current_a": max((i for _, i in mine), default=None),
                    "peak_current_density_a_per_um": None
                    if worst is None
                    else worst[1] / worst[0].width_um,
                    "peak_at_um": None if worst is None else list(worst[0].at_um),
                },
                request.current_a,
            )
        )
    return entries


def _unresolved(cuts: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """The loads this model does not determine."""
    out = [
        {
            "element": "diffusion",
            "reason": "ideal (0 ohm/sq): no current density is solved in it",
        },
        {
            "element": "conductor_under_ports_and_cuts",
            "reason": "held at one potential: crowding inside a footprint is "
            "not solved",
        },
    ]
    out += [
        {
            "element": cut["cut"],
            "reason": "declared ideal (0 ohm): no load per cut"
            if cut["ohm_per_cut"] == 0
            else "positive resistance treated as ideal by the mesh: no peak load",
        }
        for cut in cuts
        if cut["peak_current_a"] is None
    ]
    return out


def on_resistance_text(block: dict[str, Any] | None) -> str:
    """Text-mode lines for ``on_resistance``, empty without a request."""
    from .cli._stdout_encoding import escaped

    if block is None:
        return ""
    names = " -> ".join(escaped(port["name"]) for port in block["ports"])
    value = block["resistance_ohm"]
    result = block["status"] if value is None else f"R={value} ohm"
    lines = [f"on_resistance: {names}  {result}  I={block['current_a']} A"]
    if value is not None:
        parts = block["contributions_ohm"].items()
        lines.append("  " + "  ".join(f"{name}={ohm} ohm" for name, ohm in parts))
    lines += [
        f"  {escaped(d['code'])}: {escaped(d['message'])}" for d in block["diagnostics"]
    ]
    return "".join(f"{line}\n" for line in lines)


def report_solution(
    request: OnResistanceRequest, network: OnResistanceNetwork, dbu: float
) -> dict[str, Any]:
    """Solve ``network`` and render the block; :class:`Refusal` if it has no
    solution between the two ports or a numerical check fails."""
    mesh = network.graph.edges
    edges = [(e.a, e.b, e.resistance_ohm) for e in mesh]
    edges += [(*channel.nodes, channel.ohm) for channel in network.channels]
    node_ids = [node.id for node in network.graph.nodes]
    try:
        solution = solve_port_pair(node_ids, edges, network.source, network.sink)
    except SingularNetworkError:
        raise Refusal(
            "singular_system", "the resistor network has no finite solution"
        ) from None
    if solution is None:
        source, sink = (port.name for port in request.ports)
        raise _refusal(
            network,
            "ports_disconnected",
            f"no conducting path joins ports {source!r} and {sink!r}",
        )
    ohm = solution.resistance_ohm
    if not (math.isfinite(ohm) and ohm > 0):
        raise _refusal(
            network,
            "non_finite_result",
            "the port resistance is not a positive finite number",
        )

    loads = _Loads(network, dbu)
    currents = solution.edge_current_a
    for edge, current in checked(zip(mesh, currents[: len(mesh)], strict=True)):
        kind = loads.cut if edge.kind == "via" else loads.conductor
        kind(edge.a, edge.b, edge.resistance_ohm, current)
    current_a = request.current_a
    channels = _channel_entries(request, network, currents[len(mesh) :])
    layers = [
        _scaled(loads.layers[role], current_a)
        for role in sorted(loads.layers, key=_level)
    ]
    cuts = [
        _scaled(loads.cuts[pair], current_a)
        for pair in sorted(loads.cuts, key=lambda p: (_level(p[0]), _level(p[1])))
    ]

    parts = {
        name: math.fsum(entry["resistance_ohm"] for entry in entries)
        for name, entries in (
            ("channels", channels),
            ("conductors", layers),
            ("cuts", cuts),
        )
    }
    total = math.fsum(parts.values())
    error = abs(total - ohm) / ohm
    if not error <= BALANCE_TOLERANCE:
        raise _refusal(
            network,
            "dissipation_balance_failed",
            "element dissipation does not add up to the port resistance; the "
            "solve is not accurate enough to report",
            {"relative_error": error if math.isfinite(error) else None},
        )
    if solution.max_current_imbalance_a > CURRENT_TOLERANCE:
        raise _refusal(
            network,
            "current_balance_failed",
            "branch currents do not balance at an electrical node",
            {"max_residual_per_amp": solution.max_current_imbalance_a},
        )
    block = {
        **_block(request),
        "status": "ok",
        "resistance_ohm": ohm,
        "voltage_v": ohm * current_a,
        "contributions_ohm": parts,
        "ports": network.ports,
        "channels": channels,
        "open_channels": network.open_channels,
        "conductors": layers,
        "cuts": cuts,
        "unresolved_loads": _unresolved(cuts),
        "balance": {
            "contribution_sum_ohm": total,
            "relative_error": error,
            "tolerance": BALANCE_TOLERANCE,
        },
        "network": {"nodes": len(node_ids), "edges": len(edges), "excitations": 1},
        "diagnostics": network.diagnostics,
    }
    if not _finite(block):
        raise _refusal(
            network,
            "non_finite_result",
            "a reported value overflows at this current or these coefficients",
        )
    return block
