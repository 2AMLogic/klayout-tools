"""The ``klt netlist`` gate for a drawing or text record that is short of its
number fields (issue #10586).

xschem reads a record's numbers with ``fscanf``, which skips white space to
find each of them, line breaks included. A line, box, arc, polygon or text
record with fewer numbers than its tag asks for -- ``L 4 0 0 10`` has three
of its four coordinates -- therefore makes xschem read on into the following
lines. It stops where the conversion fails (``_Reader._stopped``: not at the
character that is not a number, but just past what could have begun one),
prints ``WARNING:  missing fields for LINE object, ignoring`` and discards
the rest of the line it stopped on (``read_xschem_file()`` and the ``load_*``
functions in 3.4.7's ``save.c``). An instance written on that line is never
created, and the export carries no trace of it.

The warning cannot be the verdict on its own: ``T {note} 0 0 0 0 0.4 {}``
prints the same one, but there xschem stops on the record's own line and the
instance after it is netlisted. What differs is where the failed conversion
stopped, and only the schematic says so. So a warning decides whether a
record was dropped -- xschem is the authority on that, since klt can know
neither the layer count its Tcl configuration sets nor every number its C
library converts -- and :func:`_short_records` then reads the schematics,
following xschem's reader, for the records whose numbers ran out past a line
break, and names them. Each is named only when the report its own failure
prints is on stderr (``_REPORTS``): a line whose layer number xschem rejects
prints the same report as one whose layer is missing, but stops xschem at the
layer, before the numbers klt would read past it.

Kept out of :mod:`klayout_tools.netlist_diagnostics`, whose gates read the
export or xschem's output alone.
"""

from __future__ import annotations

import os
import platform
import re
from collections.abc import Iterable, Iterator
from itertools import chain, repeat
from typing import Any

from .netlist_export import NetlistError

#: ``error.code`` of the gate (:func:`check_no_short_record`).
SHORT_DRAWING_RECORD_CODE = "short_drawing_record"

#: What xschem prints when a conversion fails in a drawing or text record, by
#: the tag and the step that failed (``load_text()``, ``load_line()``,
#: ``load_box()``, ``load_arc()`` and ``load_polygon()`` in 3.4.7's
#: ``save.c``). A report ends a line but need not start one: text that an rc
#: file or a generator left on stderr without a newline is in front of it.
#: A report is attributed to a record only when it is the one that record's
#: failure prints: a layer number xschem rejects prints a layer report and
#: stops xschem there, before the numbers klt would read past it.
_REPORTS: dict[bytes, dict[str, str]] = {
    b"L": {
        "l": "WARNING: Wrong or missing layer number for LINE object, ignoring",
        "f": "WARNING:  missing fields for LINE object, ignoring",
    },
    b"B": {
        "l": "WARNING: wrong or missing layer number for xRECT object, ignoring.",
        "f": "WARNING:  missing fields for xRECT object, ignoring",
    },
    b"A": {
        "l": "WARNING: wrong or missing layer number for ARC object, ignoring.",
        "f": "WARNING:  missing fields for ARC object, ignoring",
    },
    b"P": {
        "l": "WARNING: missing fields for POLYGON object, ignoring.",
        "p": "WARNING: missing fields for POLYGON object, ignoring.",
        "f": "WARNING: missing fields for POLYGON points, ignoring.",
    },
    b"T": {
        "d": "WARNING:  missing fields for TEXT object, ignoring",
        "f": "WARNING:  missing fields for TEXT object, ignoring",
    },
}
#: Every report above, once each.
_ALL_REPORTS = frozenset(
    report for reports in _REPORTS.values() for report in reports.values()
)

#: How many records the message and ``error.short_drawing_records`` carry.
_MAX_REPORTED_RECORDS = 20
#: How much of a record, or of the text xschem discarded with it, a finding
#: carries.
_MAX_SHOWN_CHARS = 200

#: The white space C's ``isspace()`` knows, which is what xschem's reads skip.
_WS = rb"[ \t\n\r\f\v]*"
#: A record's tag: the first character after the previous record that is not
#: white space.
_TAG_RE = re.compile(rb"[^ \t\n\r\f\v]")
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
#: What ``fscanf`` converts for ``%d`` and ``%hd``.
_INT_RE = re.compile(_WS + rb"[+-]?\d+")


def _double_re(allow_bare_exponent: bool) -> re.Pattern[bytes]:
    """What ``fscanf`` converts for ``%lf``. glibc converts a dangling
    exponent such as ``1e+``; macOS rejects it."""
    digits = rb"\d*" if allow_bare_exponent else rb"\d+"
    return re.compile(
        _WS + rb"[+-]?(?:inf(?:inity)?|nan(?:\(\w*\))?"
        rb"|0x(?:[0-9a-f]+\.?\d*|\.[0-9a-f]+)(?:p[+-]?" + digits + rb")?"
        rb"|(?:\d+\.?\d*|\.\d+)(?:e[+-]?" + digits + rb")?)",
        re.ASCII | re.IGNORECASE,
    )


_DOUBLE_RE = _double_re(platform.libc_ver()[0] == "glibc")

# What xschem reads after each tag, in order (``read_xschem_file()``):
# ``s`` a string, ``r`` a string that ends the record when it is empty (an
# instance's symbol reference), ``f`` a double, ``d`` an integer, ``l`` a
# layer number, ``p`` a polygon's point count, which that many pairs of
# doubles follow. A comment (``#``) and a floater label (``F``) read the rest
# of the line. A tag that is not here is an unknown record. A wire and an
# instance are followed only, so that klt stays where xschem is.
_SHAPES: dict[bytes, str] = {
    **dict.fromkeys((b"v", b"E", b"S", b"V", b"K", b"G"), "s"),
    b"L": "lffffs",
    b"B": "lffffs",
    b"A": "lfffffs",
    b"P": "lps",
    b"T": "sffddffs",
    b"N": "ffffs",
    b"C": "rffdds",
}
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
    """Where ``read_line()`` stops: before the next line break, or the end
    of the file. It leaves the break for the next read to skip."""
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


def _embedded_end(data: bytes, pos: int) -> int:
    """Where ``read_xschem_file()`` resumes after ``[``: just past the ``]``
    that closes an embedded symbol, or the end of the file.

    The records in between are the symbol's, not the schematic's. They are
    skipped a line at a time and not reported.
    """
    while (tag := _TAG_RE.search(data, pos)) is not None:
        if tag.group() == b"]":
            return tag.end()
        pos = _line_end(data, tag.end())
    return len(data)


class _Reader:
    """xschem's position in one record.

    ``pos`` is where it reads next, ``after`` is just past the last token it
    converted, ``landing`` is where a failed conversion stopped, and ``done``
    is set once the loader has returned.
    """

    def __init__(self, data: bytes, pos: int) -> None:
        self.data = data
        self.pos = self.after = pos
        self.landing: int | None = None
        self.report = ""
        self.done = False

    def string(self, *, ends_record_if_empty: bool = False) -> None:
        """``load_ascii_string()``: skip to the next ``{`` and read to its ``}``."""
        brace = self.data.find(b"{", self.pos)
        closed = _string_end(self.data, brace) if brace >= 0 else None
        if closed is None:
            # No string before the end of the file: xschem read all of it.
            self.pos, self.done = len(self.data), True
            return
        self.pos = self.after = closed
        # load_inst returns before the placement fields when the name is empty.
        self.done = (
            ends_record_if_empty
            and _EMPTY_STRING_RE.match(self.data, brace) is not None
        )

    def convert(self, pattern: re.Pattern[bytes], report: str) -> bytes | None:
        """The text of one ``fscanf`` conversion, or ``None`` when it failed.

        A failed one ends the record where it stopped -- xschem discards the
        rest of that line -- and prints ``report``. Where it stopped is not
        the character that is not a number: glibc reads the characters that
        could begin one and puts back only the last it read
        (:meth:`_stopped`).
        """
        converted = pattern.match(self.data, self.pos)
        if converted is None:
            self.landing = self._stopped(pattern)
            self.pos, self.report, self.done = self.landing, report, True
            return None
        self.pos = self.after = converted.end()
        return converted.group().strip()

    def _stopped(self, pattern: re.Pattern[bytes]) -> int:
        """Where glibc's ``fscanf`` leaves the stream once ``pattern`` failed.

        It skips white space, then reads what could begin the number and
        keeps it: a sign or a dot, and for a double the start of ``inf`` or
        ``nan`` together with the first character that does not continue the
        word. A character that cannot begin a number is put back. So after
        ``N`` and a line break, xschem is on the next line already. Measured
        on glibc; another C library may put more back, which klt then
        over-reports on a record that is short either way.
        """
        found = _TAG_RE.search(self.data, self.pos)
        if found is None:
            return len(self.data)
        start = found.start()
        first = self.data[start : start + 1]
        if first in b"+-" or (first == b"." and pattern is not _INT_RE):
            return start + 1
        if pattern is not _INT_RE and first in b"iInN":
            word = b"inf" if first in b"iI" else b"nan"
            kept = 1
            while kept < len(word) and (
                self.data[start + kept : start + kept + 1].lower()
                == word[kept : kept + 1]
            ):
                kept += 1
            return min(start + kept + (kept < len(word)), len(self.data))
        return start


def _read_record(
    data: bytes, pos: int, kind: bytes
) -> tuple[int, tuple[int, int, str] | None]:
    """Follow xschem through the record whose tag ``kind`` ends at ``pos``.

    Returns where it stops reading, and for a record whose numbers ran out
    ``(after, landing, report)``: just past the last token it converted,
    where the failed conversion stopped, and what xschem prints for it.
    ``None`` otherwise.
    """
    reader = _Reader(data, pos)
    reports = _REPORTS.get(kind, {})
    steps: Iterator[str] = iter(_SHAPES[kind])
    while not reader.done and (step := next(steps, None)) is not None:
        if step in "sr":
            reader.string(ends_record_if_empty=step == "r")
        elif step == "f":
            reader.convert(_DOUBLE_RE, reports.get(step, ""))
        else:
            text = reader.convert(_INT_RE, reports.get(step, ""))
            if step == "p" and text is not None:
                points = int(text[:20])
                steps = chain(repeat("f", 2 * min(max(points, 0), _MAX_POINTS)), steps)
    landing = reader.landing
    return reader.pos, None if landing is None else (
        reader.after,
        landing,
        reader.report,
    )


def _takes_a_line(data: bytes, after: int, landing: int) -> bool:
    """Whether xschem skipped a line break to look for the number, and the
    line it stopped on holds more than a comment, which it skips anyway.
    Nothing past a sign or a dot that ends its line is nothing to discard."""
    if landing >= _line_end(data, landing) or data[landing] == 0x23:
        return False
    return _LINE_BREAK_RE.search(data, after, landing) is not None


def _short_records(data: bytes) -> list[tuple[int, int, int, int, str]]:
    """Each drawing or text record in schematic ``data`` whose numbers ran out
    past a line break, and so made xschem discard the rest of a later line.

    One ``(start, end, discarded, resume, report)`` tuple of offsets and a
    string for each: the record runs from ``start`` to ``end``, the text
    xschem discarded with it runs from ``discarded`` to ``resume``, where the
    next record is read, and ``report`` is what xschem prints for it.
    """
    found: list[tuple[int, int, int, int, str]] = []
    pos = 0
    while (tag := _TAG_RE.search(data, pos)) is not None:
        kind = tag.group()
        short = None
        if kind == b"[":
            pos = _embedded_end(data, _line_end(data, tag.end()))
        elif kind in _SHAPES:
            pos, short = _read_record(data, tag.end(), kind)
        else:
            # xschem puts an opening brace back and reads it as a string.
            start = tag.start() if kind == b"{" else tag.end()
            pos = _unknown_record_end(data, start)
        pos = _line_end(data, pos)
        if short is not None and kind in _REPORTS and _takes_a_line(data, *short[:2]):
            found.append((tag.start(), short[0], short[1], pos, short[2]))
    return found


def _schematics(
    schematic: str, work_dir: str, decks: Iterable[str]
) -> Iterator[tuple[str, bytes]]:
    """``(path, content)`` of each distinct schematic xschem read as a file.

    ``schematic``, and each one the exported ``decks`` name in a
    ``** sch_path:`` comment. For a generated subcircuit that comment names
    the generator program, whose text is not a schematic. A file that starts
    with ``#!`` is a generator to xschem wherever it is named. One without
    that line has to be executable for xschem to run it, so a named file
    that is executable is read only when it starts with xschem's version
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


def check_no_short_record(
    stderr: str, schematic: str, work_dir: str, decks: Iterable[str]
) -> None:
    """Fail when a drawing or text record that is short of its numbers made
    xschem discard the rest of a later line (issue #10586).

    ``stderr`` is xschem's, and ``decks`` the names of the files it wrote in
    ``work_dir``. A run whose stderr has none of xschem's reports for a
    dropped drawing or text record passes without reading anything: xschem
    dropped no such record, whatever klt's own reading would say. Otherwise
    this reads ``schematic`` and each schematic that the exported files name
    (see :func:`_schematics`), following xschem's reader, and reports a record
    whose numbers ran out past a line break when the report its failure
    prints is on stderr. Measured on xschem 3.4.7: such a record discards the
    instance written after it, in the top sheet and in a subcircuit's
    schematic.

    A record that is short but stops on its own line, such as
    ``T {note} 0 0 0 0 0.4 {}``, costs only that record, and the run passes
    with the same warning on stderr. So does one that stops at the end of the
    file, or on a comment line.
    """
    lines = [line.removesuffix("\r") for line in stderr.split("\n")]
    reported = {
        report
        for report in _ALL_REPORTS
        if any(line.endswith(report) for line in lines)
    }
    if not reported:
        return
    count = 0
    shown: list[dict[str, Any]] = []
    for path, data in _schematics(schematic, work_dir, decks):
        found = [item for item in _short_records(data) if item[4] in reported]
        count += len(found)
        shown += [
            {
                "schematic": path,
                "line": _line(data, start),
                "record": _shown(data, start, end),
                "discarded_line": _line(data, discarded),
                "discarded": _shown(data, discarded, resume),
            }
            for start, end, discarded, resume, _ in found[
                : _MAX_REPORTED_RECORDS - len(shown)
            ]
        ]
    if not count:
        return
    more = count - len(shown)
    raise NetlistError(
        f"{count} drawing or text record(s) are short of their number fields, "
        "so xschem read past a line break for the next number and discarded "
        "the rest of the line it stopped on: "
        + "; ".join(
            f"{item['schematic']} line {item['line']}: {item['record']!r} "
            f"discarded line {item['discarded_line']}: {item['discarded']!r}"
            for item in shown
        )
        + (f"; ... and {more} more" if more else "")
        + ". xschem then ignores the record and the rest of that line, so an "
        "instance or a wire written there is missing from the netlist and "
        "nothing was written. Add the missing numbers, or remove the record.",
        code=SHORT_DRAWING_RECORD_CODE,
        details={
            "short_drawing_records": shown,
            "short_drawing_record_count": count,
            "xschem_warning_count": sum(
                any(line.endswith(report) for report in _ALL_REPORTS) for line in lines
            ),
        },
    )
