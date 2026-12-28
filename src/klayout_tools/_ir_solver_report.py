"""Reporting helper over a solved resistive network: the worst deviation
among a set of nodes.

Split out of :mod:`klayout_tools.ir_solver` unchanged (issue #11561) so the
solver's own stage helpers stay under the per-file size ratchet;
``ir_solver`` re-exports :func:`worst_deviation` for its existing callers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def worst_deviation(
    deviations: Mapping[str, float | None], node_ids: Sequence[str] | None = None
) -> tuple[str | None, float]:
    """The ``(node_id, |deviation|)`` pair with the largest magnitude among
    ``node_ids`` (default: every solved node), or ``(None, 0.0)`` when no
    node was solved. Ties resolve to the first node in iteration order, so
    the answer is deterministic for a given network."""
    worst_id: str | None = None
    worst = 0.0
    for node_id in node_ids if node_ids is not None else deviations:
        value = deviations.get(node_id)
        if value is None:
            continue
        if worst_id is None or abs(value) > worst:
            worst_id = node_id
            worst = abs(value)
    return worst_id, worst
