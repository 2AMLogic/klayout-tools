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

Kept nodes end up connected to each other through the fill, so their block is
dense and eliminating it costs the cube of its size. The many nodes a caller
only wants the voltage of (``read``, issue #11173) are therefore eliminated in
the general order with everything else, and every column is stored instead:
memory is then proportional to the fill, not to the square of the number of
nodes read, and each substitution runs over the whole factorisation.

Stdlib only, for the reason given in ``ir_solver``'s module docstring.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from ._time_budget import checked, checkpoint
from .ir_solver import (
    IRSolverError,
    _build_supernode_graph,
    _index_nodes,
    _parse_resistors,
)

#: A node's ``(neighbour, conductance)`` entries, by supernode.
_Rows = dict[int, dict[int, float]]


class EliminationBudgetError(IRSolverError):
    """The elimination passed the caller's ``max_work``: the network fills in
    too much to factorise directly."""


def _charge(work: int, max_work: int | None) -> None:
    """Refuse an elimination that has made more than ``max_work`` updates."""
    if max_work is not None and work > max_work:
        raise EliminationBudgetError(f"elimination passed {max_work} updates")


def _eliminate(
    rows: _Rows,
    ground: dict[int, float],
    last: set[int],
    every: bool = False,
    max_work: int | None = None,
) -> tuple[list[int], list[float], list[list[tuple[int, float]]], int] | None:
    """Eliminate every node of ``rows``, those in ``last`` after all others and
    lowest degree first within each group (ties by node number).

    Returns, for the nodes whose column is stored (those of ``last``, or every
    node when ``every``), their elimination order and at each step the pivot
    and the column ``(neighbour, conductance / pivot)``, then the number of
    link updates made; ``None`` when any node's pivot is not a finite positive
    number. ``rows`` and ``ground`` are consumed."""
    order: list[int] = []
    pivots: list[float] = []
    columns: list[list[tuple[int, float]]] = []
    work = 0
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
            if every or v in last:  # stored, and so is every neighbour in it
                order.append(v)
                pivots.append(pivot)
                columns.append(column)
            work += len(row) * (len(row) - 1) // 2
            _charge(work, max_work)
    return order, pivots, columns, work


class FactoredNetwork:
    """A resistive network with some nodes held at 0 V, factorised once.

    ``node_ids`` and ``edges`` are as for
    :func:`~klayout_tools.ir_solver.solve_ir_drop` (a ``0.0`` ohm edge merges
    its endpoints). ``grounded`` are the nodes held at 0 V; a component with
    none of them has no operating point and is left out. ``keep`` are the nodes
    that :meth:`transfer` may inject or read and that are eliminated last, so
    only their block is stored. ``read`` are further nodes :meth:`transfer` may
    read: as long as there are any, every column is stored (memory grows with
    the fill) and the nodes are eliminated in the general order.

    ``singular`` is ``True`` when the elimination met a pivot that is not a
    finite positive number (a node joined only through infinite resistances).
    ``work`` is the number of link updates the elimination made, its cost.
    Raises :class:`~klayout_tools.ir_solver.IRSolverError` for a malformed
    network, and :class:`EliminationBudgetError` once the elimination has made
    more than ``max_work`` link updates.
    """

    def __init__(
        self,
        node_ids: Iterable[str],
        edges: Iterable[Mapping[str, Any]],
        *,
        grounded: Iterable[str],
        keep: Iterable[str],
        read: Iterable[str] = (),
        max_work: int | None = None,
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
        wanted = {self._super_of[node_id] for node_id in read}
        every = bool(wanted - kept)
        factors = _eliminate(rows, ground, kept, every=every, max_work=max_work)
        self.singular = factors is None
        order, self._pivots, columns, self.work = factors or ([], [], [], 0)
        position = {u: k for k, u in enumerate(order)}
        self._position.update(position)
        self._columns = [
            [(position[u], share) for u, share in column] for column in checked(columns)
        ]

    def _locate(self, node_id: str) -> int | None:
        u = self._super_of.get(node_id)
        if u is None or u not in self._position:
            raise IRSolverError(
                f"node {node_id!r} is unknown, was not kept or has no path to ground"
            )
        return self._position[u]

    def _substitute(self, values: list[float], start: int, first: int) -> None:
        """Turn the right-hand side ``values``, zero before ``start``, into the
        voltages at positions ``first`` and after, in place."""
        for k in range(start, len(values)):  # forward substitution
            checkpoint()
            if values[k]:
                for j, share in self._columns[k]:
                    values[j] += share * values[k]
        for k in range(len(values) - 1, first - 1, -1):  # back substitution
            checkpoint()
            value = values[k] / self._pivots[k]
            for j, share in self._columns[k]:
                value += share * values[j]
            values[k] = value

    def solve(self, injections: Mapping[str, float]) -> dict[str, float] | None:
        """The voltage of every node with a path to ground, for the currents
        ``injections`` puts *into* their nodes all at once (amps): one load
        vector, one substitution. Grounded nodes read ``0.0`` and nodes with no
        path to ground are absent. Every column must have been stored (``read``
        covering all nodes). ``None`` when the network is singular or a voltage
        is not finite."""
        if self.singular:
            return None
        values = [0.0] * len(self._pivots)
        for node_id, current in injections.items():
            start = self._locate(node_id)
            if start is not None:
                values[start] += current
        self._substitute(values, 0, 0)
        if not all(map(math.isfinite, values)):
            return None
        return {
            node_id: 0.0 if (k := self._position[u]) is None else values[k]
            for node_id, u in self._super_of.items()
            if u in self._position
        }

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
        first = min((k for k in wanted if k is not None), default=len(values))
        self._substitute(values, start, first)
        out = [0.0 if k is None else values[k] for k in wanted]
        return out if all(map(math.isfinite, out)) else None
