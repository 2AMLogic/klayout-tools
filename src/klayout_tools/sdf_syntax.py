"""Structural SDF scanning and exact time-unit parsing for producers and consumers."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation

#: A time unit with its ``1``/``10``/``100`` multiplier, in any spacing or
#: case, optionally followed by a precision: a Verilog `` `timescale ``
#: argument, or an SDF header written ``(TIMESCALE 1ns/1ps)``.
_TIME_SUFFIX = r"(?:ms|us|ns|ps|fs|s)"
_MULTIPLIER = r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?"
_TIME_UNIT_RE = re.compile(
    rf"({_MULTIPLIER})\s*({_TIME_SUFFIX})(?:\s*/\s*({_MULTIPLIER})\s*{_TIME_SUFFIX})?",
    re.IGNORECASE,
)

#: Each unit's length in femtoseconds, the finest unit either format knows.
_UNIT_FS = {"s": 10**15, "ms": 10**12, "us": 10**9, "ns": 10**6, "ps": 10**3, "fs": 1}

# Mask lexemes that may contain parentheses or apparent keywords. Offsets in
# the mask still index the original text, including quoted CELLTYPE values.
_PAREN = re.compile(r"[()]")
_SDF_LITERAL = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/|\\.', re.DOTALL)
TIMESCALE_RE = re.compile(r"\(\s*TIMESCALE\b([^)]*)\)", re.IGNORECASE)
_SDF_DELAYFILE_RE = re.compile(r"\(\s*DELAYFILE\b", re.IGNORECASE)


def mask_syntax(text: str) -> str:
    def mask(match: re.Match[str]) -> str:
        value = match.group()
        if value.startswith('"'):
            return '"' + "x" * (len(value) - 2) + '"'
        if value.startswith("\\"):
            return "xx"
        return " " * len(value)

    return _SDF_LITERAL.sub(mask, text)


def _integral_multiplier(written: str) -> int | None:
    """Read an exact positive integer, including SDF real-number spellings."""
    try:
        value = Decimal(written)
    except InvalidOperation:
        return None
    # Limit expansion of an exponent beyond the simulator's real-number range.
    if "e" in written.lower() and value.adjusted() > sys.float_info.max_10_exp:
        return None
    integral = value.to_integral_value()
    if value <= 0 or value != integral:
        return None
    try:
        return int(format(integral, "f"))
    except ValueError:  # Python's limit on integer string conversions.
        return None


def parse_time_unit(unit: str) -> tuple[str, int] | None:
    """``("<multiplier><unit>", length in femtoseconds)``, or ``None`` when
    ``unit`` is not a positive time unit."""
    match = _TIME_UNIT_RE.fullmatch(unit.strip())
    if match is None:
        return None
    amount = _integral_multiplier(match[1])
    if amount is None or (
        match[3] is not None and _integral_multiplier(match[3]) is None
    ):
        return None
    unit = match[2].lower()
    return f"{amount}{unit}", amount * _UNIT_FS[unit]


def clause_end(text: str, open_index: int) -> int | None:
    """Index just past the clause opening at ``text[open_index]``, or ``None``
    when its parentheses never balance (the simulator reports that).

    Visit each closing parenthesis and count the opening parentheses since
    the previous one. On a synthetic 70 MB, 400k-cell file, scanning three
    clauses per cell took 2 s compared with 16 s for a per-character loop,
    where one existing pass over it takes 7 s. A running total per window
    cannot replace it: the depth can return to zero and rise again inside one
    window.
    """
    depth, previous = 1, open_index
    while True:
        close = text.find(")", previous + 1)
        if close < 0:
            return None
        depth += text.count("(", previous + 1, close)
        if depth == 1:
            return close + 1
        depth, previous = depth - 1, close


def child_clauses(syntax: str, position: int) -> Iterator[tuple[int, int]]:
    """Walk direct child clauses from just inside the parent's opening paren."""
    while (paren := _PAREN.search(syntax, position)) and paren[0] == "(":
        end = clause_end(syntax, paren.start())
        if end is None:
            return
        yield paren.start(), end
        position = end


def file_clauses(syntax: str) -> Iterator[tuple[int, int]]:
    if delayfile := _SDF_DELAYFILE_RE.search(syntax):
        yield from child_clauses(syntax, delayfile.end())
