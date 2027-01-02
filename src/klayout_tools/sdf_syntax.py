"""Structural SDF scanning and exact time-unit parsing for producers and consumers."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from decimal import Decimal, InvalidOperation

from ._text import read_text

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


#: An SDF real number's digits, decimal or exponent form.
_MAGNITUDE = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_MAGNITUDE_RE = re.compile(_MAGNITUDE)
#: ``rvalue`` and ``rtriple`` members as written. The sign is its own token,
#: so Icarus accepts ``+ 4`` as it does ``+4``.
NUMBER = rf"(?:[+-]\s*)?{_MAGNITUDE}"
#: One signed number written as a single token, which ``Decimal`` reads.
SIGNED_NUMBER_RE = re.compile(rf"[+-]?{_MAGNITUDE}")
#: An ``rvalue`` or ``rtriple`` body: ``()``, ``(4.4)``, ``(1:2:3)``, ``(::)``.
VALUE_BODY_RE = re.compile(
    rf"\s*({NUMBER})?\s*(?::\s*({NUMBER})?\s*:\s*({NUMBER})?\s*)?"
)
_CELL_RE = re.compile(r"\(\s*CELL\b", re.IGNORECASE)
_DELAY_RE = re.compile(r"\(\s*DELAY\b", re.IGNORECASE)
_INTERCONNECT_RE = re.compile(r"\(\s*INTERCONNECT\b", re.IGNORECASE)
_INSTANCE_RE = re.compile(r"\(\s*INSTANCE\b", re.IGNORECASE)
# mask_syntax replaces escaped characters with identifier characters and
# comments with spaces. A divider can have whitespace on either side.
_PORT_COMPONENT = r"[A-Za-z0-9_$]+(?:\s*\[\s*[0-9]+\s*\])*"
_PORT_PATH = rf"{_PORT_COMPONENT}(?:\s*[./]\s*{_PORT_COMPONENT})*"
_INTERCONNECT_PORTS = re.compile(rf"\s+({_PORT_PATH})\s+({_PORT_PATH})\s*")
#: An escaped character, kept, or the whitespace a path can have at a divider.
_PATH_SPACE = re.compile(r"(\\.)|\s+", re.DOTALL)


def is_value_list(syntax: str, start: int, end: int) -> bool:
    """Whether the clause at ``syntax[start:end]`` is an SDF value list --
    ``(4.4)``, ``(1:2:3)``, ``(::)`` -- or a parenthesized group of them
    (``((1:2:3) (4:5:6))``). A port spec never is: its body names a port."""
    if VALUE_BODY_RE.fullmatch(syntax, start + 1, end - 1):
        return True
    children = list(child_clauses(syntax, start + 1))
    bounds = [start + 1, *(edge for child in children for edge in child), end - 1]
    gaps = (syntax[lo:hi] for lo, hi in zip(bounds[::2], bounds[1::2], strict=True))
    return (
        bool(children)
        and not any(gap.strip() for gap in gaps)
        and all(
            VALUE_BODY_RE.fullmatch(syntax, child + 1, child_end - 1)
            for child, child_end in children
        )
    )


def delay_is_zero(delay_text: str) -> bool:
    """Whether every number in ``delay_text`` -- the value lists of one SDF
    delay entry, comments already masked -- is zero, whatever
    ``min:typ:max`` member or corner a simulator would select. A value list
    that carries no number at all annotates nothing and is zero by the same
    reasoning.
    """
    # A sign cannot change whether a number is zero, so only digits are read.
    return all(Decimal(value) == 0 for value in _MAGNITUDE_RE.findall(delay_text))


def _entry_is_delayed(syntax: str, head_start: int, entry_end: int) -> bool | None:
    """Classify the operands after the INTERCONNECT keyword. Return None
    unless two port names are followed by readable value lists alone."""
    values = list(child_clauses(syntax, head_start))
    if not values or not all(is_value_list(syntax, *value) for value in values):
        return None
    if not _INTERCONNECT_PORTS.fullmatch(syntax, head_start, values[0][0]):
        return None
    ends = [end for _, end in values]
    starts = [start for start, _ in values[1:]] + [entry_end - 1]
    stray = any(syntax[lo:hi].strip() for lo, hi in zip(ends, starts, strict=True))
    if stray:
        return None
    return not delay_is_zero(syntax[values[0][0] : entry_end - 1])


def _interconnect_entries(syntax: str) -> Iterator[tuple[int | None, int, int]]:
    """``(cell, operands, end)`` of every ``INTERCONNECT`` delay entry of a
    :func:`mask_syntax` text: the offset of the enclosing ``CELL`` (``None``
    at the annotation root), the offset just past the keyword, and the
    entry's end.

    Walks ``(DELAY ...)`` -> ``(ABSOLUTE|INCREMENT ...)`` structurally --
    inside each ``CELL`` and at the annotation root, the two places a retained
    delay can sit -- so an ``INTERCONNECT`` inside a comment or a quoted
    ``CELLTYPE`` is not an entry.
    """
    delays: list[tuple[int | None, int]] = []
    for start, _ in file_clauses(syntax):
        if _CELL_RE.match(syntax, start):
            delays.extend(
                (start, child)
                for child, _ in child_clauses(syntax, start + 1)
                if _DELAY_RE.match(syntax, child)
            )
        elif _DELAY_RE.match(syntax, start):
            delays.append((None, start))
    for cell, delay in delays:
        for group, _ in child_clauses(syntax, delay + 1):
            for entry, entry_end in child_clauses(syntax, group + 1):
                if match := _INTERCONNECT_RE.match(syntax, entry):
                    yield cell, match.end(), entry_end


def interconnect_endpoints(text: str) -> Iterator[tuple[str, tuple[str, str] | None]]:
    """``(instance, endpoints)`` of every entry
    :func:`interconnect_delay_counts` counts in ``text``, in file order.

    ``instance`` is the enclosing ``CELL``'s ``INSTANCE`` path, empty for the
    design's own. ``endpoints`` are the two port paths, or ``None`` when the
    entry does not name two. Paths keep their backslash escapes and lose the
    comments and whitespace SDF allows around a divider.
    """
    syntax = mask_syntax(text)
    names = mask_comments(text)

    def path(start: int, end: int) -> str:
        return _PATH_SPACE.sub(r"\1", names[start:end])

    instances: dict[int | None, str] = {None: ""}
    for cell, operands, end in _interconnect_entries(syntax):
        if cell is not None and cell not in instances:
            instances[cell] = next(
                (
                    path(match.end(), child_end - 1)
                    for child, child_end in child_clauses(syntax, cell + 1)
                    if (match := _INSTANCE_RE.match(syntax, child))
                ),
                "",
            )
        values = syntax.find("(", operands, end)
        ports = _INTERCONNECT_PORTS.fullmatch(
            syntax, operands, end - 1 if values < 0 else values
        )
        yield (
            instances[cell],
            None if ports is None else (path(*ports.span(1)), path(*ports.span(2))),
        )


def interconnect_delay_counts(text: str) -> tuple[int, int, int]:
    """``(total, non_zero, unclassified)`` over the ``INTERCONNECT`` delay
    entries of ``text``: how many the file carries, how many of those carry a
    non-zero delay at any corner (:func:`delay_is_zero` inverted), and how
    many could not be read either way.

    Reads the value lists of the entries :func:`_interconnect_entries` walks:
    never their endpoint names, whose bit-select digits are not delays.
    """
    syntax = mask_syntax(text)
    found = [
        _entry_is_delayed(syntax, operands, end)
        for _, operands, end in _interconnect_entries(syntax)
    ]
    return len(found), found.count(True), found.count(None)


def interconnect_delays(paths: list[str]) -> dict[str, int] | None:
    """:func:`interconnect_delay_counts` summed over the files ``paths``, as
    the ``{"total", "non_zero", "unclassified"}`` object both reports carry
    (issue #11383). An all-zero population is timing-empty however many
    entries it has, and this is what makes ``0 of N`` visible in the JSON.
    ``None`` when a file cannot be read: a partial sum would pass for a
    whole one."""
    counts = [0, 0, 0]
    for path in paths:
        text = read_text(path)
        if text is None:
            return None
        counts = [
            a + b for a, b in zip(counts, interconnect_delay_counts(text), strict=True)
        ]
    return dict(zip(("total", "non_zero", "unclassified"), counts, strict=True))


def mask_comments(text: str) -> str:
    """``text`` with each comment blanked and every other character, offsets
    included, unchanged."""

    def mask(match: re.Match[str]) -> str:
        value = match.group()
        return " " * len(value) if value.startswith("/") else value

    return _SDF_LITERAL.sub(mask, text)


def mask_syntax(text: str) -> str:
    def mask(match: re.Match[str]) -> str:
        value = match.group()
        if value.startswith('"'):
            return '"' + "x" * (len(value) - 2) + '"'
        if value.startswith("\\"):
            return "xx"
        return " " * len(value)

    return _SDF_LITERAL.sub(mask, text)


#: How much of a file :func:`header_syntax` masks before looking for the
#: first ``CELL``; doubled until one is in reach.
_HEADER_CHUNK = 4096


def header_syntax(text: str) -> str:
    """:func:`mask_syntax` of ``text`` up to its first ``(CELL``: the header
    clauses, at their offsets in ``text``.

    The header is a few lines of a file that can run to hundreds of megabytes,
    so the file is masked a prefix at a time. Each prefix ends where a literal
    begins, which makes its mask the file's own up to there, and a ``(CELL``
    is taken only when the prefix also holds the character after it, so it is
    the first one the whole file's mask has.
    """
    size = _HEADER_CHUNK
    for literal in _SDF_LITERAL.finditer(text):
        if literal.start() < size:
            continue
        syntax = mask_syntax(text[: literal.start()])
        cell = _CELL_RE.search(syntax)
        if cell is not None and cell.end() < len(syntax):
            return syntax[: cell.start()]
        size = 2 * literal.start()
    syntax = mask_syntax(text)
    cell = _CELL_RE.search(syntax)
    return syntax if cell is None else syntax[: cell.start()]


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
