"""One factorisation of a resistive network, reused for many current
injections (issue #11174).

:func:`klayout_tools.ir_solver.solve_ir_drop` answers one operating point, and
its conjugate-gradient iteration starts from zero each time. A terminal-pair
resistance matrix asks one network the same question once per terminal, so
:class:`FactoredNetwork` eliminates the nodes once and answers each injection
by substitution.

The method is Gaussian elimination of the grounded graph Laplacian one node at
a time (the star-mesh transform), lowest degree first to keep the fill small,
with the nodes that will be injected or read (``keep``) eliminated last. Those
are the only ones asked about, so only their block of the factorisation is
stored: the cost of an injection, and the memory held between injections, do
not grow with the rest of the network. Each pivot is the sum of the node's
conductances to its neighbours and to ground, not a diagonal with terms
subtracted from it, so no step subtracts two numbers and the result keeps its
precision however widely the resistances differ (the Grassmann-Taksar-Heyman
form of elimination).

Stdlib only, for the reason given in ``ir_solver``'s module docstring.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ._time_budget import checkpoint
from .ir_solver import (
    IRSolverError,
    _build_supernode_graph,
    _index_nodes,
    _parse_resistors,
)

#: A node's ``(neighbour, conductance)`` entries, by supernode.
_Rows = dict[int, dict[int, float]]


def _eliminate(
    rows: _Rows, ground: dict[int, float], last: set[int]
) -> tuple[list[int], list[float], list[list[tuple[int, float]]]] | None:
    """Eliminate every node of ``rows``, those in ``last`` after all others and
    lowest degree first within each group (ties by node number).

    Returns, for the nodes of ``last`` only, their elimination order and at
    each step the pivot and the column ``(neighbour, conductance / pivot)``;
    ``None`` when any node's pivot is not a finite positive number. ``rows``
    and ``ground`` are consumed."""
    order: list[int] = []
    pivots: list[float] = []
    columns: list[list[tuple[int, float]]] = []
    for group in (set(rows) - last, set(rows) & last):
        heap = [(len(rows[u]), u) for u in group]
        heapq.heapify(heap)
        while heap:
            checkpoint()
            degree, v = heapq.heappop(heap)
            if v not in rows or degree != len(rows[v]):
                continue  # eliminated, or re-queued under its current degree
            row = rows.pop(v)
            to_ground = ground[v]
            pivot = to_ground + sum(row.values())
            if not (pivot > 0.0 and math.isfinite(pivot)):
                return None
            column = [(u, g / pivot) for u, g in row.items()]
            near = [(u, g, rows[u], len(rows[u])) for u, g in row.items()]
            for i, (u, share) in enumerate(column):
                other = near[i][2]
                del other[v]
                ground[u] += share * to_ground
                # Each link is summed once and stored at both of its ends.
                for w, g, peer, _ in near[i + 1 :]:
                    other[w] = peer[u] = other.get(w, 0.0) + share * g
            for u, _, other, before in near:
                if len(other) != before and u in group:
                    heapq.heappush(heap, (len(other), u))
            if v in last:  # its neighbours are all in ``last`` too
                order.append(v)
                pivots.append(pivot)
                columns.append(column)
    return order, pivots, columns


class FactoredNetwork:
    """A resistive network with some nodes held at 0 V, factorised once.

    ``node_ids`` and ``edges`` are as for
    :func:`~klayout_tools.ir_solver.solve_ir_drop` (a ``0.0`` ohm edge merges
    its endpoints). ``grounded`` are the nodes held at 0 V; a component with
    none of them has no operating point and is left out. ``keep`` are the nodes
    that :meth:`transfer` may be asked about, besides the grounded ones.

    ``singular`` is ``True`` when the elimination met a pivot that is not a
    finite positive number (a node joined only through infinite resistances).
    Raises :class:`~klayout_tools.ir_solver.IRSolverError` for a malformed
    network.
    """

    def __init__(
        self,
        node_ids: Iterable[str],
        edges: Iterable[Mapping[str, Any]],
        *,
        grounded: Iterable[str],
        keep: Iterable[str],
    ) -> None:
        pads = dict.fromkeys(grounded, 0.0)
        node_list, index = _index_nodes(node_ids, pads, {})
        uf, resistors, _ = _parse_resistors(edges, index, len(node_list))
        graph = _build_supernode_graph(len(node_list), uf, resistors, index, pads, {})
        self._super_of = {node_id: graph.super_of[i] for node_id, i in index.items()}

        rows: _Rows = {}
        ground: dict[int, float] = {}
        #: Position in the stored block of each supernode that may be asked
        #: about, ``None`` if grounded.
        self._position: dict[int, int | None] = {}
        for members in graph.components:
            if not any(graph.pads[u] for u in members):
                continue
            for u in members:
                if graph.pads[u]:
                    self._position[u] = None
                    continue
                row = graph.adjacency[u]
                rows[u] = {v: g for v, g in row.items() if not graph.pads[v]}
                ground[u] = sum((g for v, g in row.items() if graph.pads[v]), 0.0)

        kept = {self._super_of[node_id] for node_id in keep}
        factors = _eliminate(rows, ground, kept)
        self.singular = factors is None
        order, self._pivots, columns = factors or ([], [], [])
        position = {u: k for k, u in enumerate(order)}
        self._position.update(position)
        self._columns = [
            [(position[u], share) for u, share in column] for column in columns
        ]

    def _locate(self, node_id: str) -> int | None:
        u = self._super_of.get(node_id)
        if u is None or u not in self._position:
            raise IRSolverError(
                f"node {node_id!r} is unknown, was not kept or has no path to ground"
            )
        return self._position[u]

    def transfer(self, source: str, targets: Sequence[str]) -> list[float] | None:
        """The voltage at each of ``targets`` for one amp injected at
        ``source``, or ``None`` when the network is singular or a voltage is
        not finite. A grounded source or target reads ``0.0``."""
        if self.singular:
            return None
        start = self._locate(source)
        wanted = [self._locate(node_id) for node_id in targets]
        if start is None:
            return [0.0] * len(wanted)
        values = [0.0] * len(self._pivots)
        values[start] = 1.0
        for k in range(start, len(values)):  # forward substitution
            if values[k]:
                for j, share in self._columns[k]:
                    values[j] += share * values[k]
        first = min((k for k in wanted if k is not None), default=len(values))
        for k in range(len(values) - 1, first - 1, -1):  # back substitution
            value = values[k] / self._pivots[k]
            for j, share in self._columns[k]:
                value += share * values[j]
            values[k] = value
        out = [0.0 if k is None else values[k] for k in wanted]
        return out if all(map(math.isfinite, out)) else None
