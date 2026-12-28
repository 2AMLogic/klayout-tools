"""The SDF side of the conditional-path wrapper (issue #11246): which
``CELL`` blocks the #9513 refusal would stop, and the ``COND``-wrapped
``IOPATH`` entries in them, read as exactly what a wrapper can carry.

A :class:`_Cell` is a ``CELL`` with a delay-bearing ``COND`` entry on an arc
that has no delay-bearing unconditional twin -- the cells
:mod:`functional_verification_sdf_cond_twin` refuses -- holding the twinless
entries as :class:`_Entry` objects: condition text, ports as written, the
arc as the twin test normalizes it, and the delay operands as Verilog
path-delay texts. An operand form the wrapper does not carry (an
edge-qualified port, a bit-select, an empty triple member, more than rise
and fall) leaves ``delays`` ``None``; whether the ``CELL`` is otherwise
``bare`` (an unconditional ``IOPATH`` with delay operands beside the
conditional ones) or not ``clean`` (a ``CONDELSE``, an ``INCREMENT`` or a
non-``IOPATH`` delay entry) is recorded beside, with how many ``CELL`` blocks
name its instance, so
:mod:`functional_verification_sdf_cond_wrapper` can refuse it with a reason.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from typing import NamedTuple

from . import sdf_syntax
from .functional_verification_sdf import (
    _SDF_DELAY_NUMBER_RE,
    _SDF_IOPATH_HEAD_RE,
    _sdf_cell_celltype,
    _sdf_cell_delay_spans,
    _sdf_iopath_arc,
    _sdf_top_level_clauses,
)
from .functional_verification_sdf_cond_twin import (
    _sdf_cond_wrapped_iopath,
    _sdf_twin_arc,
)
from .functional_verification_sdf_steps import _SDF_COND_IOPATH_RE, _empty_iopath_arc
from .functional_verification_sdf_unit_syntax import _sdf_matching_paren, _sdf_syntax

_SDF_INSTANCE_RE = re.compile(r"\(\s*INSTANCE\b([^)]*)\)")
_SDF_ABSOLUTE_RE = re.compile(r"\(\s*ABSOLUTE\b")
_SDF_CONDELSE_RE = re.compile(r"\(\s*CONDELSE\b")
_UNITS_FS = (
    (10**15, "s"),
    (10**12, "ms"),
    (10**9, "us"),
    (10**6, "ns"),
    (10**3, "ps"),
    (1, "fs"),
)


class _Entry(NamedTuple):
    """One ``COND``-wrapped ``IOPATH`` entry: its condition text, its ports
    as written, the arc as the #9513 twin test normalizes it, and its delay
    operands as Verilog path-delay texts (one, or rise and fall; each a
    number or a full ``min:typ:max``) -- ``None`` for a form the wrapper
    does not carry."""

    condition: str
    source: str
    target: str
    arc: tuple[str, str] | None
    delays: tuple[str, ...] | None


class _Cell(NamedTuple):
    """An SDF ``CELL`` with twinless delay-bearing ``COND`` entries: where it
    starts in the text, what it names, those entries, whether a
    delay-bearing unconditional ``IOPATH`` sits beside them, whether every
    other delay entry is a form the wrapper can leave alone, and how many
    ``CELL`` blocks of the file, this one included, name its instance."""

    start: int
    celltype: str
    instance: str
    entries: tuple[_Entry, ...]
    bare: bool
    clean: bool
    blocks: int


def _rvalue(text: str) -> str | None:
    """One SDF delay operand as a Verilog path-delay text: ``0.022``,
    ``(0.022)`` and ``(0.020:0.022:0.024)`` (also ``22e-3``) become
    ``0.022`` and ``0.020:0.022:0.024``; an empty member or any other
    spelling is ``None``."""
    value = text.strip()
    if value.startswith("(") and value.endswith(")"):
        value = value[1:-1]
    parts = [part.strip() for part in value.split(":")]
    if len(parts) not in (1, 3) or not all(
        _SDF_DELAY_NUMBER_RE.fullmatch(part) for part in parts
    ):
        return None
    return ":".join(format(Decimal(part), "f") for part in parts)


def _rvalues(region: str) -> tuple[str, ...] | None:
    """The delay operands after an ``IOPATH``'s two ports: one or two
    parenthesized or bare numbers, else ``None``."""
    found: list[str | None] = []
    position = 0
    while position < len(region):
        if region[position].isspace():
            position += 1
            continue
        end = position
        if region[position] == "(":
            end = _sdf_matching_paren(region, position) + 1
        else:
            while end < len(region) and not region[end].isspace():
                end += 1
        found.append(_rvalue(region[position:end]))
        position = end
    if len(found) not in (1, 2) or not all(value is not None for value in found):
        return None
    return tuple(value for value in found if value is not None)


def _cond_entry(raw: str) -> _Entry | None:
    """A ``COND``-wrapped ``IOPATH`` entry as an :class:`_Entry` -- ``None``
    when it carries no delay operand at all (nothing to carry; the existing
    passes handle it). An edge-qualified port or a bit-select leaves
    ``delays`` ``None``."""
    inner = _sdf_cond_wrapped_iopath(raw)
    head = _SDF_IOPATH_HEAD_RE.match(inner.lstrip()) if inner else None
    if inner is None or head is None:
        return None
    region = inner[head.end() : _sdf_matching_paren(inner, 0)].strip()
    if not region:
        return None
    source, target = head.group("edge_src") or head.group("src"), head.group("dst")
    exact = head.group("edge_src") is None and "[" not in source + target
    condition = _SDF_COND_IOPATH_RE.match(raw.lstrip())
    return _Entry(
        condition[1].strip() if condition else "",
        source,
        target,
        _sdf_iopath_arc(inner),
        _rvalues(region) if exact else None,
    )


def _kind(raw: str) -> str:
    """What a delay entry is: ``cond`` (a ``COND``-wrapped ``IOPATH``),
    ``condelse``, ``empty`` (an ``IOPATH`` with no delay operands, which the
    ``iopath_empty_delay`` pass removes), ``bare`` (one with operands), or
    ``other``."""
    if _sdf_cond_wrapped_iopath(raw) is not None:
        return "cond"
    if _SDF_CONDELSE_RE.match(raw.lstrip()):
        return "condelse"
    if _sdf_iopath_arc(raw) is None:
        return "other"
    return "empty" if _empty_iopath_arc(raw) is not None else "bare"


def _instance(text: str, cell_start: int) -> str:
    match = _SDF_INSTANCE_RE.search(
        text, cell_start, _sdf_matching_paren(text, cell_start)
    )
    return match[1].strip() if match else ""


def _spelling_key(spelling: str) -> str:
    """An ``INSTANCE`` spelling without its escapes or comments, under which
    every spelling of one instance is counted."""
    return _sdf_syntax(spelling.replace("\\", "")).strip()


def _blocks_naming(text: str) -> Counter[str]:
    """How many ``CELL`` blocks name each instance. A comment beside the
    name or an escaped spelling of it does not make it another instance."""
    return Counter(_spelling_key(match[1]) for match in _SDF_INSTANCE_RE.finditer(text))


def _cond_cells(text: str) -> list[_Cell]:
    """Every ``CELL`` of ``text`` with a delay-bearing ``COND`` entry on an
    arc that has no delay-bearing unconditional twin (a cell the #9513
    refusal would stop), in file order."""
    found: list[_Cell] = []
    named = _blocks_naming(text)
    for cell in re.finditer(r"\(CELL\b", text):
        spans = _sdf_cell_delay_spans(text, cell.start())
        if spans is None:
            continue
        absolute = True
        raws: list[str] = []
        for type_start, type_end in spans[1]:
            absolute &= _SDF_ABSOLUTE_RE.match(text, type_start) is not None
            raws.extend(
                text[start:end]
                for start, end in _sdf_top_level_clauses(
                    text, type_start + 1, type_end - 1
                )
            )
        kinds = [_kind(raw) for raw in raws]
        entries = [
            entry
            for raw, kind in zip(raws, kinds, strict=True)
            if kind == "cond" and (entry := _cond_entry(raw)) is not None
        ]
        if not entries:
            continue
        twins = {arc for raw in raws if (arc := _sdf_twin_arc(raw)) is not None}
        twinless = tuple(entry for entry in entries if entry.arc not in twins)
        if twinless:
            instance = _instance(text, cell.start())
            found.append(
                _Cell(
                    cell.start(),
                    _sdf_cell_celltype(text, cell.start()) or "",
                    instance,
                    twinless,
                    "bare" in kinds,
                    absolute
                    and not any(kind in ("condelse", "other") for kind in kinds),
                    named[_spelling_key(instance)],
                )
            )
    return found


def _carried(raw: str) -> bool:
    """Whether a delay entry is a ``COND``-wrapped ``IOPATH`` with delay
    operands -- one a wrapper carries out of the annotation copy."""
    return _cond_entry(raw) is not None


def _precision(unit: str, operands: Sequence[str] = ()) -> tuple[str, str] | None:
    """``(timeunit, timeprecision)`` of a wrapper: the SDF's ``TIMESCALE``
    unit, and a thousandth of it (never finer than ``1fs``), refined until it
    represents every member of the delay ``operands`` exactly. ``None`` when
    one is negative or finer than ``1fs``, so no precision can."""
    parsed = sdf_syntax.parse_time_unit(unit)
    assert parsed is not None, unit
    amount, unit_fs = parsed
    finer = max(unit_fs // 1000, 1)
    for operand in operands:
        for member in operand.split(":"):
            value = Fraction(member) * unit_fs
            if value < 0 or value.denominator != 1:
                return None
            while value.numerator % finer:
                finer //= 10
    for step, name in _UNITS_FS:
        if finer % step == 0 and finer // step in (1, 10, 100):
            return amount, f"{finer // step}{name}"
    raise AssertionError(finer)  # pragma: no cover - every multiple of 1fs matches
