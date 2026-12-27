"""Structural SDF scanning and exact time-unit parsing for producers and consumers."""

from __future__ import annotations

import os
import re
import shutil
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


def _entry_is_delayed(syntax: str, entry: int, entry_end: int) -> bool | None:
    """Whether the ``INTERCONNECT`` entry at ``syntax[entry:entry_end]``
    carries a non-zero delay, or ``None`` when it is not the two port names
    followed by value lists and nothing else: an entry this module cannot
    read is never taken for a zero one."""
    values = list(child_clauses(syntax, entry + 1))
    if not values or not all(is_value_list(syntax, *value) for value in values):
        return None
    head = syntax[entry + 1 : values[0][0]].split()
    ends = [end for _, end in values]
    starts = [start for start, _ in values[1:]] + [entry_end - 1]
    stray = any(syntax[lo:hi].strip() for lo, hi in zip(ends, starts, strict=True))
    if len(head) != 3 or stray:
        return None
    return not delay_is_zero(syntax[values[0][0] : entry_end - 1])


def interconnect_delay_counts(text: str) -> tuple[int, int, int]:
    """``(total, non_zero, unclassified)`` over the ``INTERCONNECT`` delay
    entries of ``text``: how many the file carries, how many of those carry a
    non-zero delay at any corner (:func:`delay_is_zero` inverted), and how
    many could not be read either way.

    Walks ``(DELAY ...)`` -> ``(ABSOLUTE|INCREMENT ...)`` structurally on the
    masked text -- inside each ``CELL`` and at the annotation root, the two
    places a retained delay can sit -- so an ``INTERCONNECT`` inside a
    comment or a quoted ``CELLTYPE`` is not counted, and reads the entry's
    value lists only: never its endpoint names, whose bit-select digits are
    not delays.
    """
    syntax = mask_syntax(text)
    delays: list[int] = []
    for start, _ in file_clauses(syntax):
        if _CELL_RE.match(syntax, start):
            delays.extend(
                child
                for child, _ in child_clauses(syntax, start + 1)
                if _DELAY_RE.match(syntax, child)
            )
        elif _DELAY_RE.match(syntax, start):
            delays.append(start)
    found: list[bool | None] = []
    for delay in delays:
        for group, _ in child_clauses(syntax, delay + 1):
            found.extend(
                _entry_is_delayed(syntax, entry, entry_end)
                for entry, entry_end in child_clauses(syntax, group + 1)
                if _INTERCONNECT_RE.match(syntax, entry)
            )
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


def freeze_annotation_files(
    paths: list[str], request_path: str, output_dir: str
) -> tuple[list[str], dict[str, int] | None]:
    """The files ``$sdf_annotate`` is to read, and their
    :func:`interconnect_delays` taken before the run. An SDF no pipeline step
    rewrote is the request's own, which an upstream run or the bench may
    replace during a long simulation, so it is annotated from a copy in
    ``output_dir``. Counts are ``None`` when that copy cannot be made."""
    if paths == [request_path]:
        frozen = os.path.join(output_dir, "klt_sdf_snapshot.sdf")
        try:
            paths = [shutil.copyfile(request_path, frozen)]
        except OSError:
            return paths, None
    return paths, interconnect_delays(paths)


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
