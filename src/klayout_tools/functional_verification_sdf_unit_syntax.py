"""Read SDF time units and retained delay targets, preserving original
identifiers, and the parenthesis matchers every SDF pass shares."""

from __future__ import annotations

import re
from typing import NamedTuple

from . import sdf_syntax
from .functional_verification_base import FunctionalVerificationError

_SDF_TIMESCALE_RE = sdf_syntax.TIMESCALE_RE
_children = sdf_syntax.child_clauses
_file_clauses = sdf_syntax.file_clauses
_parse_time_unit = sdf_syntax.parse_time_unit
_sdf_clause_end = sdf_syntax.clause_end
_sdf_syntax = sdf_syntax.mask_syntax

_SDF_DIVIDER = re.compile(r"\(\s*DIVIDER\s+([./])\s*\)", re.IGNORECASE)
_SDF_CELL_RE = re.compile(r"\(\s*CELL\b", re.IGNORECASE)
_SDF_DELAY_RE = re.compile(r"\(\s*DELAY\b", re.IGNORECASE)
_SDF_INTERCONNECT_RE = re.compile(r"\(\s*INTERCONNECT\b", re.IGNORECASE)
_SDF_CELLTYPE_RE = re.compile(r'\(\s*CELLTYPE\s*"([^"]*)"', re.IGNORECASE)
_SDF_INSTANCE_RE = re.compile(r"\(\s*INSTANCE\b\s*([^)]*?)\s*\)", re.IGNORECASE)


class _Target(NamedTuple):
    celltype: str | None
    instance: str | None
    divider: str
    interconnect: bool


def _unit_fs(unit: str) -> int:
    """A canonical unit's length in femtoseconds."""
    parsed = _parse_time_unit(unit)
    assert parsed is not None, unit
    return parsed[1]


def _same_time_unit(left: str, right: str) -> bool:
    """Whether two time units are the same length of time. ``1ns`` and
    ``1000ps`` are; ``10ps`` and ``1ns`` are not -- the multiplier is part of
    the unit."""
    parsed = (_parse_time_unit(left), _parse_time_unit(right))
    return (
        parsed[0] is not None and parsed[1] is not None and parsed[0][1] == parsed[1][1]
    )


def _sdf_timescale(text: str) -> str:
    """The SDF file's ``TIMESCALE`` unit as ``"<multiplier><unit>"``, or
    ``"1ns"`` when it has none (the SDF standard's default). Refuses a
    ``TIMESCALE`` that names no time unit: the unit of every delay in the
    file would be unknown."""
    unit = None
    for start, end in _file_clauses(text):
        if _SDF_CELL_RE.match(text, start):
            break
        match = _SDF_TIMESCALE_RE.fullmatch(text, start, end)
        if match:
            parsed = _header_unit(match[1].strip())
            if unit is not None and not _same_time_unit(unit, parsed):
                raise FunctionalVerificationError(
                    "options.sdf: conflicting TIMESCALE headers"
                )
            unit = parsed
    return unit or "1ns"


def _header_unit(written: str) -> str:
    parsed = _parse_time_unit(written)
    if parsed is None:
        raise FunctionalVerificationError(
            "options.sdf: cannot read the SDF's TIMESCALE "
            f"{written!r} as a time unit such as 1ns, 10ps or 100ps, so "
            "the unit of every delay in the file is unknown"
        )
    return parsed[0]


def _sdf_matching_paren(text: str, open_index: int) -> int:
    """Return the index of the ``)`` that closes the ``(`` at ``open_index``,
    balancing nested parens -- what ``functional_verification_sdf`` uses
    throughout instead of a regex, since an SDF ``(DELAY (ABSOLUTE ...))``
    clause nests arbitrarily and a non-greedy regex would truncate at the
    first inner ``)``.

    At a ``(`` -- every caller's case -- this is :func:`_sdf_clause_end`,
    whose ``str.find``/``str.count`` walk is several times faster on a
    large post-route SDF. Off a ``(`` the two answers differ, so the
    original character walk is kept for that case.
    """
    if open_index < len(text) and text[open_index] == "(":
        end = _sdf_clause_end(text, open_index)
        if end is not None:
            return end - 1
    else:
        depth = 0
        index = open_index
        while index < len(text):
            char = text[index]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    return index
            index += 1
    raise FunctionalVerificationError(
        "options.sdf: unbalanced parentheses while scanning the SDF file for "
        "bit-selected top-level-port INTERCONNECT entries (issue #1619) -- "
        "the file is not well-formed SDF"
    )


#: What a wrapper clause holds besides its child clauses: its keyword, plus
#: the ports of a ``PATHPULSE``.
_SDF_WRAPPER_HEAD_RE = re.compile(
    r"\(\s*(?:DELAY|ABSOLUTE|INCREMENT|PATHPULSE(?:PERCENT)?(?:\s+[^\s()]+){0,2})",
    re.IGNORECASE,
)


def _sdf_is_bare_wrapper(
    text: str, span: tuple[int, int], children: list[tuple[int, int]]
) -> bool:
    """Whether the clause at ``span`` is a recognized wrapper holding nothing
    but ``children``, blanks and comments. Cutting any other clause would
    hide a syntax error from Icarus and pass a malformed SDF (#12016)."""
    start, end = span
    syntax = _sdf_syntax(text[start:end])
    head = _SDF_WRAPPER_HEAD_RE.match(syntax)
    if head is None:
        return False
    cursor = head.end()
    for child_start, child_end in children:
        if syntax[cursor : child_start - start].strip():
            return False
        cursor = child_end - start
    return not syntax[cursor:-1].strip()


def _sdf_cell_target(
    text: str, syntax: str, start: int, end: int
) -> tuple[str | None, str]:
    """``(CELLTYPE, INSTANCE)`` of the ``CELL`` at ``[start:end]``. A
    ``CELL`` with no quoted ``CELLTYPE`` yields ``None``; an empty
    ``(INSTANCE)`` yields ``""``."""
    celltype = _SDF_CELLTYPE_RE.search(syntax, start, end)
    instance = _SDF_INSTANCE_RE.search(syntax, start, end)
    declared = text[slice(*celltype.span(1))] if celltype else None
    return declared, text[slice(*instance.span(1))] if instance else ""


def _delay_kinds(syntax: str, start: int, end: int) -> set[bool]:
    """An INTERCONNECT uses the annotator's unit. Other entries use the cell's."""
    return {
        _SDF_INTERCONNECT_RE.match(syntax, entry) is not None
        for delay in _SDF_DELAY_RE.finditer(syntax, start, end)
        for group, _ in _children(syntax, delay.end())
        for entry, _ in _children(syntax, group + 1)
    }


def _sdf_delay_targets(text: str, syntax: str) -> list[_Target]:
    """Targets with retained delays, including DELAYs at the annotation root."""
    targets: list[_Target] = []
    divider = "."
    for start, end in _file_clauses(syntax):
        if _SDF_CELL_RE.match(syntax, start):
            kinds = _delay_kinds(syntax, start, end)
            if kinds:
                cell = _sdf_cell_target(text, syntax, start, end)
                targets.extend(_Target(*cell, divider, kind) for kind in kinds)
        elif _SDF_DELAY_RE.match(syntax, start):
            targets.extend(
                _Target(None, None, divider, kind)
                for kind in _delay_kinds(syntax, start, end)
            )
        elif match := _SDF_DIVIDER.fullmatch(syntax, start, end):
            divider = match[1]
    return targets
