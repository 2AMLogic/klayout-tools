"""The sheet and per-cut parts of each terminal-pair resistance (issue
#11573), and the ``floating_component`` diagnostic of the terminal matrix.

A pair resistance is the power a unit current dissipates between the two
terminals, so it splits exactly along the graph's edges: with ``I_e`` the
current edge ``e`` carries for one ampere injected at ``i`` and extracted at
``j``, ``R_ij = sum_e I_e^2 r_e``. Summing the ``in_plane`` edges (conductor
sheet resistance, the port and landing attachments included) gives the sheet
part and the ``via`` edges the per-cut part; the two add up to ``R_ij`` to
rounding. On a meshed net with several paths the split follows the solved
current distribution, so it is each kind's share of the dissipation, not a
count of squares. ``0.0`` ohm edges (a port overlapping its pieces, a card
tie) dissipate nothing and belong to neither part.

One injection per non-reference terminal is solved on a factorisation that
keeps every node of a terminal-bearing component; a pair's edge currents are
the difference of two injections, exactly as its resistance is
(:func:`klayout_tools.extract_resistance_graph.terminal_resistance_matrix`).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .extract_resistance_graph import GraphDiagnostic, ResistanceGraph

#: Per source terminal: aligned with ``_live`` edges, ``(r, I)`` per kind.
_Currents = tuple[list[tuple[float, float]], list[tuple[float, float]]]


def _floating_components(
    graph: ResistanceGraph,
    grouping: Mapping[str, Any],
    bearing: set[int],
    dbu: float | None,
) -> GraphDiagnostic | None:
    """``floating_component`` for the conductor components with no terminal
    (the ones ``solve_ir_drop`` reports ``no_pad`` once every terminal-bearing
    component is pinned). A component holding only ports is not conductor."""
    from .extract_resistance_graph import GraphDiagnostic

    area: dict[int, int] = {}
    for n in graph.nodes:
        if n.kind == "piece" and n.bbox is not None:
            index = grouping["node_component"][n.id]
            if index not in bearing:
                left, bottom, right, top = n.bbox
                area[index] = area.get(index, 0) + (right - left) * (top - bottom)
    if not area:
        return None
    total = sum(area.values())
    detail: dict[str, Any] = {"count": len(area), "area_dbu2": total}
    if dbu is not None:
        detail["area_um2"] = total * dbu * dbu
    return GraphDiagnostic(
        "floating_component",
        f"{len(area)} conductor component(s) carry no terminal and are dropped",
        detail,
    )


def _live_edges(graph: ResistanceGraph, kept: set[str]) -> list[Any]:
    """The positive-resistance edges inside ``kept``; the rest carry no
    dissipation however they are excited."""
    return [
        edge
        for edge in graph.edges
        if edge.resistance_ohm > 0.0 and edge.a in kept and edge.b in kept
    ]


def _currents(live: Sequence[Any], volts: Mapping[str, float]) -> _Currents:
    """``(sheet, cut)``: each kind's live edges as ``(r, I)`` under ``volts``."""
    sheet: list[tuple[float, float]] = []
    cut: list[tuple[float, float]] = []
    for edge in live:
        current = (volts[edge.a] - volts[edge.b]) / edge.resistance_ohm
        (sheet if edge.kind == "in_plane" else cut).append(
            (edge.resistance_ohm, current)
        )
    return sheet, cut


def _part(a: Sequence[tuple[float, float]], b: Sequence[tuple[float, float]]) -> float:
    """The dissipation of one kind for the unit current ``a - b``."""
    return math.fsum(r * (ia - ib) ** 2 for (r, ia), (_r, ib) in zip(a, b, strict=True))


def kept_nodes(
    node_ids: Sequence[str],
    members: Mapping[int, list[str]],
    components: Mapping[str, int],
) -> list[str]:
    """Every node of a terminal-bearing component: what the matrix's
    :class:`~klayout_tools.ir_factor.FactoredNetwork` keeps, so its one
    factorisation also answers the injections the split needs."""
    bearing = set(members)
    return [n for n in node_ids if components[n] in bearing]


def pair_resistance_split(
    graph: ResistanceGraph,
    factored: Any,
    kept: Sequence[str],
    node: Mapping[str, str],
    names: Sequence[str],
    members: Mapping[int, list[str]],
) -> tuple[tuple[tuple[float, float] | None, ...], ...]:
    """``(sheet, cut)`` per terminal pair in ``names`` order, ``None`` across
    components, from the factorisation ``terminal_resistance_matrix` solved
    the pair matrix with (keeping ``kept``, see :func:`kept_nodes`)."""
    if factored.singular:
        return ()
    live = _live_edges(graph, set(kept))
    zeros = (
        [(edge.resistance_ohm, 0.0) for edge in live if edge.kind == "in_plane"],
        [(edge.resistance_ohm, 0.0) for edge in live if edge.kind == "via"],
    )
    currents: dict[str, _Currents] = {group[0]: zeros for group in members.values()}
    for group in members.values():
        for source in group[1:]:
            volts = dict(zip(kept, factored.transfer(node[source], kept), strict=True))
            currents[source] = _currents(live, volts)
    position = {name: i for i, name in enumerate(names)}
    split: list[list[tuple[float, float] | None]] = [[None] * len(names) for _ in names]
    for i in range(len(names)):
        split[i][i] = (0.0, 0.0)
    for group in members.values():
        for k, a in enumerate(group[1:], start=1):
            for b in (group[0], *group[k + 1 :]):
                sheet, cut = currents[a]
                other_sheet, other_cut = currents[b]
                pair = (_part(sheet, other_sheet), _part(cut, other_cut))
                split[position[a]][position[b]] = pair
                split[position[b]][position[a]] = pair
    return tuple(tuple(row) for row in split)


def split_report(matrix: Any) -> dict[str, Any]:
    """``pair_sheet_resistance_ohm`` / ``pair_cut_resistance_ohm``: the two
    parts of each ``pair_resistance_ohm`` entry, ``null`` where it is."""
    rows = matrix.pair_split_ohm
    return {
        "pair_sheet_resistance_ohm": [
            [None if p is None else p[0] for p in row] for row in rows
        ],
        "pair_cut_resistance_ohm": [
            [None if p is None else p[1] for p in row] for row in rows
        ],
    }
