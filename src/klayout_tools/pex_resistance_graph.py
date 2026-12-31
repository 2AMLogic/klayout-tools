"""``klt pex``'s resistance-graph helpers (issue #4037): the per-net
``extraction.resistance_graph`` echo, the ``--distributed-rc`` refusal, and
the cap echo of the ``--resistance-graph-max-*`` passthrough (issue #6964).

Factored out of ``pex.py`` (issue #5747) with no behaviour change: the
per-net ``fallback_reason`` derivation and the request/result echo it feeds;
issue #6964 moved the refusal here too, as ``pex.py`` sits at its file-size
ceiling. They depend on nothing in ``pex.py`` at import time, so they live
here rather than keeping that module's line count climbing; ``pex`` re-imports
what it calls, and tests import the names from here directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .extract_graph_terminals import resistor_terminal_rule
from .extract_resistance_graph_caps import (
    ResistanceGraphCaps,
    effective_resistance_graph_caps,
)
from .pex_errors import PexError


def _reject_resistance_graph_with_distributed_rc(
    resistance_graph: bool, distributed_rc: bool
) -> None:
    """Issue #4037: the ladder keeps the legacy per-level resistance."""
    if resistance_graph and distributed_rc:
        raise PexError(
            "--resistance-graph cannot be combined with --distributed-rc: the "
            "ladder keeps the legacy per-level resistance, so a critical net "
            "would mix resistance sources"
        )


def _resistance_graph_fallback_reason(graph: Mapping[str, Any]) -> str | None:
    """Why a net's lumped R is not the graph value (issue #5747).

    ``None`` when ``resistance_source`` is ``"graph"``. For an ``unsupported``
    graph the mechanism is the first diagnostic ``code`` (``klt extract``
    sorts them by code, so it is deterministic); ``resistance_source_reason``
    alone is only ``graph_status_unsupported`` there. Any other legacy net
    reports ``resistance_source_reason`` (``terminal_count_not_two``,
    ``graph_status_skipped``, ``pair_resistance_unavailable``,
    ``terminal_mismatch``)."""
    if graph.get("resistance_source") == "graph":
        return None
    if graph.get("status") == "unsupported":
        for diagnostic in graph.get("diagnostics") or []:
            code = diagnostic.get("code") if isinstance(diagnostic, dict) else None
            if code:
                return str(code)
    return graph.get("resistance_source_reason")


def _resistance_graph_echo(
    parasitics: Mapping[str, Any],
    r_cut_ohm: float | None,
    caps: ResistanceGraphCaps | None = None,
) -> dict[str, Any]:
    """The ``extraction.resistance_graph`` block (issue #4037): the request
    (``r_cut_ohm``, and ``resistance_network`` for the reduced-network mode
    of issue #6899, plus the four effective build caps when requested)
    and, per net with a graph result, which scalar the
    extracted netlist's lumped R used (``resistance_source``) next to both
    candidate values and, when it is not the graph value, why
    (``fallback_reason``, issue #5747). Under ``--resistance-network`` each
    entry also carries the net's ``network`` block (``written`` /
    ``resistor_count`` / ``fallback_reason``) verbatim from ``klt extract``,
    naming which network the netlist actually carries. ``klt extract`` is
    the source of every value. The ``--resistance-network`` request echo
    and the per-net ``network`` blocks are derived from the extraction
    report itself (``parasitics.model.resistance_network`` is present
    exactly when the reduced-network emission ran), so the caller passes
    no extra flag. Each entry also carries the graph's ``diagnostics``
    verbatim, structured ``detail`` included (issue #10135): a
    ``graph_too_large`` net names there the cap it hit and, for the
    terminal cap, the raw and ownership-adjusted port counts. Each entry
    also carries where every terminal sits (``terminal_details``), the
    sheet / per-cut parts of every pair and of the selected scalar (issue
    #11573); ``resistor_terminal`` is present when a drawn-resistor
    terminal sits at a contacted end and names the convention rule."""
    resistance_network = bool((parasitics.get("model") or {}).get("resistance_network"))
    nets = []
    graph_derived = 0
    # Set when a drawn-resistor terminal sits at a contacted end (issue #11573).
    contacted = bool((parasitics.get("model") or {}).get("resistor_terminal"))
    for entry in parasitics.get("nets") or []:
        graph = entry.get("resistance_graph") if isinstance(entry, dict) else None
        if not isinstance(graph, dict):
            continue
        net_echo = {
            "net": entry.get("net"),
            "net_id": entry.get("net_id"),
            "resistance_source": graph.get("resistance_source"),
            "selected_resistance_ohm": graph.get("selected_resistance_ohm"),
            "legacy_resistance_ohm": graph.get("legacy_resistance_ohm"),
            "fallback_reason": _resistance_graph_fallback_reason(graph),
            "terminals": graph.get("terminals"),
            "pair_resistance_ohm": graph.get("pair_resistance_ohm"),
            "pair_sheet_resistance_ohm": graph.get("pair_sheet_resistance_ohm"),
            "pair_cut_resistance_ohm": graph.get("pair_cut_resistance_ohm"),
            "terminal_details": graph.get("terminal_details"),
            "selected_resistance_split_ohm": graph.get("selected_resistance_split_ohm"),
            "diagnostics": list(graph.get("diagnostics") or []),
        }
        contacted = contacted or any(
            detail.get("site") == "resistor_contacted_end"
            for detail in net_echo["terminal_details"] or []
        )
        if "pair_matrix_status" in graph:
            net_echo["pair_matrix_status"] = graph["pair_matrix_status"]
        if resistance_network:
            network = graph.get("network") or {}
            net_echo["network"] = graph.get("network")
            net_echo["legacy_star_comparison"] = graph.get("legacy_star_comparison")
            graph_derived += network.get("written") in ("reduced", "mesh", "scalar")
        else:
            graph_derived += graph.get("resistance_source") == "graph"
        nets.append(net_echo)
    echo: dict[str, Any] = {"r_cut_ohm": r_cut_ohm}
    if resistance_network:
        echo["resistance_network"] = True
    if contacted:
        echo["resistor_terminal"] = resistor_terminal_rule(True)
    if caps:
        echo["caps"] = effective_resistance_graph_caps(caps)
    echo["graph_derived_nets"] = graph_derived
    echo["legacy_nets"] = len(nets) - graph_derived
    echo["nets"] = nets
    return echo


def _reject_resistance_network_without_graph(
    resistance_network: bool, resistance_graph: bool
) -> None:
    """Issue #6899: the network reduces the graph's terminal-pair matrix."""
    if resistance_network and not resistance_graph:
        from .pex import PexError

        raise PexError("--resistance-network requires --resistance-graph")
