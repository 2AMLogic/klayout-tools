"""The ``klt netlist`` gate for a record that has no ``{...}`` (issue #10575).

xschem reads a record's ``{...}`` string by skipping everything up to the
next ``{``, line breaks included (``load_ascii_string()`` in 3.4.7's
``save.c``). A record written without one, such as the wire
``N 0 30 100 30``, therefore takes the first ``{...}`` of a later record.
xschem discards the text it skipped on the way, and then the rest of the
line that string ends on. Whatever lay there is never created: an instance,
a wire, or every remaining record when no ``{`` follows at all. The export
carries no trace of it, and xschem's stderr names it only sometimes: a
consumed instance leaves a ``SKIPPING |...|`` echo of its placement fields,
and a consumed wire leaves nothing.

So :func:`check_no_record_without_braces` reads the schematics, following
xschem's reader one record at a time, and fails the run when a record's
string is found past text on a later line.

Kept out of :mod:`klayout_tools.netlist_diagnostics`, whose gates read the
export or xschem's output alone.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from itertools import chain, repeat
from typing import Any

from .netlist_export import NetlistError

#: ``error.code`` of the gate (:func:`check_no_record_without_braces`).
RECORD_WITHOUT_BRACES_CODE = "record_without_braces"

#: How many records the message and ``error.records_without_braces`` carry.
_MAX_REPORTED_RECORDS = 20
#: How much of a record, or of the text it consumed, a finding carries.
_MAX_SHOWN_CHARS = 200

#: The white space C's ``isspace()`` knows, which is what xschem's reads skip.
_WS = rb"[ \t\n\r\f\v]*"
#: A record's tag: the first character after the previous record that is not
#: white space.
_TAG_RE = re.compile(rb"[^ \t\n\r\f\v]")
#: White space and whole comment lines, which hold no record to lose.
_COMMENTS_RE = re.compile(rb"(?:[ \t\n\r\f\v]*#[^\r\n]*)*" + _WS)
#: Where xschem stops discarding the rest of a line.
_LINE_BREAK_RE = re.compile(rb"[\r\n]")
#: One line ending, for a line number an editor would agree with.
_LINE_ENDING_RE = re.compile(rb"\r\n?|\n")
#: Inside a string: an escaped character, or the closing brace. xschem drops
#: each carriage return before it looks at the character.
_STRING_BREAK_RE = re.compile(rb"\\\r*[^\r]|\}")
#: A string xschem stores as empty: nothing, or a NUL first.
_EMPTY_STRING_RE = re.compile(rb"\{\r*(?:\}|(?:\\\r*)?\x00)")
#: Where an unknown record can end: at a newline, unless a string opens first.
_UNKNOWN_BREAK_RE = re.compile(rb"[{\n]")
#: The numbers ``fscanf`` converts for ``%d``/``%hd`` and for ``%lf``.
_INT_RE = re.compile(_WS + rb"[+-]?\d+")
_DOUBLE_RE = re.compile(
    _WS + rb"[+-]?(?:inf(?:inity)?|nan(?:\(\w*\))?"
    rb"|0x(?:[0-9a-f]+\.?[0-9a-f]*|\.[0-9a-f]+)(?:p[+-]?\d*)?"
    rb"|(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d*)?)",
    re.IGNORECASE,
)

# What xschem reads after each tag, in order (``read_xschem_file()``):
# ``s`` a string, ``r`` a string that ends the record when it is empty (an
# instance's symbol reference), ``f`` a double, ``d`` an integer, ``l`` a
# layer number, which ends the record when it is negative, and ``p`` a
# polygon's point count, which that many pairs of doubles follow. A comment
# (``#``), an ``F`` record and the brackets around an embedded symbol read
# nothing. A tag that is not here is an unknown record.
_RECORD_SHAPES: dict[bytes, str] = {
    **dict.fromkeys((b"v", b"E", b"S", b"V", b"K", b"G"), "s"),
    **dict.fromkeys((b"#", b"F", b"[", b"]"), ""),
    b"N": "ffffs",
    b"L": "lffffs",
    b"B": "lffffs",
    b"A": "lfffffs",
    b"P": "lps",
    b"T": "sffddffs",
    b"C": "rffdds",
}
_EMBEDDED_DEPTH = {b"[": 1, b"]": -1}
#: xschem holds a polygon's point count in a C ``int``.
_MAX_POINTS = 2**31 - 1

#: The schematic xschem expanded for a subcircuit (``** sch_path: /abs/x.sch``).
_SCH_PATH_RE = re.compile(rb"^\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$", re.MULTILINE)
#: A file whose first record is xschem's version record.
_VERSION_RECORD_RE = re.compile(_WS + rb"v" + _WS + rb"\{")


def _string_end(data: bytes, brace: int) -> int | None:
    """Offset just past the ``{...}`` string that opens at ``brace``, or
    ``None`` when it never closes.

    It closes at its first ``}`` that no backslash escapes.
    """
    pos = brace + 1
    while (found := _STRING_BREAK_RE.search(data, pos)) is not None:
        if found.group() == b"}":
            return found.end()
        pos = found.end()
    return None


def _line_end(data: bytes, pos: int) -> int:
    found = _LINE_BREAK_RE.search(data, pos)
    return len(data) if found is None else found.start()


def _unknown_record_end(data: bytes, pos: int) -> int:
    """Where ``read_record()`` stops: the first newline outside a string."""
    while (found := _UNKNOWN_BREAK_RE.search(data, pos)) is not None:
        if found.group() == b"\n":
            return found.start()
        closed = _string_end(data, found.start())
        if closed is None:
            break
        pos = closed
    return len(data)


def _consumed_from(
    data: bytes, begin: int, brace: int, closed: int | None
) -> tuple[int, int] | None:
    """Offsets of the record's line break and the first later text it consumed."""
    line_break = _LINE_BREAK_RE.search(data, begin, brace)
    if line_break is None:
        return None
    # A brace inside a comment can open the string. Follow it to its closing
    # brace to see which record was swallowed, skipping whole comment lines.
    # For an unclosed string only the text skipped before it is evidence.
    end = brace if closed is None else closed
    comments = _COMMENTS_RE.match(data, line_break.end(), end)
    assert comments is not None  # the pattern also matches an empty prefix
    first = comments.end()
    # A property string can legitimately start on its own line.
    if first < end and data[first : first + 1] != b"{":
        return line_break.start(), first
    return None


class _RecordReader:
    """xschem's position in one record and the first later text it consumed."""

    def __init__(self, data: bytes, pos: int) -> None:
        self.data = data
        self.pos = pos
        self.consumed: tuple[int, int] | None = None
        self.done = False

    def string(self, *, ends_record_if_empty: bool) -> None:
        """``load_ascii_string()``: skip to the next ``{`` and read to its ``}``."""
        brace = self.data.find(b"{", self.pos)
        if brace < 0:
            brace = len(self.data)
        closed = _string_end(self.data, brace)
        if self.consumed is None:
            self.consumed = _consumed_from(self.data, self.pos, brace, closed)
        if closed is None:
            # No string before the end of the file: xschem read all of it.
            self.pos, self.done = len(self.data), True
            return
        self.pos = closed
        if ends_record_if_empty and _EMPTY_STRING_RE.match(self.data, brace):
            self.done = True

    def number(self, pattern: re.Pattern[bytes]) -> int | None:
        """One ``fscanf`` conversion. A failed one ends the record where it
        failed, and xschem discards the rest of that line."""
        converted = pattern.match(self.data, self.pos)
        if converted is None:
            failed = _TAG_RE.search(self.data, self.pos)
            self.pos = len(self.data) if failed is None else failed.start()
            self.done = True
            return None
        self.pos = converted.end()
        if pattern is not _INT_RE:
            return None
        # A sign and 19 digits already exceed anything xschem can store.
        return int(converted.group().strip()[:20])


def _read_record(
    data: bytes, pos: int, shape: str
) -> tuple[int, tuple[int, int] | None]:
    """Follow xschem through the record whose tag ends at ``pos``.

    Returns where it stops reading and the offsets of any consumed record.
    """
    reader = _RecordReader(data, pos)
    steps: Iterator[str] = iter(shape)
    while not reader.done and (step := next(steps, None)) is not None:
        if step in "sr":
            reader.string(ends_record_if_empty=step == "r")
        elif step == "f":
            reader.number(_DOUBLE_RE)
        else:
            value = reader.number(_INT_RE) or 0
            if step == "p":
                steps = chain(repeat("f", 2 * min(max(value, 0), _MAX_POINTS)), steps)
            reader.done = reader.done or (step == "l" and value < 0)
    return reader.pos, reader.consumed


def _records_without_braces(data: bytes) -> list[tuple[int, int, int, int]]:
    """Each record in schematic ``data`` whose string xschem finds past text
    on a later line.

    One ``(start, end, consumed, resume)`` tuple of offsets for each: the
    record runs from ``start`` to ``end``, and the text xschem consumed with
    it runs from ``consumed`` to ``resume``, where the next record is read.
    Records of an embedded symbol (between ``[`` and ``]``) are followed
    and not reported.
    """
    found: list[tuple[int, int, int, int]] = []
    pos = depth = 0
    while (tag := _TAG_RE.search(data, pos)) is not None:
        kind = tag.group()
        shape = _RECORD_SHAPES.get(kind)
        consumed = None
        if shape is None:
            # xschem puts an opening brace back and reads it as a string.
            pos = tag.start() if kind == b"{" else tag.end()
            pos = _unknown_record_end(data, pos)
        else:
            pos, consumed = _read_record(data, tag.end(), shape)
        pos = _line_end(data, pos)
        if consumed is not None and not depth:
            found.append((tag.start(), consumed[0], consumed[1], pos))
        depth = max(0, depth + _EMBEDDED_DEPTH.get(kind, 0))
    return found


def _schematics(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> Iterator[tuple[str, bytes]]:
    """``(path, content)`` of each distinct schematic xschem read as a file.

    ``schematic``, and each one the exported ``decks`` name in a
    ``** sch_path:`` comment. For a generated subcircuit that comment names
    the generator program, whose text is not a schematic, and nothing in the
    deck says so when the symbol itself names the generator. A file that
    starts with ``#!`` is a generator to xschem wherever it is named. One
    without that line has to be executable for xschem to run it, so a named
    file that is executable is read only when it starts with xschem's version
    record, which every schematic xschem saves does. A path that cannot be
    read here is skipped.
    """
    named = [schematic]
    for name in decks:
        with open(os.path.join(work_dir, name), "rb") as handle:
            named += [os.fsdecode(raw) for raw in _SCH_PATH_RE.findall(handle.read())]
    seen: set[str] = set()
    for index, path in enumerate(named):
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            with open(real, "rb") as handle:
                data = handle.read()
        except (OSError, ValueError):  # ValueError: a NUL byte in the path
            continue
        seen.add(real)
        if data.startswith(b"#!"):
            continue
        may_be_program = index > 0 and os.access(real, os.X_OK)
        if not may_be_program or _VERSION_RECORD_RE.match(data):
            yield path, data


def _shown(data: bytes, begin: int, end: int) -> str:
    """The text with each run of white space as one space, cut short."""
    text = data[begin:end].decode("utf-8", errors="replace")
    return " ".join(text.split())[:_MAX_SHOWN_CHARS]


def _line(data: bytes, offset: int) -> int:
    return len(_LINE_ENDING_RE.findall(data, 0, offset)) + 1


def check_no_record_without_braces(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> None:
    """Fail when a record with no ``{...}`` consumed later text (issue #10575).

    Reads ``schematic`` and each subcircuit schematic that the exported
    files (``decks``, file names in ``work_dir``) name; see
    :func:`_schematics` for which. Measured on xschem 3.4.7, in the top sheet
    and in a subcircuit's schematic: a wire, a line, a box, an arc, a
    polygon, a text, an instance or a ``G`` record without its string takes
    the next record's, and an instance or a wire consumed that way is absent
    from the export.

    A record passes when its string follows on its own line, when only white
    space (line breaks included) or whole comment lines precede the string,
    and when it is the last record of the file, which xschem keeps. Text in
    front of the string on the record's own line passes too: xschem discards
    that text and no other record.
    """
    count = 0
    shown: list[dict[str, Any]] = []
    for path, data in _schematics(schematic, work_dir, decks):
        found = _records_without_braces(data)
        count += len(found)
        shown += [
            {
                "schematic": path,
                "line": _line(data, start),
                "record": _shown(data, start, end),
                "consumed_line": _line(data, consumed),
                "consumed": _shown(data, consumed, resume),
            }
            for start, end, consumed, resume in found[
                : _MAX_REPORTED_RECORDS - len(shown)
            ]
        ]
    if not count:
        return
    more = count - len(shown)
    raise NetlistError(
        f"{count} record(s) have no {{...}} string, so xschem read "
        "past each one for it and consumed the text on the way: "
        + "; ".join(
            f"{item['schematic']} line {item['line']}: {item['record']!r} "
            f"consumed line {item['consumed_line']}: {item['consumed']!r}"
            for item in shown
        )
        + (f"; ... and {more} more" if more else "")
        + ". xschem takes the next {...} it finds for such a record and "
        "discards what it skipped and the rest of that line, so a consumed "
        "record can be missing from the netlist. Nothing was written. "
        "Give each record its own {...} (an empty {} is enough), or remove "
        "the record.",
        code=RECORD_WITHOUT_BRACES_CODE,
        details={
            "records_without_braces": shown,
            "record_without_braces_count": count,
        },
    )
