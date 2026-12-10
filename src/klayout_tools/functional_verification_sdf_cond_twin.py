"""Refuse an SDF whose dropped ``COND``-expression arcs would run with no delay.

Issue #5296 removes ``(COND <operator-expr> (IOPATH ...))`` entries before
annotation, because Icarus rejects the condition as ``Invalid/malformed
COND``. The cell's unconditional ``IOPATH`` on the same ``(from, to)`` then
supplies that arc's delay (verified live on Icarus 13.0, issue #9513: the
bare entry annotates as the arc's module-path delay once its conditional
siblings are gone). An arc with *no* such unconditional entry would be left
with nothing, and simulate at zero delay in a run reported as SDF-annotated.
Recorded decision (issue #9513, ``r33-q15``, option a): refuse that run
before it builds. Folding the conditional delay into a worst-case
unconditional one is rejected, because it changes simulated timing.

The twin test is per ``(CELL ...)`` block -- one instance -- so the same
celltype may have a twin in one instance and none in another. It uses the
normalization :func:`_sdf_iopath_arc` applies to the dropped entry (input edge
qualifier and bit-select removed). Simple ``COND D`` / ``COND D==1'b1`` and
``CONDELSE`` entries are neither dropped nor twins: Icarus binds them to the
``specify`` ``if`` by textual match.

A bare ``IOPATH`` with no delay operands is not a twin either (issue #9644):
the empty-delay drop (:func:`_drop_sdf_empty_delay_iopaths`, issue #7481)
removes it right after the ``COND`` one, so an arc left with only that entry
ends up with nothing the same way. What counts as empty is decided by that
pass's own matcher, :func:`_empty_iopath_arc`, so the two cannot disagree.
"""

from __future__ import annotations

import re
from typing import Any

from .functional_verification_base import FunctionalVerificationError
from .functional_verification_sdf import (
    _read_sdf_text,
    _sdf_cell_celltype,
    _sdf_cell_delay_spans,
    _sdf_iopath_arc,
    _sdf_top_level_clauses,
)
from .functional_verification_sdf_steps import (
    SDF_COND_EXPRESSION_DROPPED_CLASS,
    SDF_IOPATH_SYNTAX_REASONS,
    _empty_iopath_arc,
    _sdf_cond_iopath_arc,
)


def _sdf_cell_entry_texts(text: str, cell_start: int) -> list[str]:
    """Every delay entry of the ``(CELL`` at ``cell_start``, across all of its
    delay-type clauses -- the same entries the drop passes walk. Empty for a
    cell with no ``DELAY`` clause or malformed text."""
    spans = _sdf_cell_delay_spans(text, cell_start)
    if spans is None:
        return []
    return [
        text[start:end]
        for type_start, type_end in spans[1]
        for start, end in _sdf_top_level_clauses(text, type_start + 1, type_end - 1)
    ]


def _sdf_twin_arc(entry: str) -> tuple[str, str] | None:
    """``(input port, output port)`` of a bare ``IOPATH`` entry that can be a
    twin -- one that carries delay operands -- or ``None`` for any other
    entry: not a bare ``IOPATH``, or a bare one with no delay operands, which
    :func:`_drop_sdf_empty_delay_iopaths` removes (issue #9644)."""
    if _empty_iopath_arc(entry) is not None:
        return None
    return _sdf_iopath_arc(entry)


def _sdf_cond_expression_twinless(text: str) -> tuple[int, list[dict[str, str]]]:
    """``(entries, arcs)`` for the ``COND``-expression ``IOPATH`` entries of
    ``text`` that have no delay-bearing bare ``IOPATH`` on the same arc in the
    same cell: how many entries, and the distinct ``{celltype, from, to}``
    arcs, sorted. ``(0, [])`` when every such entry has a twin, or there are
    none."""
    count = 0
    arcs: set[tuple[str, str, str]] = set()
    for cell in re.finditer(r"\(CELL\b", text):
        entries = _sdf_cell_entry_texts(text, cell.start())
        conditional = [arc for e in entries if (arc := _sdf_cond_iopath_arc(e))]
        if not conditional:
            continue
        twins = {arc for e in entries if (arc := _sdf_twin_arc(e)) is not None}
        celltype = _sdf_cell_celltype(text, cell.start()) or ""
        for arc in conditional:
            if arc not in twins:
                count += 1
                arcs.add((celltype, *arc))
    return count, [{"celltype": c, "from": s, "to": d} for c, s, d in sorted(arcs)]


def _reject_twinless_cond_arcs(
    sdf_path: str, dropped_report: dict[str, dict[str, Any]]
) -> None:
    """Raise when :func:`_drop_sdf_cond_expression_iopaths` would leave an arc
    with no delay (issue #9513); a no-op otherwise, the SDF not even parsed
    when it has no ``COND`` at all.

    Call it on the SDF the drop step is about to read, before the drop
    runs: the dropped entries are the evidence. A bare ``IOPATH`` with no
    delay operands is no evidence of a delay -- the empty-delay drop removes
    it too (issue #9644) -- so it is not a twin. ``dropped_report`` is the
    ``environment.sdf.dropped``-shaped accounting of the earlier steps
    (built by the pipeline, which this module cannot import), so the refusal
    carries it as ``details`` like the transcript refusals do (issue #5854;
    the CLI path is ``error.sdf.dropped``). The ``iopath_cond_expression``
    entry there covers only the twinless entries and arcs.
    """
    text = _read_sdf_text(sdf_path)
    if text is None or "COND" not in text:
        return
    count, arcs = _sdf_cond_expression_twinless(text)
    if not count:
        return
    shown = ", ".join(f"{a['celltype']} {a['from']} -> {a['to']}" for a in arcs[:5])
    more = f" (+{len(arcs) - 5} more)" if len(arcs) > 5 else ""
    error = FunctionalVerificationError(
        f"SDF back-annotation refused before the build: {len(arcs)} cell "
        "arc(s) carry a COND-expression IOPATH but no unconditional IOPATH "
        f"with delay operands on the same from/to in the same CELL -- {shown}"
        f"{more}. Icarus "
        "rejects an operator-expression COND ('Invalid/malformed COND'), so "
        "those entries are removed before annotation, and nothing else "
        "would supply those arcs' delay: they would simulate at zero delay "
        "in a run reported as SDF-annotated. Add an unconditional IOPATH "
        "with delay operands for each listed arc to the SDF. An "
        "unconditional IOPATH with no delay operands does not count (an "
        "empty-delay entry): it is removed before annotation too. Simple "
        "'COND D' and CONDELSE entries do not count as unconditional."
    )
    cond_class = SDF_COND_EXPRESSION_DROPPED_CLASS
    dropped = {
        **dropped_report,
        cond_class: {
            "count": count,
            "reason": SDF_IOPATH_SYNTAX_REASONS[cond_class],
            "arcs": arcs,
        },
    }
    error.details = {"sdf": {"dropped": dict(sorted(dropped.items()))}}
    raise error
