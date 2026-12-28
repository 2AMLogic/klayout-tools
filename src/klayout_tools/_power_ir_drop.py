"""Static DC IR-drop solve and ``ir_drop_map`` assembly for ``klt power``.

Split out of :mod:`klayout_tools.power` unchanged (issue #8171) to respect the
file-size and complexity ratchets; the numerics live in ``ir_solver`` and the
attachment of pads and instances to nodes in ``_power_ir_attach``.
"""

from __future__ import annotations

from typing import Any, TextIO

from ._ir_solve_progress import SolveProgress
from ._power_em_sections import island_section_densities
from ._power_ir_attach import _attach_pad, _inject_instances
from .ir_solver import solve_ir_drop, worst_deviation


def _solve_island(
    key: tuple[str, int],
    island: dict[str, Any],
    pad_voltages: dict[tuple[str, int], dict[str, float]],
    injections: dict[tuple[str, int], dict[str, float]],
    pad_counts: dict[tuple[str, int], int],
    instance_counts: dict[tuple[str, int], int],
    quiet_no_pad_islands: list[str],
    warnings: list[str],
    max_iterations: int | None = None,
    progress: TextIO | None = None,
) -> tuple[dict[str, Any], float, float, dict[str, Any] | None, float]:
    """Solve one island for its DC operating point: its
    ``ir_drop_map.nets[].islands[]`` entry, injected current, current stranded
    on unsolved components, and worst-node candidate (+ its raw droop, V).

    ``max_iterations`` caps the solve (issue #11561); ``progress`` is the
    stream a long solve reports its iteration and residual to."""
    island_pads = pad_voltages.get(key, {})
    island_injections = injections.get(key, {})
    island_current = sum(abs(v) for v in island_injections.values())

    reporter = (
        None
        if progress is None
        else SolveProgress(
            f"klt power: net {key[0]!r} island {island['island_id']!r}", progress
        )
    )
    solution = solve_ir_drop(
        [node["id"] for node in island["nodes"]],
        island["edges"],
        pads=island_pads,
        injections=island_injections,
        max_iterations=max_iterations,
        progress=None if reporter is None else reporter.step,
    )

    solved_components = [c for c in solution["components"] if c["solved"]]
    unsolved_components = [c for c in solution["components"] if not c["solved"]]
    solved_nodes = sum(c["node_count"] for c in solved_components)
    unsolved_nodes = sum(c["node_count"] for c in unsolved_components)
    iterations = max((c["iterations"] for c in solution["components"]), default=0)
    residual = max((c["residual"] for c in solution["components"]), default=0.0)
    if reporter is not None:
        reporter.finish(iterations, residual, not unsolved_components)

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
            where = (
                f" after {iterations} iteration(s), relative residual "
                f"{residual:.3g} -- raise max_ir_iterations if it was still falling"
                if reason == "not_converged"
                else ""
            )
            stranded_note = (
                f" -- {stranded * 1e3:g} mA of the current model lands there"
                + (" with no pad to source it" if reason == "no_pad" else " unsolved")
                if stranded
                else ""
            )
            warnings.append(
                f"island {island['island_id']!r}: {unsolved_nodes} of "
                f"{len(island['nodes'])} node(s) not solved ({reason})"
                f"{where}{stranded_note}"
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
        "iterations": iterations,
        "residual": residual,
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
    max_iterations: int | None = None,
    progress: TextIO | None = None,
) -> dict[str, Any]:
    """Solve every extracted island for its DC operating point and build the
    ``ir_drop_map`` response block. See ``docs/cli/power.md`` for the shape
    and :mod:`klayout_tools.ir_solver` for the numerics. ``max_iterations``
    (``None`` for the solver's default) caps the solve and ``progress`` is
    the stream a long solve reports to (both issue #11561)."""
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
                max_iterations,
                progress,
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
