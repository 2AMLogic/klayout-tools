"""Report Icarus IOPATH overwrites and optionally bound scalar cell delays.

A bound selects one corner member of each ABSOLUTE delay, then takes the
minimum (min corner) or maximum (typ/max) independently for each transition.
Entries compete only within their CELL. A model rewrite, on the other hand,
must be safe at every instance of the cell type.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from pathlib import Path
from typing import Any

from . import sdf_syntax
from .functional_verification_sdf import _SDF_IOPATH_HEAD_RE
from .functional_verification_sdf_bound_model import (
    Arc,
    Edit,
    ModelArc,
    index_model_arcs,
)
from .functional_verification_sdf_cond_entries import _instance_key
from .functional_verification_sdf_cond_model import _ConditionError, parse_condition
from .functional_verification_sdf_cond_twin import _arc_record
from .functional_verification_sdf_cond_wrapper import (
    _edited,
    _read_sources,
    _rewrite_source,
)
from .functional_verification_sdf_unit_syntax import (
    _SDF_CELL_RE,
    _SDF_DELAY_RE,
    _sdf_cell_target,
    _sdf_is_bare_wrapper,
)

_BOUND = "iopath_bounded"
_OVERWRITTEN = "iopath_overwritten"
BOUND_REASONS = {
    _OVERWRITTEN: "Unconditional ABSOLUTE IOPATH entries in one CELL assigned different"
    " delays to the same plain model path at the selected corner. Icarus applied "
    "the entries in file order. Count is the number of affected CELL arcs.",
    _BOUND: "options.sdf.bound_iopaths represented each listed CELL arc with one "
    "per-transition delay bound. State and input-edge dependence are lost. "
    "Count is the number of affected CELL arcs.",
}

_ABSOLUTE = re.compile(r"\(\s*ABSOLUTE\b", re.I)
_IOPATH = re.compile(_SDF_IOPATH_HEAD_RE.pattern, re.I)
_HAS_PATH = re.compile(r"\(\s*IOPATH\b", re.I)
_CONDITIONAL = re.compile(
    r"\(\s*(COND|CONDELSE)\b(.*?)\s*(\(\s*IOPATH\b.*\))\s*\)", re.I | re.S
)
_VALUE = re.compile(r"\s*\(([^()]*)\)")
_CORNER = {"min": 0, "typ": 1, "max": 2}


def _delays(text: str, corner: str) -> tuple[Decimal | None, ...] | None:
    """Read scalar or min:typ:max values at this corner, without float rounding."""
    values = []
    pos = 0
    while match := _VALUE.match(text, pos):
        operand = sdf_syntax.VALUE_BODY_RE.fullmatch(match[1])
        if operand is None:
            return None
        member = operand[1 + _CORNER[corner]] if ":" in match[1] else operand[1]
        # () keeps the existing value of this transition. A triple with a
        # missing selected member is an Icarus diagnostic: preserve it.
        if member is None and ":" in match[1]:
            return None
        try:
            values.append(Decimal("".join(member.split())) if member else None)
        except InvalidOperation:
            return None
        pos = match.end()
    if text[pos:].strip() or len(values) not in (1, 2, 3, 6, 12):
        return None
    return tuple(values * 2 if len(values) == 1 else values)


@dataclass
class _Entry:
    start: int
    end: int
    delays: tuple[Decimal | None, ...] | None
    bare: bool
    foldable: bool


def _condition_ok(wrapper: re.Match[str] | None, inputs: set[str]) -> bool:
    if wrapper is None:
        return True
    condition = wrapper[2].strip()
    if wrapper[1].upper() == "CONDELSE":
        return not condition
    try:
        parse_condition(condition, inputs)
    except _ConditionError:
        return False
    return True


def _entry_groups(
    text: str,
    syntax: str,
    groups: list[tuple[int, int]],
    cell: str,
    models: dict[Arc, ModelArc],
    corner: str,
    enabled: bool,
) -> tuple[dict[Arc, list[_Entry]], bool]:
    """Group entries by exact terminals. Flag unreadable paths that might alias one."""
    entries = defaultdict(list)
    known = True
    for start, _ in groups:
        absolute = bool(_ABSOLUTE.match(syntax, start))
        for lo, hi in sdf_syntax.child_clauses(syntax, start + 1):
            if not enabled and not _IOPATH.match(syntax, lo, hi):
                continue
            if not _HAS_PATH.search(syntax, lo, hi):
                continue
            raw = sdf_syntax.mask_comments(text[lo:hi])
            wrapper = _CONDITIONAL.fullmatch(raw)
            path = wrapper[3] if wrapper else raw
            head = _IOPATH.match(path)
            if head is None:
                known = False
                continue
            src, dst = head["edge_src"] or head["src"], head["dst"]
            arc = cell, src, dst
            if arc not in models:
                # A bit-select/escape may refer to a model arc under another
                # spelling. Never install a type-wide rewrite on that evidence.
                known &= not any(ch in src + dst for ch in "[\\")
                continue
            model = models[arc]
            delays = _delays(path[head.end() : -1], corner)
            unqualified = head["edge_src"] is None
            entries[arc].append(
                _Entry(
                    lo,
                    hi,
                    delays,
                    absolute and wrapper is None and unqualified,
                    absolute
                    and (unqualified or bool(model.edits))
                    and _condition_ok(wrapper, model.inputs),
                )
            )
    return entries, known


@dataclass
class _Plan:
    arc: Arc
    conflict: bool
    edits: list[Edit]
    merged: bool


def _expand_transitions(values: tuple[Decimal, ...], width: int) -> tuple[Decimal, ...]:
    """Icarus module-path transition order for fully specified mixed layouts."""
    if len(values) <= 3:
        rise, fall = values[:2]
        # With two operands Icarus uses rise for 0->Z and fall for 1->Z.
        # With a third operand both get the explicit turn-off delay.
        lo_z, hi_z = (values[2], values[2]) if len(values) == 3 else (rise, fall)
        values = (rise, fall, lo_z, rise, hi_z, fall)
    if width == 12 and len(values) == 6:
        up, down, lo_z, z_hi, hi_z, z_lo = values
        values += (
            min(up, lo_z),
            max(up, z_hi),
            min(down, hi_z),
            max(down, z_lo),
            max(lo_z, hi_z),
            min(z_hi, z_lo),
        )
    return values


def _align_transitions(entries: list[_Entry]) -> None:
    widths = {len(e.delays) for e in entries if e.delays is not None}
    if len(widths) <= 1:
        return
    width = 12 if 12 in widths else 6
    for entry in entries:
        if entry.delays is not None:
            defined = tuple(v for v in entry.delays if v is not None)
            if len(defined) == len(entry.delays):
                entry.delays = _expand_transitions(defined, width)
            else:
                # An unassigned slot inherits from the existing path.
                # Preserve the original layout when that value is unknown.
                entry.foldable = False


def _plan(
    arc: Arc, entries: list[_Entry], model: ModelArc, corner: str, fold: bool
) -> _Plan:
    """Plan one CELL arc. Every touching entry must be understood before folding."""
    _align_transitions(entries)
    bare = {e.delays for e in entries if e.bare and e.delays is not None}
    conflict = (
        model.plain
        and len(bare) > 1
        and any(len(set(column) - {None}) > 1 for column in zip_longest(*bare))
    )
    plan = _Plan(arc, conflict, [], False)
    if not fold or not model.boundable:
        return plan
    if not (conflict or model.edits or any(not e.bare for e in entries)):
        return plan
    delays = [e.delays for e in entries if e.delays is not None and e.foldable]
    if len(delays) != len(entries) or len({len(d) for d in delays}) != 1:
        return plan
    bound = min if corner == "min" else max
    columns = [
        [v for v in column if v is not None] for column in zip(*delays, strict=True)
    ]
    if not all(columns):
        return plan
    operands = " ".join(f"({bound(column)})" for column in columns)
    _, src, dst = arc
    first, *rest = entries
    plan.edits = [(first.start, first.end, f"(IOPATH {src} {dst} {operands})")]
    plan.edits.extend((e.start, e.end, None) for e in rest)
    plan.merged = len(entries) > 1
    return plan


def _cell_groups(
    syntax: str, cell_start: int, wrappers: list[tuple[int, int]]
) -> list[tuple[int, int]]:
    delays = [
        span
        for span in sdf_syntax.child_clauses(syntax, cell_start + 1)
        if _SDF_DELAY_RE.match(syntax, span[0])
    ]
    groups = [
        group
        for start, _ in delays
        for group in sdf_syntax.child_clauses(syntax, start + 1)
    ]
    if len(groups) > 1:
        # Folding across groups can empty an ABSOLUTE or its enclosing DELAY.
        # Visit children before parents once all per-instance edits are known.
        wrappers.extend(groups)
        wrappers.extend(delays)
    return groups


def _bounded_text(
    text: str, syntax: str, edits: list[Edit], wrappers: list[tuple[int, int]]
) -> str:
    changes = {edit[0]: edit for edit in edits}
    for start, end in wrappers:
        children = list(sdf_syntax.child_clauses(syntax, start + 1))
        if children and all(changes.get(lo) == (lo, hi, None) for lo, hi in children):
            if _sdf_is_bare_wrapper(text, (start, end), children):
                for lo, _ in children:
                    del changes[lo]
                changes[start] = (start, end, None)
    return _edited(text, list(changes.values()))


def _cells(
    text: str, syntax: str, by_cell: dict[str, set[Arc]]
) -> Iterator[tuple[int, str, str]]:
    for start, end in sdf_syntax.file_clauses(syntax):
        if _SDF_CELL_RE.match(syntax, start):
            cell, instance = _sdf_cell_target(text, syntax, start, end)
            if cell and cell in by_cell:
                yield start, cell, _instance_key(instance)


def _plans(
    text: str,
    syntax: str,
    models: dict[Arc, ModelArc],
    corner: str,
    enabled: bool,
) -> tuple[list[_Plan], set[Arc], list[tuple[int, int]]]:
    """Collect candidates and veto type-wide edits unsafe at any instance."""
    plans = []
    wrappers: list[tuple[int, int]] = []
    blocked: set[Arc] = set()
    by_cell = defaultdict(set)
    for arc in models:
        by_cell[arc[0]].add(arc)
    cells = _cells(text, syntax, by_cell)
    # Repeated CELLs and wildcard INSTANCEs can annotate the same instance
    # in file order. Only bound a CELL whose entries stand on their own.
    targets: Counter[tuple[str, str]] = Counter()
    if enabled:
        candidate_cells = list(cells)
        targets.update((cell, instance) for _, cell, instance in candidate_cells)
        cells = iter(candidate_cells)
    for start, cell, instance in cells:
        unique = targets[cell, instance] == 1 and (cell, "*") not in targets
        groups = _cell_groups(syntax, start, wrappers)
        entries, known = _entry_groups(
            text, syntax, groups, cell, models, corner, enabled
        )
        if not known:
            blocked.update(by_cell[cell])
        for arc, paths in entries.items():
            plan = _plan(arc, paths, models[arc], corner, unique and known)
            if models[arc].edits and not plan.edits:
                blocked.add(arc)
            if plan.edits or plan.conflict:
                plans.append(plan)
    return plans, blocked, wrappers


def _report_class(
    klass: str,
    counts: Counter[Arc],
    dropped: dict[str, int],
    dropped_arcs: dict[str, list[dict[str, str]]],
) -> None:
    if counts:
        dropped[klass] = counts.total()
        dropped_arcs[klass] = [_arc_record(arc) for arc in sorted(counts)]


def _rewrite_models(
    sources: list[str],
    pairs: list[tuple[int, str, str]],
    models: dict[Arc, ModelArc],
    rewritten: set[Arc],
    output_dir: str,
) -> list[str]:
    by_source: dict[int, list[Edit]] = defaultdict(list)
    for arc in rewritten:
        model = models[arc]
        by_source[model.source_index].extend(model.edits)
    copies = list(sources)
    for index, edits in by_source.items():
        copies[pairs[index][0]] = _rewrite_source(pairs, index, edits, output_dir)
    return copies


def prepare_iopath_bounds(
    sdf: dict[str, Any],
    path: str,
    sources: list[str],
    output_dir: str,
    dropped: dict[str, int],
    dropped_arcs: dict[str, list[dict[str, str]]],
) -> tuple[str, list[str]]:
    """Record affected CELL arcs and return the files to use for annotation."""
    enabled = sdf.get("bound_iopaths", False)
    corner = sdf["corner"]
    if enabled:
        sdf["iopath_bound_report"] = {
            "bound": "min" if corner == "min" else "max",
            "merged_arcs": [],
            "rewritten_arcs": [],
        }
    if sdf["entries"] == "interconnect":
        return path, sources
    pairs = _read_sources(sources)
    models = index_model_arcs(pairs)
    if not models:
        return path, sources
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    syntax = sdf_syntax.mask_syntax(text)
    plans, blocked, wrappers = _plans(text, syntax, models, corner, enabled)
    applied = [
        p for p in plans if p.edits and not (models[p.arc].edits and p.arc in blocked)
    ]
    overwritten = Counter(p.arc for p in plans if p.conflict and not p.edits)
    _report_class(_OVERWRITTEN, overwritten, dropped, dropped_arcs)
    if not applied:
        return path, sources
    bounded = Counter(p.arc for p in applied)
    rewritten = {arc for arc in bounded if models[arc].edits}
    report = sdf["iopath_bound_report"]
    report["merged_arcs"] = [
        _arc_record(arc) for arc in sorted({p.arc for p in applied if p.merged})
    ]
    report["rewritten_arcs"] = [_arc_record(arc) for arc in sorted(rewritten)]
    _report_class(_BOUND, bounded, dropped, dropped_arcs)
    # A derived file from an earlier run can itself be a request input.
    # Use another build directory if the caller is reusing our destinations.
    model_dir = Path(output_dir, "klt_sdf_bound_models").resolve()
    destination = Path(output_dir, "klt_sdf_bounded.sdf")
    inputs = [Path(name).resolve() for name in [sdf.get("file", path), *sources]]
    if any(
        name == destination.resolve() or name.is_relative_to(model_dir)
        for name in inputs
    ):
        output_dir = tempfile.mkdtemp(prefix="klt_sdf_bounds_", dir=output_dir)
        destination = Path(output_dir, destination.name)
    destination.write_text(
        _bounded_text(
            text, syntax, [edit for p in applied for edit in p.edits], wrappers
        ),
        encoding="utf-8",
    )
    return str(destination), _rewrite_models(
        sources,
        pairs,
        models,
        rewritten,
        os.path.join(output_dir, "klt_sdf_bound_models"),
    )
