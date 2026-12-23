"""The ``klt netlist`` gate for an instance record xschem drops (issue #10552).

xschem reads an instance record as a symbol reference followed by four
placement fields: x, y, rotation and flip. When fewer than four convert,
it prints ``WARNING: missing fields for INSTANCE object, ignoring.`` on
stderr, discards the rest of that line and carries on. The instance is never
created, so its device is absent from the export, and the export itself
carries no trace of it. Measured on xschem 3.4.7 for the top sheet and for a
subcircuit's schematic: one warning for each dropped record, and none for a
record xschem keeps.

:func:`check_no_dropped_instance` fails the run on that warning. The warning
decides the failure; the schematics are then read only to name the record,
because the warning does not say which one it was.

Kept out of :mod:`klayout_tools.netlist_diagnostics`, whose gates read the
export or xschem's output alone.
"""

from __future__ import annotations

import os
import platform
import re
from collections.abc import Iterable, Iterator

from .netlist_export import NetlistError

#: ``error.code`` of the gate (:func:`check_no_dropped_instance`).
INCOMPLETE_INSTANCE_RECORD_CODE = "incomplete_instance_record"

#: xschem's report of one dropped record (``load_inst()`` in 3.4.7's
#: ``save.c``). The reports it prints while loading a symbol say ``COMPONENT``
#: or ``INST`` instead, and do not match.
#:
#: xschem ends the report with a newline but does not start a line for it.
#: Text that an rc file or a generator left on stderr without a newline is in
#: front of it on the same line, so the report is matched at a line's end.
#: xschem's echo of a record's leftover text (``SKIPPING |...|``) ends in
#: ``|`` and does not match.
_DROPPED_INSTANCE_WARNING = "WARNING: missing fields for INSTANCE object, ignoring."

#: How many records the message and ``error.incomplete_instance_records`` carry.
_MAX_REPORTED_RECORDS = 20

#: The white space C's ``isspace()`` knows, which is what xschem's reads skip.
_WS = r"[ \t\n\r\f\v]*"
#: A record's tag: the first character after the previous record that is not
#: white space. ``C`` is an instance.
_RECORD_TAG_RE = re.compile(r"[^ \t\n\r\f\v]")
#: Where a record can end: at a newline, unless a ``{...}`` string opens first.
_RECORD_BREAK_RE = re.compile(r"[{\n]")
_STRING_BREAK_RE = re.compile(r"[\\}]")
# Number of braced strings per known non-instance record. xschem ignores
# the rest of the line after the last string, including unmatched braces.
_RECORD_STRINGS = {**dict.fromkeys("vGKVSENLPAB", 1), "T": 2, "#": 0, "F": 0}


def _placement_fields(*, allow_bare_exponent: bool) -> tuple[re.Pattern[str], ...]:
    """The two doubles and two shorts that xschem reads with fscanf."""
    digits = r"\d*" if allow_bare_exponent else r"\d+"
    double = re.compile(
        _WS + r"[+-]?(?:inf(?:inity)?|nan(?:\(\w*\))?"
        rf"|0x(?:[0-9a-f]+\.?[0-9a-f]*|\.[0-9a-f]+)(?:p[+-]?{digits})?"
        rf"|(?:\d+\.?\d*|\.\d+)(?:e[+-]?{digits})?)",
        re.ASCII | re.IGNORECASE,
    )
    short = re.compile(_WS + r"[+-]?\d+", re.ASCII)
    return double, double, short, short


# glibc converts a dangling exponent such as "1e+"; macOS rejects it.
_PLACEMENT_FIELD_RES = _placement_fields(
    allow_bare_exponent=platform.libc_ver()[0] == "glibc"
)
#: The schematic xschem expanded for a subcircuit (``** sch_path: /abs/x.sch``).
_SCH_PATH_RE = re.compile(
    rb"^(?:\* expanding[ \t]+symbol:[ \t]+([^\r\n]+?) # of pins=\d+\r?\n"
    rb"\*\* sym_path:[^\n]*\n)?\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$",
    re.MULTILINE,
)


def _string_end(text: str, pos: int) -> int | None:
    """Offset just past the ``{...}`` string that opens at ``pos``, or
    ``None`` when it never closes.

    It closes at its first ``}`` that no backslash escapes.
    """
    pos += 1
    while (found := _STRING_BREAK_RE.search(text, pos)) is not None:
        if found.group() == "}":
            return found.end()
        pos = found.end() + 1
    return None


def _line_end(text: str, pos: int) -> int:
    newline = text.find("\n", pos)
    return len(text) if newline < 0 else newline + 1


def _record_end(text: str, pos: int, strings: int | None = None) -> int:
    """Skip a record's braced strings and discard the rest of its last line.

    Unknown tags can have any number of strings. Comments and F records
    have none. A text has two (text and properties), and an ordinary drawing
    or header record has one. Braces in trailing garbage do not open strings.
    """
    while strings != 0 and (found := _RECORD_BREAK_RE.search(text, pos)):
        if found.group() == "\n":
            return found.end()
        closed = _string_end(text, found.start())
        if closed is None:
            return len(text)
        pos = closed
        if strings is not None:
            strings -= 1
    return _line_end(text, pos)


def _instance_end(text: str, start: int) -> tuple[int, str | None]:
    """Return the next record offset and a snippet if xschem drops this one."""
    brace = text.find("{", start)
    reference_end = _string_end(text, brace) if brace >= 0 else None
    if reference_end is None:
        return len(text), None
    # load_inst returns before reading placement when the symbol name is empty.
    reference = text[brace + 1 : reference_end - 1].lstrip("\r")
    if not reference or reference.startswith("\0"):
        return _line_end(text, reference_end), None
    pos = reference_end
    for field in _PLACEMENT_FIELD_RES:
        converted = field.match(text, pos)
        if converted is None:
            # fscanf has skipped whitespace (possibly a newline). xschem
            # discards the line where conversion failed. For display, keep
            # the original record, including any multiline attribute string.
            failed = _RECORD_TAG_RE.search(text, pos)
            end = _line_end(text, failed.start()) if failed else len(text)
            snippet_end = _record_end(text, reference_end, strings=1)
            return end, " ".join(text[start:snippet_end].split())[:200]
        pos = converted.end()
    # load_ascii_string reads the next braced string even across newlines.
    attrs = text.find("{", pos)
    closed = _string_end(text, attrs) if attrs >= 0 else None
    return _line_end(text, closed) if closed is not None else len(text), None


def _incomplete_instance_records(text: str) -> list[tuple[int, str]]:
    """``(line, record)`` for each instance record in schematic ``text`` that
    lacks its four placement fields.

    Like xschem, this takes the first string after a ``C`` tag as the symbol
    reference and reads the fields from there, on whichever lines they fall.
    It stops, as xschem does, at a ``C`` tag whose reference never closes.
    ``line`` is the tag's. ``record`` is the record with each run of white
    space as one space, cut to 200 characters.
    """
    found: list[tuple[int, str]] = []
    pos = previous = 0
    line = 1
    while (tag := _RECORD_TAG_RE.search(text, pos)) is not None:
        start = tag.start()
        kind = tag.group()
        if kind == "C":
            pos, record = _instance_end(text, start)
            if record is not None:
                line += text.count("\n", previous, start)
                previous = start
                found.append((line, record))
        else:
            pos = _record_end(text, start, _RECORD_STRINGS.get(kind))
    return found


def _exported_sources(
    work_dir: str, exported: Iterable[str]
) -> Iterator[tuple[str, bool]]:
    """Yield each sch_path and whether its expansion explicitly calls a generator."""
    for name in exported:
        with open(os.path.join(work_dir, name), "rb") as handle:
            for symbol, path in _SCH_PATH_RE.findall(handle.read()):
                command, opening, _ = symbol.partition(b"(")
                generated = (
                    bool(opening)
                    and symbol.endswith(b")")
                    and (os.path.basename(command) == os.path.basename(path))
                )
                yield os.fsdecode(path), generated


def _schematic_texts(
    paths: Iterable[tuple[str, bool]],
) -> Iterator[tuple[str, str | None]]:
    """Yield distinct readable schematics. A generator has no on-disk schematic text."""
    seen: set[str] = set()
    for path, generated in paths:
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            if generated:
                text = None
            else:
                with open(real, "rb") as handle:
                    # is_xschem_file in xschem.tcl also recognizes generator
                    # scripts by their shebang, regardless of file extension.
                    text = (
                        None
                        if handle.peek(2).startswith(b"#!")
                        else handle.read().decode("utf-8", errors="replace")
                    )
        except (OSError, ValueError):  # ValueError: a NUL byte in the path
            continue
        seen.add(real)
        yield path, text


def check_no_dropped_instance(
    stderr: str, schematic: str, work_dir: str, exported: Iterable[str]
) -> None:
    """Fail when xschem dropped an instance record (issue #10552).

    ``stderr`` is xschem's. A run whose stderr has no such warning passes
    without reading anything. Otherwise this reads ``schematic`` and each
    schematic that the exported files (``exported``, file names in
    ``work_dir``) name in a ``** sch_path:`` comment, which xschem writes
    above a subcircuit it expands, and reports the instance records there
    that lack their placement fields. A named path that cannot be read here
    is skipped, and a run can fail with no record located.

    The run fails whether or not the dropped instance would have reached the
    netlist. A title block, or an instance with ``spice_ignore`` set, is
    dropped with the same warning. xschem drops the record before it loads
    the symbol, so nothing says whether the instance would have been netlisted.
    """
    warned = sum(
        line.removesuffix("\r").endswith(_DROPPED_INSTANCE_WARNING)
        for line in stderr.split("\n")
    )
    if not warned:
        return
    paths = [(schematic, False), *_exported_sources(work_dir, exported)]
    read: list[str] = []
    generators: list[str] = []
    located: list[dict[str, object]] = []
    for path, text in _schematic_texts(paths):
        if text is None:
            generators.append(path)
            continue
        read.append(path)
        located += [
            {"schematic": path, "line": line, "record": record}
            for line, record in _incomplete_instance_records(text)
        ]
    shown = located[:_MAX_REPORTED_RECORDS]
    more = len(located) - len(shown)
    if shown:
        where = "; ".join(
            f"{found['schematic']} line {found['line']}: {found['record']!r}"
            for found in shown
        ) + (f"; ... and {more} more" if more else "")
    elif read:
        where = "klt found no such record in " + ", ".join(read)
    else:
        where = "klt could not locate the record in a readable schematic"
    remedy = "Add the missing fields, or remove the record."
    if generators and len(located) < warned:
        where += ". Check the generator output for " + ", ".join(generators)
        remedy += " A record in generator output is fixed in the generator."
    raise NetlistError(
        f"xschem dropped {warned} instance record(s) that lack placement "
        f"fields: {where}. An instance record is 'C {{symbol}} x y rotation "
        "flip {attributes}', and xschem ignores one without all four fields "
        "(its warning: 'missing fields for INSTANCE object'), so the instance "
        f"would be missing from the netlist and nothing was written. {remedy}",
        code=INCOMPLETE_INSTANCE_RECORD_CODE,
        details={
            "incomplete_instance_records": shown,
            "incomplete_instance_record_count": len(located),
            "xschem_warning_count": warned,
        },
    )
