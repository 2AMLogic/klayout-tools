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
keeps the terminal taps and reads the cut endpoints of mixed components
(:class:`klayout_tools.ir_factor.FactoredNetwork`); pair currents are the
difference of two injections, exactly as its resistance is
(:func:`klayout_tools.extract_resistance_graph.terminal_resistance_matrix`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._time_budget import checked

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from .extract_resistance_graph import (
        GraphDiagnostic,
        GraphEdge,
        ResistanceGraph,
        TerminalResistanceMatrix,
    )
    from .ir_factor import FactoredNetwork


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


@dataclass(frozen=True)
class ComponentCuts:
    """Positive-resistance cuts whose dissipation needs measuring in this component.

    On a single-kind net the total already gives the whole split. On a mixed
    net only the voltage at cut endpoints is needed beyond the terminal taps.
    """

    edges: tuple[GraphEdge, ...]
    cut_only: bool

    def drops(self, volts: Mapping[str, float]) -> list[float]:
        # A unit injection's voltage drops, weighted so their squared norm
        # is the per-cut power. The reference terminal has zero drops.
        return [
            (volts[e.a] - volts[e.b]) / math.sqrt(e.resistance_ohm) for e in self.edges
        ]

    def split(
        self, total: float, a: Sequence[float], b: Sequence[float]
    ) -> tuple[float, float]:
        if self.cut_only:
            return 0.0, total
        if not self.edges:
            return total, 0.0
        power = math.fsum((x - y) ** 2 for x, y in zip(a, b, strict=True))
        if not math.isfinite(power):
            raise OverflowError("non-finite cut dissipation")
        # Power and terminal resistance are obtained independently. Bound
        # roundoff at a pure-cut pair on an otherwise mixed component.
        cut = min(power, max(0.0, total))
        return max(0.0, total - cut), cut


def component_cuts(
    graph: ResistanceGraph,
    components: Mapping[str, int],
    members: Mapping[int, list[str]],
) -> dict[int, ComponentCuts]:
    cuts: dict[int, list[GraphEdge]] = {i: [] for i in members}
    has_sheet: set[int] = set()
    for edge in graph.edges:
        i = components[edge.a]
        if i not in members or edge.resistance_ohm == 0:
            continue
        if edge.kind == "via":
            cuts[i].append(edge)
        else:
            has_sheet.add(i)
    return {
        i: ComponentCuts(tuple(edges) if i in has_sheet else (), i not in has_sheet)
        for i, edges in cuts.items()
    }


def component_pairs(
    group: Sequence[str],
    nodes: Mapping[str, str],
    factored: FactoredNetwork,
    cuts: ComponentCuts,
    position: Mapping[str, int],
    matrix: list[list[float | None]],
    split: list[list[tuple[float, float] | None]],
) -> tuple[bool, int]:
    """Use one injection per non-reference terminal for both matrices."""
    targets = list(
        dict.fromkeys(
            [
                *(nodes[name] for name in group),
                *(n for e in cuts.edges for n in (e.a, e.b)),
            ]
        )
    )
    reference = group[0]
    transfer = {reference: dict.fromkeys(group, 0.0)}
    drops = {reference: [0.0] * len(cuts.edges)}
    for count, source in enumerate(checked(group[1:]), start=1):
        row = factored.transfer(nodes[source], targets)
        if row is None:
            return False, count
        volts = dict(zip(targets, row, strict=True))
        transfer[source] = {t: volts[nodes[t]] for t in group}
        drops[source] = cuts.drops(volts)

    for k, a in enumerate(group):
        i = position[a]
        for b in checked(group[k + 1 :]):
            j = position[b]
            r = transfer[a][a] + transfer[b][b] - 2.0 * transfer[a][b]
            if not math.isfinite(r):
                # Cancel the common voltage before adding large diagonal terms.
                shared = transfer[a][b]
                r = (transfer[a][a] - shared) + (transfer[b][b] - shared)
                if not math.isfinite(r):
                    raise OverflowError("non-finite terminal-pair resistance")
            matrix[i][j] = matrix[j][i] = r
            split[i][j] = split[j][i] = cuts.split(r, drops[a], drops[b])
    return True, len(group) - 1


def split_report(
    matrix: TerminalResistanceMatrix,
) -> dict[str, list[list[float | None]]]:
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
