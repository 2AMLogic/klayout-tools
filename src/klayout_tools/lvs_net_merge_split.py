"""Report-side decoration of ``net.merged``/``net.split`` entries.

The classification in :mod:`klayout_tools.lvs_mismatch` builds these
entries from the comparer's events; what is added to them afterwards, once
the layout and reference circuits are known, lives here.
"""

from __future__ import annotations

from typing import Any


def _annotate_case_collision_merges(
    mismatches: list[dict[str, Any]], layout_circuit: Any, inline: bool
) -> None:
    """Explain ``net.merged`` entries caused by case-folded net-name collisions.

    Issue #4200. On an inline-extraction layout whose extracted nets include
    names differing only by case (``pb`` / ``PB``), the SPICE read-back is
    case-insensitive and merges them, which surfaces as a ``net.merged`` with
    no hint of the cause. Appends a note to each such entry's ``description``;
    ``status``, ``severity`` and counts are untouched.
    """
    from .extract_report import detect_case_colliding_net_names

    groups = (
        detect_case_colliding_net_names(
            n.expanded_name() for n in layout_circuit.each_net()
        )
        if inline
        else []
    )
    if not groups:
        return
    names = "; ".join(", ".join(repr(n) for n in group) for group in groups)
    note = (
        f" (the layout extraction contains net names differing only by case "
        f"({names}); the netlist is read back case-insensitively, so "
        "same-named labels merge at read-back -- for a composed layout, "
        "extract with --hierarchical-cells and use options.flatten_layout)"
    )
    for entry in mismatches:
        if entry["category"] == "net.merged":
            entry["description"] += note
