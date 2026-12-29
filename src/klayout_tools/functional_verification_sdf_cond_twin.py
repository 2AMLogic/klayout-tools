"""Refuse an SDF whose ``COND``-wrapped arcs would run with no delay.

Icarus 13.0 applies no ``COND``-wrapped ``IOPATH`` entry, whatever its
condition. An operator expression (``~D``, ``A & ~B``; issue #5296) is
``Invalid/malformed COND`` and would abort the whole annotation, so
:func:`_drop_sdf_cond_expression_iopaths` removes those entries first. A
bare signal (``COND D``), a simple equality (``COND D==1'b1``) and
``CONDELSE`` parse, but the grammar frees them without annotating
(``COND not supported.`` under ``vvp -sdf-warn``; issue #9917 -- the issue
#9513 record had assumed a textual match with the ``specify`` ``if`` binds
them, which does not hold). Either way an arc keeps a delay only through the
cell's bare ``IOPATH`` on the same ``(from, to)``, which annotates as the
arc's module-path delay (verified live on Icarus 13.0, issue #9513). An arc
with no such twin would simulate at zero delay in a run reported as
SDF-annotated. Recorded decision (issue #9513, ``r33-q15``, option a): refuse
that run before it builds. Folding the conditional delay into a worst-case
unconditional one is rejected, because it changes simulated timing.

The twin test is per ``(CELL ...)`` block -- one instance -- so the same
celltype may have a twin in one instance and none in another. It uses the
normalization :func:`_sdf_iopath_arc` applies to the conditional entry (input
edge qualifier and bit-select removed). A conditional entry is never a twin:
it is itself one Icarus does not apply. Only an entry with delay operands is
refused for, since one without them carries no delay to lose.

A bare ``IOPATH`` with no delay operands is not a twin either (issue #9644):
the empty-delay drop (:func:`_drop_sdf_empty_delay_iopaths`, issue #7481)
removes it right after the ``COND`` one, so an arc left with only that entry
ends up with nothing the same way. What counts as empty is decided by that
pass's own matcher, :func:`_empty_iopath_arc`, so the two cannot disagree.

Once every conditional arc has its twin, the simple ``COND``/``CONDELSE``
entries are left for the simulator and accounted as
:data:`SDF_COND_UNSUPPORTED_DROPPED_CLASS` (:func:`_reject_twinless_cond_arcs`
records their count and arcs up front): the run passes ``-sdf-warn`` so Icarus
prints its own warning for each, and the transcript scan counts those under
the same class.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from .functional_verification_base import (
    SDF_COND_UNSUPPORTED_DROPPED_CLASS,
    FunctionalVerificationError,
)
from .functional_verification_sdf import (
    _read_sdf_text,
    _sdf_cell_delay_spans,
    _sdf_iopath_arc,
    _sdf_top_level_clauses,
)
from .functional_verification_sdf_steps import (
    _EMPTY_IOPATH_RE,
    _SDF_COND_IOPATH_RE,
    _SIMPLE_CONDITIONAL_PATH_RE,
    SDF_COND_EXPRESSION_DROPPED_CLASS,
    SDF_IOPATH_SYNTAX_REASONS,
    _empty_iopath_arc,
    _sdf_cond_iopath_arc,
)
from .functional_verification_sdf_unit_syntax import (
    _SDF_CELL_RE,
    _sdf_cell_target,
    _sdf_matching_paren,
    _sdf_syntax,
)

#: The ``vvp`` argument that makes Icarus print ``COND not supported.`` /
#: ``CONDELSE not supported.`` for every conditional entry it discards. It is
#: a ``$sdf_annotate`` plusarg the SDF module reads from ``vvp``'s own
#: argument list, so it must follow the compiled design on the command
#: line: before the file ``vvp`` rejects it as an invalid option (measured
#: live on Icarus 13.0, issue #9917). Passed only when the SDF carries an
#: entry the warning is about, so no run without one sees a new diagnostic.
SDF_WARN_VVP_ARG = "-sdf-warn"

#: Receipt reasons for the two conditional-omission classes, in the shape of
#: :data:`SDF_IOPATH_SYNTAX_REASONS` (which explains the operator-expression
#: one); the pipeline spreads both into ``SDF_BENIGN_DIAGNOSTIC_REASONS``.
SDF_COND_UNSUPPORTED_REASONS: dict[str, str] = {
    SDF_COND_UNSUPPORTED_DROPPED_CLASS: (
        "Icarus Verilog applies no COND-wrapped IOPATH entry. A simple "
        "condition (e.g. '(COND D (IOPATH ...))' or '(COND D==1'b1 ...)') "
        "and CONDELSE parse, but the simulator discards the entry "
        "unannotated ('COND not supported.' / 'CONDELSE not supported.', "
        "printed only under 'vvp -sdf-warn', which this run passes). Those "
        "entries were left in the SDF and counted here, and 'arcs' names "
        "every affected cell arc. Each listed arc still carries the delay "
        "of the unconditional IOPATH on the same from/to in the same cell, "
        "because an arc with none is refused before the build (issue "
        "#9513); only the state-dependent delay detail of the conditional "
        "entries is not represented in this run"
    ),
}


def _sdf_cell_entry_texts(text: str, syntax: str, cell_start: int) -> list[str]:
    """Every delay entry of the ``(CELL`` at ``cell_start``, across all of its
    delay-type clauses -- the same entries the drop passes walk. Boundaries
    are found in ``syntax`` (the escape- and comment-masked ``text``), so an
    escaped ``)`` in a name ends no clause. Empty for a cell with no ``DELAY``
    clause or malformed text."""
    spans = _sdf_cell_delay_spans(syntax, cell_start)
    if spans is None:
        return []
    return [
        text[start:end]
        for type_start, type_end in spans[1]
        for start, end in _sdf_top_level_clauses(syntax, type_start + 1, type_end - 1)
    ]


def _sdf_twin_arc(entry: str) -> tuple[str, str] | None:
    """``(input port, output port)`` of a bare ``IOPATH`` entry that can be a
    twin -- one that carries delay operands -- or ``None`` for any other
    entry: not a bare ``IOPATH``, or a bare one with no delay operands, which
    :func:`_drop_sdf_empty_delay_iopaths` removes (issue #9644)."""
    if _empty_iopath_arc(entry) is not None:
        return None
    return _sdf_iopath_arc(entry)


def _sdf_cond_wrapped_iopath(entry: str) -> str | None:
    """The ``(IOPATH ...)`` clause a ``COND`` wrapper encloses, whatever its
    condition, or ``None`` for an entry that is not ``COND``-wrapped."""
    text = entry.lstrip()
    head = _SDF_COND_IOPATH_RE.match(text)
    if head is None:
        return None
    inner = text[head.start(2) :]
    return inner[: _sdf_matching_paren(inner, 0) + 1]


def _sdf_cond_entry_omission(entry: str) -> tuple[str, tuple[str, str]] | None:
    """``(omission class, (input port, output port))`` of a delay-bearing
    ``COND``- or ``CONDELSE``-wrapped ``IOPATH`` entry, or ``None`` for any
    other entry: not conditional, or one with no delay operands -- the
    empty-delay drop removes that one (:func:`_empty_iopath_arc`'s own
    matcher, so the two cannot disagree), and it carries no delay to lose.

    The class says what becomes of the entry: an operator-expression
    condition is removed before the run (:data:`SDF_COND_EXPRESSION_DROPPED_CLASS`);
    a simple ``COND`` or a ``CONDELSE`` reaches ``vvp``, which discards it
    (:data:`SDF_COND_UNSUPPORTED_DROPPED_CLASS`)."""
    if (arc := _sdf_cond_iopath_arc(entry)) is not None:
        klass = SDF_COND_EXPRESSION_DROPPED_CLASS
        inner = _sdf_cond_wrapped_iopath(entry)
    elif (wrapper := _SIMPLE_CONDITIONAL_PATH_RE.fullmatch(entry)) is not None:
        klass, inner = SDF_COND_UNSUPPORTED_DROPPED_CLASS, wrapper[1]
        arc = _sdf_iopath_arc(inner)
    else:
        return None
    if inner is None or arc is None or _EMPTY_IOPATH_RE.fullmatch(inner):
        return None
    return klass, arc


class _CondEntry(NamedTuple):
    """One delay-bearing conditional ``IOPATH`` entry: its omission class,
    the ``{celltype, from, to}`` arc it sits on, and whether a bare twin
    supplies that arc's delay."""

    klass: str
    celltype: str
    arc: tuple[str, str]
    twinned: bool


def _sdf_cond_entries(text: str) -> list[_CondEntry]:
    """Every delay-bearing conditional ``IOPATH`` entry of ``text``, in file
    order, each marked with whether its own ``(CELL`` holds a twin for its
    arc."""
    found: list[_CondEntry] = []
    syntax = _sdf_syntax(text)
    for cell in _SDF_CELL_RE.finditer(syntax):
        entries = _sdf_cell_entry_texts(text, syntax, cell.start())
        omissions = [
            o for e in entries if (o := _sdf_cond_entry_omission(e)) is not None
        ]
        if not omissions:
            continue
        twins = {arc for e in entries if (arc := _sdf_twin_arc(e)) is not None}
        end = _sdf_matching_paren(syntax, cell.start()) + 1
        celltype = _sdf_cell_target(text, syntax, cell.start(), end)[0] or ""
        found.extend(
            _CondEntry(klass, celltype, arc, arc in twins) for klass, arc in omissions
        )
    return found


def _twinless_by_class(
    entries: list[_CondEntry],
) -> dict[str, tuple[int, list[dict[str, str]]]]:
    """Per omission class, ``(entries, arcs)`` among ``entries`` that have no
    twin: how many, and their distinct sorted ``{celltype, from, to}`` arcs.
    Only a class with a twinless entry has a key."""
    counts: dict[str, int] = {}
    arcs: dict[str, set[tuple[str, str, str]]] = {}
    for entry in entries:
        if entry.twinned:
            continue
        counts[entry.klass] = counts.get(entry.klass, 0) + 1
        arcs.setdefault(entry.klass, set()).add((entry.celltype, *entry.arc))
    return {
        klass: (counts[klass], [_arc_record(a) for a in sorted(arcs[klass])])
        for klass in sorted(counts)
    }


def _arc_record(arc: tuple[str, str, str]) -> dict[str, str]:
    return {"celltype": arc[0], "from": arc[1], "to": arc[2]}


def _sdf_cond_twinless(text: str) -> dict[str, tuple[int, list[dict[str, str]]]]:
    """Per omission class, ``(entries, arcs)`` for the delay-bearing
    conditional ``IOPATH`` entries of ``text`` that have no delay-bearing
    bare ``IOPATH`` on the same arc in the same cell. ``{}`` when every
    entry has a twin, or there are none."""
    return _twinless_by_class(_sdf_cond_entries(text))


def _sdf_cond_unsupported(
    entries: list[_CondEntry],
) -> tuple[int, list[dict[str, str]]]:
    """``(entries, arcs)`` of the simple ``COND``/``CONDELSE`` entries among
    ``entries`` -- the ones left in the SDF for the simulator to discard."""
    reached = [e for e in entries if e.klass == SDF_COND_UNSUPPORTED_DROPPED_CLASS]
    return len(reached), [
        _arc_record(a) for a in sorted({(e.celltype, *e.arc) for e in reached})
    ]


def _reject_twinless_cond_arcs(
    sdf_path: str,
    dropped_report: dict[str, dict[str, Any]],
    pre_dropped_counts: dict[str, int],
    pre_dropped_arcs: dict[str, list[dict[str, str]]],
    uncovered: Sequence[dict[str, str]] = (),
) -> list[str]:
    """Raise when a delay-bearing conditional ``IOPATH`` entry sits on an arc
    with no delay (issues #9513, #9917); otherwise account what reaches the
    simulator and return the ``vvp`` arguments the run needs.

    Call it on the SDF the drop step is about to read, before the drop
    runs: the conditional entries are the evidence. A bare ``IOPATH`` with
    no delay operands is no evidence of a delay -- the empty-delay drop
    removes it too (issue #9644) -- so it is not a twin. ``dropped_report``
    is the ``environment.sdf.dropped``-shaped accounting of the earlier
    steps (built by the pipeline, which this module cannot import), so the
    refusal carries it as ``details`` like the transcript refusals do (issue
    #5854; the CLI path is ``error.sdf.dropped``); its two conditional
    classes cover only the twinless entries and arcs, counted per class.

    ``uncovered`` (issue #11246) is what the conditional-path wrapper pass
    recorded for the instances it could not carry -- ``[{instance,
    celltype, reason}]`` -- and a refusal names them, so a caller sees why
    the wrapper did not apply beside the arcs still refused.

    Without a refusal, every simple ``COND``/``CONDELSE`` entry has a twin
    and is recorded into ``pre_dropped_counts`` / ``pre_dropped_arcs`` as
    :data:`SDF_COND_UNSUPPORTED_DROPPED_CLASS` (nothing when there are none),
    and :data:`SDF_WARN_VVP_ARG` is returned for the caller to pass after
    the compiled design, so Icarus's own warning for each is in the
    transcript -- an empty list when the SDF carries no such entry.
    """
    text = _read_sdf_text(sdf_path)
    if text is None or "COND" not in text:
        return []
    entries = _sdf_cond_entries(text)
    twinless = _twinless_by_class(entries)
    if twinless:
        raise _twinless_refusal(twinless, dropped_report, uncovered)
    count, arcs = _sdf_cond_unsupported(entries)
    if count:
        pre_dropped_counts[SDF_COND_UNSUPPORTED_DROPPED_CLASS] = count
        pre_dropped_arcs[SDF_COND_UNSUPPORTED_DROPPED_CLASS] = arcs
    return [SDF_WARN_VVP_ARG] if count else []


def _twinless_refusal(
    twinless: dict[str, tuple[int, list[dict[str, str]]]],
    dropped_report: dict[str, dict[str, Any]],
    uncovered: Sequence[dict[str, str]] = (),
) -> FunctionalVerificationError:
    """The #9513 refusal for ``twinless`` (as :func:`_twinless_by_class`
    returns it): every twinless arc named once, the entries counted by
    omission class in the message and, with their arcs, in ``details``.
    ``uncovered`` (issue #11246) is appended to the message and carried as
    ``details.sdf.cond_wrapper_uncovered`` when the wrapper pass left
    instances for this refusal."""
    arcs = sorted(
        {
            (arc["celltype"], arc["from"], arc["to"])
            for _, class_arcs in twinless.values()
            for arc in class_arcs
        }
    )
    shown = ", ".join(f"{c} {s} -> {d}" for c, s, d in arcs[:5])
    more = f" (+{len(arcs) - 5} more)" if len(arcs) > 5 else ""
    by_class = ", ".join(f"{klass} {count}" for klass, (count, _) in twinless.items())
    reasons = {**SDF_IOPATH_SYNTAX_REASONS, **SDF_COND_UNSUPPORTED_REASONS}
    error = FunctionalVerificationError(
        f"SDF back-annotation refused before the build: {len(arcs)} cell "
        "arc(s) carry a COND or CONDELSE IOPATH with delay operands but no "
        "unconditional IOPATH with delay operands on the same from/to in the "
        f"same CELL -- {shown}{more}. Icarus applies no COND-wrapped entry: "
        "an operator-expression COND ('Invalid/malformed COND') is removed "
        "before annotation, and a simple 'COND D' / 'COND D==1'b1' or "
        "CONDELSE entry is discarded by the simulator unannotated ('COND "
        "not supported.'). Nothing else would supply those arcs' delay: "
        "they would simulate at zero delay in a run reported as "
        "SDF-annotated. Add an unconditional IOPATH with delay operands "
        "for each listed arc to the SDF. An unconditional IOPATH with no "
        "delay operands does not count (an empty-delay entry): it is "
        f"removed before annotation too. Omitted entries by class: {by_class}."
        f"{_uncovered_suffix(uncovered)}"
    )
    dropped = {
        **dropped_report,
        **{
            klass: {"count": count, "reason": reasons[klass], "arcs": class_arcs}
            for klass, (count, class_arcs) in twinless.items()
        },
    }
    error.details = {"sdf": {"dropped": dict(sorted(dropped.items()))}}
    if list(uncovered):
        error.details["sdf"]["cond_wrapper_uncovered"] = list(uncovered)
    return error


def _uncovered_suffix(uncovered: Sequence[dict[str, str]]) -> str:
    """The message's account of the instances the conditional-path wrapper
    (issue #11246) could not carry: the first three by instance, then how
    many more; empty when there are none."""
    entries = list(uncovered)
    if not entries:
        return ""
    shown = "; ".join(
        f"{entry['instance'] or '<root>'} ({entry['celltype']}): {entry['reason']}"
        for entry in entries[:3]
    )
    more = f"; and {len(entries) - 3} more" if len(entries) > 3 else ""
    return (
        " The conditional-path wrapper (issue #11246), which carries an "
        "instance's COND-wrapped delays through a generated specify wrapper, "
        f"did not apply to {len(entries)} instance(s): {shown}{more}."
    )
