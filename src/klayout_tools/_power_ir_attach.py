"""Attaching ``pads`` and ``current_model`` instances to extracted nodes
for ``klt power``'s IR-drop solve.

Split out of :mod:`klayout_tools._power_ir_drop` unchanged (issue #11561) to
respect the file-size ratchet; the solve and the report stay there.
"""

from __future__ import annotations

from typing import Any


def _nearest_node(
    net_nodes: list[tuple[int, dict[str, Any]]], x_um: float, y_um: float
) -> tuple[int, dict[str, Any]] | None:
    """``(island_index, node)`` of the node nearest ``(x_um, y_um)`` among
    one net's whole extracted geometry, or ``None`` when the net has no nodes
    at all. Ties resolve to the first node in extraction order, so a given
    layout+spec always attaches a pad/instance to the same node.

    This is the same "snap to the nearest existing node" approximation
    ``_nearest_endpoint`` already uses for via taps (see ``power.py``'s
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
