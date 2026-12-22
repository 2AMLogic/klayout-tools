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
import re
from collections.abc import Iterable, Iterator

from .netlist_export import NetlistError

#: ``error.code`` of the gate (:func:`check_no_dropped_instance`).
INCOMPLETE_INSTANCE_RECORD_CODE = "incomplete_instance_record"

#: xschem's report of one dropped record (``load_inst()`` in 3.4.7's
#: ``save.c``). The reports it prints while loading a symbol say ``COMPONENT``
#: or ``INST`` instead, and do not match.
_DROPPED_INSTANCE_WARNING = "WARNING: missing fields for INSTANCE object"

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
#: The spellings ``%lf`` and ``%hd`` convert. glibc also converts an exponent
#: with no digits, such as ``1e`` (measured). Each field is matched on its
#: own, in order, because ``fscanf`` never gives back what an earlier field took.
_DOUBLE_RE = re.compile(
    _WS + r"[+-]?(?:inf(?:inity)?|nan(?:\(\w*\))?"
    r"|0x(?:[0-9a-f]+\.?[0-9a-f]*|\.[0-9a-f]+)(?:p[+-]?\d*)?"
    r"|(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d*)?)",
    re.ASCII | re.IGNORECASE,
)
_SHORT_RE = re.compile(_WS + r"[+-]?\d+", re.ASCII)
_PLACEMENT_FIELD_RES = (_DOUBLE_RE, _DOUBLE_RE, _SHORT_RE, _SHORT_RE)
#: The schematic xschem expanded for a subcircuit (``** sch_path: /abs/x.sch``).
_SCH_PATH_RE = re.compile(rb"^\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$", re.MULTILINE)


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


def _record_end(text: str, pos: int) -> int:
    """Offset just past the record being read at ``pos``: its first newline
    outside a ``{...}`` string. A string that never closes runs to the end."""
    while (found := _RECORD_BREAK_RE.search(text, pos)) is not None:
        if found.group() == "\n":
            return found.end()
        closed = _string_end(text, found.start())
        if closed is None:
            break
        pos = closed
    return len(text)


def _placement_end(text: str, pos: int) -> int | None:
    """Offset just past four placement fields read from ``pos``, or ``None``
    when fewer than four convert."""
    for field in _PLACEMENT_FIELD_RES:
        converted = field.match(text, pos)
        if converted is None:
            return None
        pos = converted.end()
    return pos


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
    pos = 0
    while (tag := _RECORD_TAG_RE.search(text, pos)) is not None:
        start = tag.start()
        if tag.group() != "C":
            pos = _record_end(text, start)
            continue
        brace = text.find("{", start)
        reference_end = _string_end(text, brace) if brace >= 0 else None
        if reference_end is None:
            break
        fields_end = _placement_end(text, reference_end)
        if fields_end is not None:
            pos = _record_end(text, fields_end)
            continue
        pos = _record_end(text, brace)
        line = text.count("\n", 0, start) + 1
        found.append((line, " ".join(text[start:pos].split())[:200]))
    return found


def _schematic_texts(paths: Iterable[str]) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of each distinct file in ``paths`` that can be read."""
    seen: set[str] = set()
    for path in paths:
        try:
            real = os.path.realpath(path)
            if real in seen:
                continue
            with open(real, "rb") as handle:
                text = handle.read().decode("utf-8", errors="replace")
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
    warned = stderr.count(_DROPPED_INSTANCE_WARNING)
    if not warned:
        return
    paths = [schematic]
    for name in exported:
        with open(os.path.join(work_dir, name), "rb") as handle:
            paths += [os.fsdecode(raw) for raw in _SCH_PATH_RE.findall(handle.read())]
    read: list[str] = []
    located: list[dict[str, object]] = []
    for path, text in _schematic_texts(paths):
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
    else:
        where = "klt found no such record in " + ", ".join(read)
    raise NetlistError(
        f"xschem dropped {warned} instance record(s) that lack placement "
        f"fields: {where}. An instance record is 'C {{symbol}} x y rotation "
        "flip {attributes}', and xschem ignores one without all four fields "
        "(its warning: 'missing fields for INSTANCE object'), so the instance "
        "would be missing from the netlist and nothing was written. Add the "
        "missing fields, or remove the record.",
        code=INCOMPLETE_INSTANCE_RECORD_CODE,
        details={
            "incomplete_instance_records": shown,
            "incomplete_instance_record_count": len(located),
            "xschem_warning_count": warned,
        },
    )
