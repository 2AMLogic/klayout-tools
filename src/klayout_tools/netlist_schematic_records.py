"""Read xschem schematic records for the netlist integrity checks.

The field order and record boundaries follow read_xschem_file() and the
load_* functions in xschem 3.4.7's save.c. Every check needs the same cursor:
a missing number or brace can consume part of a subsequent record. So each
gate of ``klt netlist`` that reads the schematics takes them from
:func:`schematics` or :func:`sources` and walks them with :func:`records`,
and keeps only its own selection of records, warning handling and reporting.
"""

from __future__ import annotations

import os
import platform
import re
from collections.abc import Callable, Iterable, Iterator
from ctypes import c_int, c_long, sizeof
from itertools import chain, repeat
from typing import NamedTuple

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

#: Each ``** sch_path:`` of an exported deck, with the two lines xschem
#: writes above it for a subcircuit: ``* expanding   symbol:  gen.py(1) # of
#: pins=1``, naming the program when a generator printed the subcircuit and
#: the symbol otherwise, then ``** sym_path:``.
_DECK_SOURCES_RE = re.compile(
    rb"^(?:\*[ \t]+expanding[ \t]+symbol:[ \t]+([^\r\n]+?)"
    rb"[ \t]+#[ \t]+of[ \t]+pins=\d+\r?\n"
    rb"\*\*[ \t]*sym_path:[^\n]*\n)?\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$",
    re.MULTILINE,
)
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
        #: For ``C``, where the symbol reference closes, and whether xschem
        #: stores it as empty, which ends the record.
        self.reference_end: int | None = None
        self.empty_reference = False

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
        if ends_record_if_empty:
            self.reference_end = closed
            self.empty_reference = empty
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


class Record(NamedTuple):
    """One record as :func:`records` yields it: its ``tag``, whose start is
    the record's; the ``reader``, with where xschem stopped and what the
    record took from later lines; whether it is ``embedded`` in a symbol's
    definition; and ``resume``, where the next record is read."""

    tag: re.Match[bytes]
    reader: RecordReader
    embedded: bool
    resume: int


def _skip_embedded(data: bytes, pos: int) -> int:
    """Where xschem resumes when it skips an embedded definition a line at a
    time: just past the first ``]`` that starts a line, inside a string or
    not, or the end of the file.
    """
    while (tag := TAG_RE.search(data, pos)) is not None:
        if tag.group() == b"]":
            return tag.end()
        pos = line_end(data, tag.end())
    return len(data)


def _bracket(
    data: bytes,
    tag: re.Match[bytes],
    embedded: bool,
    instance: bytes | None,
    loaded: set[bytes | None],
) -> tuple[int, bool] | None:
    """For a ``[``, or the ``]`` that closes a definition being read: where
    xschem resumes, and whether it is then reading a definition. ``None`` for
    any other tag.
    """
    if tag.group() == b"]" and embedded:
        return line_end(data, tag.end()), False
    if tag.group() != b"[":
        return None
    # load_inst() loads no symbol while the sheet is read, so only an earlier
    # sheet or definition can have loaded this one.
    if embedded or instance in loaded:
        end = _skip_embedded(data, line_end(data, tag.end()))
        return line_end(data, end), embedded
    loaded.add(instance)
    return line_end(data, tag.end()), True


def records(
    data: bytes,
    layer_count: int | None = None,
    *,
    loaded: set[bytes | None] | None = None,
    resume: Callable[[Record], int] | None = None,
) -> Iterator[Record]:
    """Follow xschem's reader record by record through schematic ``data``.

    A symbol embedded in a sheet (``[`` ... ``]``) is read one of two ways.
    The first time xschem meets the symbol, ``load_sym_def()`` reads the
    definition record by record, so each of its records is yielded with
    ``embedded`` set; a ``]`` inside a string does not close it. A definition
    of a symbol already loaded is skipped a line at a time to the first line
    that starts with ``]``, and yields nothing. ``loaded`` holds the symbol
    references loaded before this sheet, and gains this sheet's.

    ``resume`` may move the cursor after a record, for a gate that knows where
    xschem stopped: called with the record, it returns where the next one is
    read, the reader's own position unless it says otherwise.
    """
    loaded = set() if loaded is None else loaded
    instances: set[bytes | None] = set()
    instance: bytes | None = None
    embedded = False
    pos = 0
    while (tag := TAG_RE.search(data, pos)) is not None:
        bracket = _bracket(data, tag, embedded, instance, loaded)
        if bracket is not None:
            pos, embedded = bracket
            continue
        reader = read_record(data, tag, layer_count, embedded=embedded)
        record = Record(tag, reader, embedded, reader.pos)
        if resume is not None:
            record = record._replace(resume=resume(record))
        if record.resume == reader.pos and tag.group() == b"C" and not embedded:
            if reader.failure is None and reader.name is not None:
                instance = reader.name
                instances.add(instance)
        yield record
        pos = record.resume
    loaded |= instances


def attributes_end(data: bytes, pos: int) -> int:
    """Where an instance record's text ends for display: through the
    attribute string that opens before the next line break, and the rest of
    the line it closes on; at that line break when no string opens."""
    opening = data.find(b"{", pos)
    if opening < 0 or LINE_BREAK_RE.search(data, pos, opening):
        return line_end(data, pos)
    closed = _string_end(data, opening)
    return len(data) if closed is None else line_end(data, closed)


def _generator(symbol: bytes, path: bytes) -> bool:
    """Whether the deck says xschem ran ``path`` as a generator: its
    ``* expanding symbol:`` line names the program, with its arguments."""
    command, opening, _ = symbol.partition(b"(")
    return (
        bool(opening)
        and symbol.endswith(b")")
        and os.path.basename(command) == os.path.basename(path)
    )


def deck_sources(work_dir: str, decks: Iterable[str]) -> Iterator[tuple[str, bool]]:
    """``(path, generator)`` for each ``** sch_path:`` of the exported
    ``decks`` (file names in ``work_dir``), in the order xschem wrote them.
    ``generator`` is set when the deck names a generator xschem ran."""
    for name in decks:
        with open(os.path.join(work_dir, name), "rb") as handle:
            for symbol, path in _DECK_SOURCES_RE.findall(handle.read()):
                yield os.fsdecode(path), _generator(symbol, path)


def _program(real: str, data: bytes, top: bool) -> bool:
    """Whether xschem ran ``real`` instead of reading it as a schematic. A
    file that starts with ``#!`` is a program wherever it is named. One
    without that line has to be executable to be run, so a file that is
    executable is a schematic only when it starts with xschem's version
    record, which every schematic xschem saves does. The top sheet, ``top``,
    xschem reads whatever its permissions."""
    if data.startswith(b"#!"):
        return True
    return not top and os.access(real, os.X_OK) and not _VERSION_RECORD_RE.match(data)


def read_sources(
    named: Iterable[tuple[str, bool]],
) -> Iterator[tuple[str, bytes | None]]:
    """``(path, content)`` of each distinct source in ``named``, a
    ``(path, generator)`` pair per candidate in first-seen order.

    A generator's content is ``None``: its text is a program, never a
    schematic, and what it printed is not on disk. A deck says so with
    ``generator``; otherwise :func:`_program` decides from the file. A path
    that cannot be read here is skipped.
    """
    seen: set[str] = set()
    for index, (path, generator) in enumerate(named):
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            if generator:
                data = None
            else:
                with open(real, "rb") as handle:
                    data = handle.read()
        except (OSError, ValueError):  # ValueError: a NUL byte in the path
            continue
        seen.add(real)
        if data is not None and _program(real, data, index == 0):
            data = None
        yield path, data


def sources(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> Iterator[tuple[str, bytes | None]]:
    """``(path, content)`` of each distinct source of the run in the order
    xschem read it: ``schematic``, then each one the exported ``decks`` name
    in a ``** sch_path:`` comment. A generator's content is ``None``; see
    :func:`read_sources` for which sources are generators."""
    return read_sources(chain([(schematic, False)], deck_sources(work_dir, decks)))


def schematics(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> Iterator[tuple[str, bytes]]:
    """``(path, content)`` of each distinct schematic xschem read as a file:
    :func:`sources` without the generator programs."""
    for path, data in sources(schematic, work_dir, decks):
        if data is not None:
            yield path, data


def shown(data: bytes, begin: int, end: int) -> str:
    """The text with each run of white space as one space, cut short."""
    text = data[begin:end].decode("utf-8", errors="replace")
    return " ".join(text.split())[:200]


def line_number(data: bytes, offset: int) -> int:
    return len(_LINE_ENDING_RE.findall(data, 0, offset)) + 1
