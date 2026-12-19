"""Static DC IR-drop solve and ``ir_drop_map`` assembly for ``klt power``.

Split out of :mod:`klayout_tools.power` unchanged (issue #8171) to respect the
file-size and complexity ratchets; the numerics live in ``ir_solver``.
"""

from __future__ import annotations

from typing import Any

from ._power_em_sections import island_section_densities
from .ir_solver import solve_ir_drop, worst_deviation


def _nearest_node(
    net_nodes: list[tuple[int, dict[str, Any]]], x_um: float, y_um: float
) -> tuple[int, dict[str, Any]] | None:
    """``(island_index, node)`` of the node nearest ``(x_um, y_um)`` among
    one net's whole extracted geometry, or ``None`` when the net has no nodes
    at all. Ties resolve to the first node in extraction order, so a given
    layout+spec always attaches a pad/instance to the same node.

    This is the same "snap to the nearest existing node" approximation
    ``_nearest_endpoint`` already uses for via taps (see this module's
    docstring and ``docs/cli/power.md``'s "Scope and limitations"): a pad or
    an instance is wired to the closest *extracted* node, not spliced into a
    rail at its exact position."""
    best: tuple[int, dict[str, Any]] | None = None
    best_dist: float | None = None
    for island_index, node in net_nodes:
        dist = (node["x_um"] - x_um) ** 2 + (node["y_um"] - y_um) ** 2
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best = (island_index, node)
    return best


#: Tolerance, in um, for the unsolved-island containment test in
#: ``_unsolved_island_at`` -- a pad/instance coordinate that lands exactly on
#: an island extent's boundary (as a spec author's rounded coordinate often
#: does) must still be recognised as belonging to it.
_UNSOLVED_EXTENT_EPSILON_UM = 1e-6


def _unsolved_island_at(
    by_net: dict[str, dict[str, Any]],
    net_extents: dict[str, dict[str, tuple[float, float, float, float]]],
    net_name: str,
    x_um: float,
    y_um: float,
) -> tuple[str, str] | None:
    """``(island_id, unsolved_reason)`` when ``(x_um, y_um)`` falls within
    an *unsolved* island's own drawn extent on this net -- checked before
    the nearest-node search so a pad/instance that geometrically sits on an
    island with no resistor model (issue #2171's refuse path) is recognised
    as belonging there, rather than silently snapping to the nearest node on
    a different, electrically unrelated island of the same net (issue
    #2190)."""
    extents = net_extents.get(net_name, {})
    for island in by_net.get(net_name, {}).get("islands", []):
        if island["unsolved_reason"] is None:
            continue
        extent = extents.get(island["island_id"])
        if extent is None:
            continue
        x0, y0, x1, y1 = extent
        if (
            x0 - _UNSOLVED_EXTENT_EPSILON_UM <= x_um <= x1 + _UNSOLVED_EXTENT_EPSILON_UM
            and y0 - _UNSOLVED_EXTENT_EPSILON_UM
            <= y_um
            <= y1 + _UNSOLVED_EXTENT_EPSILON_UM
        ):
            return island["island_id"], island["unsolved_reason"]
    return None


def _attach_pad(
    pad: dict[str, Any],
    by_net: dict[str, dict[str, Any]],
    net_extents: dict[str, dict[str, tuple[float, float, float, float]]],
    nodes_by_net: dict[str, list[tuple[int, dict[str, Any]]]],
    pad_voltages: dict[tuple[str, int], dict[str, float]],
    pad_counts: dict[tuple[str, int], int],
    warnings: list[str],
) -> dict[str, Any]:
    """One ``ir_drop_map.pads[]`` entry: where ``pad`` actually landed, and
    (as a side effect) its voltage boundary condition recorded against the
    right island -- unless it geometrically sits on an *unsolved* island
    (issue #2190), in which case it is reported but not attached anywhere."""
    report = dict(pad)
    unsolved = _unsolved_island_at(
        by_net, net_extents, pad["net"], pad["x_um"], pad["y_um"]
    )
    if unsolved is not None:
        island_id, reason = unsolved
        report["island_id"] = island_id
        report["node_id"] = None
        warnings.append(
            f"pad {pad['name']!r} on net {pad['net']!r} sits on unsolved "
            f"island {island_id!r} ({reason}) -- no voltage boundary "
            "condition applied there"
        )
        return report
    target = _nearest_node(nodes_by_net.get(pad["net"], []), pad["x_um"], pad["y_um"])
    if target is None:
        report["island_id"] = None
        report["node_id"] = None
        warnings.append(
            f"pad {pad['name']!r} on net {pad['net']!r} has no extracted "
            "geometry on that net to attach to -- skipped"
        )
        return report
    island_index, node = target
    key = (pad["net"], island_index)
    island_id = by_net[pad["net"]]["islands"][island_index]["island_id"]
    report["island_id"] = island_id
    report["node_id"] = node["id"]
    existing = pad_voltages.setdefault(key, {})
    existing[node["id"]] = pad["voltage_v"]
    pad_counts[key] = pad_counts.get(key, 0) + 1
    return report


def _inject_current(
    net_name: str,
    instance: dict[str, Any],
    current_a: float,
    by_net: dict[str, dict[str, Any]],
    net_extents: dict[str, dict[str, tuple[float, float, float, float]]],
    nodes_by_net: dict[str, list[tuple[int, dict[str, Any]]]],
    injections: dict[tuple[str, int], dict[str, float]],
    instance_counts: dict[tuple[str, int], int],
    warnings: list[str],
) -> float:
    """Attach ``instance``'s ``current_a`` injection to ``net_name`` and
    return the portion of it that could not be attached because it
    geometrically sits on an *unsolved* island (issue #2190) -- ``0.0``
    normally, added by the caller into ``unsolved_current_a`` rather than
    silently reattached to a different, electrically unrelated island."""
    unsolved = _unsolved_island_at(
        by_net, net_extents, net_name, instance["x_um"], instance["y_um"]
    )
    if unsolved is not None:
        island_id, reason = unsolved
        warnings.append(
            f"current_model instance {instance['name']!r} sits on net "
            f"{net_name!r} island {island_id!r}, which is unsolved "
            f"({reason}) -- its {abs(current_a) * 1e3:g} mA is counted "
            "in unsolved_current_a, not attached to any other island's node"
        )
        return abs(current_a)
    target = _nearest_node(
        nodes_by_net.get(net_name, []), instance["x_um"], instance["y_um"]
    )
    if target is None:
        warnings.append(
            f"current_model instance {instance['name']!r} has no extracted "
            f"{net_name!r} geometry to attach to -- its {abs(current_a) * 1e3:g} "
            "mA is not modelled on that net"
        )
        return 0.0
    island_index, node = target
    key = (net_name, island_index)
    bucket = injections.setdefault(key, {})
    bucket[node["id"]] = bucket.get(node["id"], 0.0) + current_a
    instance_counts[key] = instance_counts.get(key, 0) + 1
    return 0.0


def _inject_instances(
    instances: list[dict[str, Any]] | None,
    by_net: dict[str, dict[str, Any]],
    net_extents: dict[str, dict[str, tuple[float, float, float, float]]],
    nodes_by_net: dict[str, list[tuple[int, dict[str, Any]]]],
    injections: dict[tuple[str, int], dict[str, float]],
    instance_counts: dict[tuple[str, int], int],
    warnings: list[str],
) -> float:
    """Attach every current-model instance to its supply (and ground) net
    and return the current that landed on unsolved islands instead."""
    unsolved_current_a = 0.0
    for instance in instances or []:
        # An instance *draws* current off its supply net (a negative
        # injection) and *returns* the same current to its ground net (a
        # positive injection) -- the sign convention `ir_solver` documents.
        legs = [(instance["supply_net"], -instance["current_a"])]
        if instance["ground_net"] is not None:
            legs.append((instance["ground_net"], instance["current_a"]))
        for net_name, current_a in legs:
            unsolved_current_a += _inject_current(
                net_name,
                instance,
                current_a,
                by_net,
                net_extents,
                nodes_by_net,
                injections,
                instance_counts,
                warnings,
            )
    return unsolved_current_a


def _solve_island(
    key: tuple[str, int],
    island: dict[str, Any],
    pad_voltages: dict[tuple[str, int], dict[str, float]],
    injections: dict[tuple[str, int], dict[str, float]],
    pad_counts: dict[tuple[str, int], int],
    instance_counts: dict[tuple[str, int], int],
    quiet_no_pad_islands: list[str],
    warnings: list[str],
) -> tuple[dict[str, Any], float, float, dict[str, Any] | None, float]:
    """Solve one island for its DC operating point: its
    ``ir_drop_map.nets[].islands[]`` entry, injected current, current stranded
    on unsolved components, and worst-node candidate (+ its raw droop, V)."""
    island_pads = pad_voltages.get(key, {})
    island_injections = injections.get(key, {})
    island_current = sum(abs(v) for v in island_injections.values())

    solution = solve_ir_drop(
        [node["id"] for node in island["nodes"]],
        island["edges"],
        pads=island_pads,
        injections=island_injections,
    )

    solved_components = [c for c in solution["components"] if c["solved"]]
    unsolved_components = [c for c in solution["components"] if not c["solved"]]
    solved_nodes = sum(c["node_count"] for c in solved_components)
    unsolved_nodes = sum(c["node_count"] for c in unsolved_components)

    island_worst_id, island_worst_droop = worst_deviation(
        solution["deviations"], [node["id"] for node in island["nodes"]]
    )

    reason = unsolved_components[0]["reason"] if unsolved_components else None
    stranded = 0.0
    if unsolved_components:
        stranded = sum(abs(c["injected_current_a"]) for c in unsolved_components)
        if stranded or reason != "no_pad":
            # Worth naming individually: either the current model
            # puts real current somewhere with no return path to a
            # pad, or the solver itself did not converge.
            warnings.append(
                f"island {island['island_id']!r}: {unsolved_nodes} of "
                f"{len(island['nodes'])} node(s) not solved ({reason})"
                + (
                    f" -- {stranded * 1e3:g} mA of the current model "
                    "lands there with no pad to source it"
                    if stranded
                    else ""
                )
            )
        else:
            quiet_no_pad_islands.append(island["island_id"])

    pooled = island_section_densities(island, solution["edge_currents"])
    island_report = {
        "island_id": island["island_id"],
        "solved": bool(solved_components),
        "unsolved_reason": reason,
        "pad_count": pad_counts.get(key, 0),
        "instance_count": instance_counts.get(key, 0),
        "current_a": round(float(sum(abs(v) for v in island_injections.values())), 12),
        "reference_voltage_v": (
            solved_components[0]["reference_voltage_v"] if solved_components else None
        ),
        "pad_current_a": (
            round(float(sum(c["pad_current_a"] for c in solved_components)), 12)
            if solved_components
            else None
        ),
        "solved_node_count": solved_nodes,
        "unsolved_node_count": unsolved_nodes,
        "worst_case_droop_mv": (
            round(island_worst_droop * 1e3, 9) if island_worst_id is not None else None
        ),
        "worst_case_node_id": island_worst_id,
        "iterations": max((c["iterations"] for c in solution["components"]), default=0),
        "residual": max((c["residual"] for c in solution["components"]), default=0.0),
        "nodes": [
            {
                "id": node["id"],
                "voltage_v": _round_or_none(solution["voltages"][node["id"]], 9),
                "droop_mv": _round_or_none(
                    _abs_or_none(solution["deviations"][node["id"]]), 9, 1e3
                ),
                # What the current model + pad snapping actually
                # attached here (signed: negative = drawn off this
                # net). Reported so a reader can reconstruct the exact
                # network that was solved -- see
                # tests/test_power_ir_cross_check.py, which rebuilds
                # it for ngspice from this field.
                "injected_current_a": round(
                    float(island_injections.get(node["id"], 0.0)), 12
                ),
                "pad_voltage_v": island_pads.get(node["id"]),
            }
            for node in island["nodes"]
        ],
        "edges": [
            {
                "id": edge["id"],
                "current_a": _round_or_none(solution["edge_currents"][edge["id"]], 12),
                # #2345: per-row density, no verdict (see
                # `_edge_current_density`). #6525: the pooled drawn-
                # section density beside it (null when not pooled).
                "current_density_a_per_um": _edge_current_density(
                    edge, solution["edge_currents"][edge["id"]]
                ),
                "cross_section_density_a_per_um": pooled.get(edge["id"]),
            }
            for edge in island["edges"]
        ],
    }

    worst: dict[str, Any] | None = None
    if island_worst_id is not None:
        node = next(n for n in island["nodes"] if n["id"] == island_worst_id)
        worst = {
            "net": key[0],
            "island_id": island["island_id"],
            "node_id": island_worst_id,
            "layer": node["layer"],
            "x_um": node["x_um"],
            "y_um": node["y_um"],
            "voltage_v": _round_or_none(solution["voltages"][island_worst_id], 9),
            "droop_mv": round(island_worst_droop * 1e3, 9),
        }
    return island_report, island_current, stranded, worst, island_worst_droop


def _solve_ir_drop(
    networks: list[dict[str, Any]],
    pads: list[dict[str, Any]],
    instances: list[dict[str, Any]] | None,
    net_extents: dict[str, dict[str, tuple[float, float, float, float]]],
    warnings: list[str],
) -> dict[str, Any]:
    """Solve every extracted island for its DC operating point and build the
    ``ir_drop_map`` response block. See ``docs/cli/power.md`` for the shape
    and :mod:`klayout_tools.ir_solver` for the numerics."""
    by_net = {entry["net"]: entry for entry in networks}
    nodes_by_net: dict[str, list[tuple[int, dict[str, Any]]]] = {
        net_name: [
            (island_index, node)
            for island_index, island in enumerate(entry["islands"])
            for node in island["nodes"]
        ]
        for net_name, entry in by_net.items()
    }

    # (net, island_index) -> {node_id: value}
    pad_voltages: dict[tuple[str, int], dict[str, float]] = {}
    injections: dict[tuple[str, int], dict[str, float]] = {}
    pad_counts: dict[tuple[str, int], int] = {}
    instance_counts: dict[tuple[str, int], int] = {}
    pad_reports = [
        _attach_pad(
            pad, by_net, net_extents, nodes_by_net, pad_voltages, pad_counts, warnings
        )
        for pad in pads
    ]

    unsolved_current_a = _inject_instances(
        instances,
        by_net,
        net_extents,
        nodes_by_net,
        injections,
        instance_counts,
        warnings,
    )

    net_reports: list[dict[str, Any]] = []
    overall_worst: dict[str, Any] | None = None
    overall_worst_droop = 0.0
    solved_node_total = 0
    unsolved_node_total = 0
    quiet_no_pad_islands: list[str] = []

    for entry in networks:
        net_name = entry["net"]
        net_worst: dict[str, Any] | None = None
        net_worst_droop = 0.0
        island_reports: list[dict[str, Any]] = []
        net_current = 0.0
        solved_islands = 0

        for island_index, island in enumerate(entry["islands"]):
            report, current_a, stranded_a, worst, worst_droop = _solve_island(
                (net_name, island_index),
                island,
                pad_voltages,
                injections,
                pad_counts,
                instance_counts,
                quiet_no_pad_islands,
                warnings,
            )
            net_current += current_a
            solved_node_total += report["solved_node_count"]
            unsolved_node_total += report["unsolved_node_count"]
            unsolved_current_a += stranded_a
            island_reports.append(report)
            if report["solved"]:
                solved_islands += 1
            if worst is not None and (
                net_worst is None or worst_droop > net_worst_droop
            ):
                net_worst_droop = worst_droop
                net_worst = worst

        net_reports.append(
            {
                "net": net_name,
                "pad_count": sum(1 for pad in pads if pad["net"] == net_name),
                "instance_count": sum(
                    instance_counts.get((net_name, i), 0)
                    for i in range(len(entry["islands"]))
                ),
                "current_a": round(float(net_current), 12),
                "solved_island_count": solved_islands,
                "unsolved_island_count": len(entry["islands"]) - solved_islands,
                "worst_case_droop_mv": (
                    round(net_worst_droop * 1e3, 9) if net_worst else None
                ),
                "worst_case_node": net_worst,
                "islands": island_reports,
            }
        )

        if net_worst and (
            overall_worst is None or net_worst_droop > overall_worst_droop
        ):
            overall_worst_droop = net_worst_droop
            overall_worst = net_worst

    if quiet_no_pad_islands:
        warnings.append(
            f"{len(quiet_no_pad_islands)} island(s) have no pad and no modelled "
            "current, so they have no DC operating point and were not solved "
            f"(first: {quiet_no_pad_islands[0]!r}) -- see "
            "ir_drop_map.nets[].islands[].unsolved_reason for the full list"
        )

    return {
        "pads": pad_reports,
        "instance_count": len(instances or []),
        "total_current_a": round(
            float(sum(instance["current_a"] for instance in instances or [])), 12
        ),
        "unsolved_current_a": round(float(unsolved_current_a), 12),
        "solved_node_count": solved_node_total,
        "unsolved_node_count": unsolved_node_total,
        "worst_case": overall_worst,
        "nets": net_reports,
    }


def _abs_or_none(value: float | None) -> float | None:
    return None if value is None else abs(value)


def _round_or_none(
    value: float | None, digits: int, scale: float = 1.0
) -> float | None:
    return None if value is None else round(value * scale, digits)


def _edge_current_density(
    edge: dict[str, Any], current_a: float | None
) -> float | None:
    """``abs(current_a) / cross_um`` for a solved metal edge, else ``None``
    (issue #2345's derived per-edge current density).

    This is the honest shape of the "role the PDK publishes no EM limit
    for" answer: a number with no verdict attached -- a human prices it
    against a datasheet or a foundry memo -- rather than silence, and
    rather than a caller having to re-derive a width by inverting
    ``resistance_ohm`` against endpoint-node distances (undefined for an
    ideal short, and wrong for a decomposed polygon's sub-segments).
    ``None`` for a via edge (no width exists -- the limit model is flat
    per merged shape) and for an edge with no solved current (an unsolved
    island, or a ``resistance_ohm: 0`` short), never a fabricated number.
    """
    if edge["kind"] != "metal" or current_a is None or edge["cross_um"] is None:
        return None
    return round(abs(current_a) / edge["cross_um"], 12)
