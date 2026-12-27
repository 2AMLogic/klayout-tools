"""Read xschem schematic records for the netlist integrity checks.

The field order and record boundaries follow read_xschem_file() and the
load_* functions in xschem 3.4.7's save.c. Both checks need the same cursor:
a missing number or brace can consume part of a subsequent record.
"""

from __future__ import annotations

import os
import platform
import re
from collections.abc import Iterable, Iterator, Sequence
from ctypes import c_int, c_long, sizeof
from itertools import chain, repeat
from typing import NamedTuple

from .netlist_search_path import symbol_file

#: The white space C's ``isspace()`` knows, which is what xschem's reads skip.
_WS = rb"[ \t\n\r\f\v]*"
#: A record's tag: the first character after the previous record that is not
#: white space.
TAG_RE = re.compile(rb"[^ \t\n\r\f\v]")
#: White space and whole comment lines, which hold no record to lose.
_COMMENTS_RE = re.compile(rb"(?:[ \t\n\r\f\v]*#[^\r\n]*)*" + _WS)
#: Where xschem stops discarding the rest of a line.
LINE_BREAK_RE = re.compile(rb"[\r\n]")
#: One line ending, for a line number an editor would agree with.
_LINE_ENDING_RE = re.compile(rb"\r\n?|\n")
#: Inside a string: an escaped character, or the closing brace. xschem drops
#: each carriage return before it looks at the character.
_STRING_BREAK_RE = re.compile(rb"\\\r*[^\r]|\}")
#: A string xschem stores as empty: nothing, or a NUL first.
_EMPTY_STRING_RE = re.compile(rb"\{\r*(?:\}|(?:\\\r*)?\x00)")
#: Where an unknown record can end: at a newline, unless a string opens first.
_UNKNOWN_BREAK_RE = re.compile(rb"[{\n]")
# The two patterns below match what one ``fscanf`` conversion takes off the
# stream, which is not only the numbers it accepts. A match always succeeds
# and ends where the stream is left; its ``ok`` group is ``None`` when the
# conversion failed. After a failure xschem discards the rest of the line it
# is then on, so one byte more or less can decide whether a line is lost.
#: ``%d`` and ``%hd``. A sign with no digit after it stays consumed.
_INT_RE = re.compile(_WS + rb"[+-]?(?P<ok>\d+)?")


def _double_re(glibc: bool) -> re.Pattern[bytes]:
    """``%lf``.

    glibc converts a dangling exponent (``1e+``) and ``0x.``, and takes
    ``nan`` without a ``(...)`` suffix. When a word such as ``inf`` or
    ``nan`` stops short, it also consumes the character that did not continue
    it, so ``+N`` at the end of a line leaves xschem on the next line. The
    other branch is for C libraries klt has not measured: the standard forms,
    with the same failures as glibc, which over-reports on a record that is
    short either way if the library puts more back.
    """
    if glibc:
        words = rb"nan|infinity|inf(?!i)"
        exponent = rb"[+-]?\d*"
        hexadecimal = (
            rb"0x(?:[0-9a-f]+(?:\.[0-9a-f]*)?(?:p" + exponent + rb")?"
            rb"|\.(?:[0-9a-f]+(?:p" + exponent + rb")?)?)"
        )
        decimal = rb"(?!0x)"
    else:
        words = rb"inf(?:inity)?|nan(?:\(\w*\))?"
        exponent = rb"[+-]?\d+"
        hexadecimal = (
            rb"0x(?:[0-9a-f]+(?:\.[0-9a-f]*)?|\.[0-9a-f]+)(?:p" + exponent + rb")?"
        )
        decimal = b""
    decimal += rb"(?:\d+\.?\d*|\.\d+)(?:e" + exponent + rb")?"
    # What a failed conversion keeps: a word cut short and the byte that cut
    # it, a bare ``0x`` or dot, or nothing past the sign.
    cut_word = rb"(?:n(?:an?)?|i(?:n(?:f(?:i(?:n(?:i(?:ty?)?)?)?)?)?)?)(?s:.)?"
    return re.compile(
        _WS
        + rb"[+-]?(?:(?P<ok>"
        + words
        + rb"|"
        + hexadecimal
        + rb"|"
        + decimal
        + rb")|"
        + cut_word
        + rb"|0x|\.|)",
        re.ASCII | re.IGNORECASE,
    )


_DOUBLE_RE = _double_re(platform.libc_ver()[0] == "glibc")

# What xschem reads after each tag, in order (``read_xschem_file()``):
# ``s`` a string, ``r`` a string that ends the record when it is empty (an
# instance's symbol reference), ``f`` a double, ``d`` an integer, ``l`` a
# layer number checked against the configured layer count, and ``p`` a
# polygon's point count, which that many pairs of doubles follow. A comment
# (``#``) and a floater (``F``) read only the rest of their own line.
# Callers handle ``[`` and ``]`` before passing records to the reader.
RECORD_SHAPES: dict[bytes, str] = {
    **dict.fromkeys((b"v", b"E", b"S", b"V", b"K", b"G"), "s"),
    **dict.fromkeys((b"#", b"F"), ""),
    b"N": "ffffs",
    b"L": "lffffs",
    b"B": "lffffs",
    b"A": "lfffffs",
    b"P": "lps",
    b"T": "sffddffs",
    b"C": "rffdds",
}
# glibc scans %d with strtol, then assigns the result to a C int.
_LONG_MAX = (1 << (8 * sizeof(c_long) - 1)) - 1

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


def line_end(data: bytes, pos: int) -> int:
    found = LINE_BREAK_RE.search(data, pos)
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
    line_break = LINE_BREAK_RE.search(data, begin, brace)
    if line_break is None:
        return None
    # A brace inside a comment can open the string. Follow it to its closing
    # brace, or to the end of the file when it has none, to see which record
    # was swallowed, skipping whole comment lines.
    end = len(data) if closed is None else closed
    comments = _COMMENTS_RE.match(data, line_break.end(), end)
    assert comments is not None  # the pattern also matches an empty prefix
    first = comments.end()
    # A property string can legitimately start on its own line.
    if first < end and data[first : first + 1] != b"{":
        return line_break.start(), first
    return None


class NumberFailure(NamedTuple):
    after: int  # End of the last field read successfully.
    landing: int  # Where fscanf left the stream.
    step: str


class RecordReader:
    """Cursor and any fields that crossed into another record."""

    def __init__(self, data: bytes, pos: int) -> None:
        self.data = data
        self.pos = pos
        self.consumed: tuple[int, int] | None = None
        self.failure: NumberFailure | None = None
        self.layer_end: int | None = None
        #: The record's first string, when xschem stores one: for ``C``, the
        #: symbol reference.
        self.name: bytes | None = None

    def string(self, *, ends_record_if_empty: bool) -> bool:
        """Read the next braced string. Return whether more fields follow."""
        brace = self.data.find(b"{", self.pos)
        if brace < 0:
            brace = len(self.data)
        closed = _string_end(self.data, brace)
        if self.consumed is None:
            self.consumed = _consumed_from(self.data, self.pos, brace, closed)
        if closed is None:
            self.pos = len(self.data)
            return False
        self.pos = closed
        empty = _EMPTY_STRING_RE.match(self.data, brace) is not None
        if self.name is None and not empty:
            self.name = self.data[brace:closed]
        return not (ends_record_if_empty and empty)

    def number(self, step: str) -> re.Match[bytes] | None:
        pattern = _DOUBLE_RE if step == "f" else _INT_RE
        read = pattern.match(self.data, self.pos)
        assert read is not None  # both patterns also match an empty field
        before, self.pos = self.pos, read.end()
        if read["ok"] is None:
            self.failure = NumberFailure(before, self.pos, step)
            return None
        return read

    def fields(self, kind: bytes, layer_count: int | None) -> Iterable[str]:
        """Read any drawing header and return the fields its loader attempts next."""
        shape = RECORD_SHAPES[kind]
        if not shape.startswith("l"):
            return shape

        layer = self.number("l")
        if layer is None:
            return ()
        # load_polygon scans BOTH integers before checking the layer.
        if kind == b"P":
            count = self.number("p")
            if count is None:
                return ()
            points = max(_integer(count), 0)
            remaining: Iterable[str] = chain(repeat("f", 2 * points), "s")
        else:
            remaining = shape[1:]
        value = _integer(layer)
        if value < 0 or (layer_count is not None and value >= layer_count):
            return ()
        self.layer_end = self.pos
        return remaining


def _integer(match: re.Match[bytes]) -> int:
    text = match.group().lstrip()
    digits = text.lstrip(b"+-").lstrip(b"0")
    # Twenty significant digits already overflow a signed 64-bit long. Limit
    # Python's conversion, saturate as strtol does, then narrow to int.
    magnitude = int(digits[:20] or b"0")
    value = -magnitude if text.startswith(b"-") else magnitude
    return c_int(max(-_LONG_MAX - 1, min(value, _LONG_MAX))).value


def read_record(
    data: bytes,
    tag: re.Match[bytes],
    layer_count: int | None,
    *,
    embedded: bool = False,
) -> RecordReader:
    """Follow one record. The cursor stops before the trailing line break.

    ``embedded`` follows ``load_sym_def()``, which reads an embedded symbol's
    definition and differs for a polygon with a bad point: it warns and still
    reads the string, searching for the next ``{`` wherever it is.
    """
    reader = RecordReader(data, tag.end())
    kind = tag.group()
    if kind in RECORD_SHAPES:
        for step in reader.fields(kind, layer_count):
            if step in "sr":
                if not reader.string(ends_record_if_empty=step == "r"):
                    break
            elif reader.number(step) is None:
                if embedded and kind == b"P" and reader.failure is not None:
                    reader.pos = reader.failure.after
                    reader.string(ends_record_if_empty=False)
                break
    else:
        # xschem puts an opening brace back and reads it as a string.
        start = tag.start() if kind == b"{" else tag.end()
        reader.pos = _unknown_record_end(data, start)
    reader.pos = line_end(data, reader.pos)
    return reader


def schematics(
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


def symbols(
    references: Iterable[bytes | None], directories: Sequence[str] | None
) -> Iterator[tuple[str, bytes]]:
    """``(path, content)`` of each distinct symbol file xschem loaded from
    disk for the instances' ``{...}`` ``references`` (issue #10619).

    Each reference is looked up on ``directories``, xschem's symbol search
    path in order (:func:`klayout_tools.netlist_search_path.symbol_file`).
    ``None`` means klt could not read that path, and nothing is yielded: a
    file of the same name elsewhere is not the one xschem read. Callers leave
    out a symbol whose definition a sheet embeds, since that definition is
    the symbol whatever its file says. A reference that names no file, such
    as ``tcleval(...)``, a file that cannot be read here, and a generator
    program, whose output is what xschem read, are skipped. Yielded in path
    order, so a report is stable.
    """
    if directories is None:
        return
    located: dict[str, str] = {}
    for reference in references:
        if reference is None:
            continue
        path = symbol_file(os.fsdecode(reference[1:-1]), directories)
        if path is None:
            continue
        located.setdefault(os.path.realpath(path), path)
    for real, path in sorted(located.items()):
        try:
            with open(real, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        if not data.startswith(b"#!"):
            yield path, data


def shown(data: bytes, begin: int, end: int) -> str:
    """The text with each run of white space as one space, cut short."""
    text = data[begin:end].decode("utf-8", errors="replace")
    return " ".join(text.split())[:200]


def line_number(data: bytes, offset: int) -> int:
    return len(_LINE_ENDING_RE.findall(data, 0, offset)) + 1
