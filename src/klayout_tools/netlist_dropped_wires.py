"""The ``klt netlist`` gate for a wire record xschem drops (issue #10559).

xschem reads a wire record as four coordinates and an attribute string:
``N x1 y1 x2 y2 {attributes}``. When fewer than four coordinates convert, it
prints ``WARNING:  missing fields for WIRE object, ignoring`` on stderr,
discards the rest of that line and carries on. The pins the wire joined then
export on separate nets, and the export itself carries no trace of the wire.

:func:`check_no_dropped_wire` fails the run on that warning. The warning
decides the failure; the schematics are then read only to name the record,
because the warning does not say which one it was.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator

from .netlist_export import NetlistError

#: ``error.code`` of the gate (:func:`check_no_dropped_wire`).
INCOMPLETE_WIRE_RECORD_CODE = "incomplete_wire_record"

#: xschem's report of one dropped wire (measured on 3.4.7). It ends a line but
#: need not start one: text that an rc file left on stderr without a newline
#: is in front of it. xschem's echo of a record's leftover text
#: (``SKIPPING |...|``) ends in ``|`` and does not match.
_DROPPED_WIRE_WARNING = "WARNING:  missing fields for WIRE object, ignoring"

#: How many records the message and ``error.incomplete_wire_records`` carry.
_MAX_REPORTED_RECORDS = 20

#: The schematic xschem expanded for a subcircuit (``** sch_path: /abs/x.sch``).
_SCH_PATH_RE = re.compile(rb"^\*\*[ \t]*sch_path:[ \t]*(.*?)[ \t]*\r?$", re.MULTILINE)

#: A record's tag: the first character after the previous record that is not
#: white space. ``N`` is a wire.
_TAG_RE = re.compile(r"\S", re.ASCII)
#: One coordinate, and the white space (newlines too) xschem skips before it.
_COORDINATE_RE = re.compile(
    r"\s*[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d*)?", re.ASCII | re.IGNORECASE
)
#: What xschem discards when a coordinate does not convert: the rest of the
#: line it stopped on, which is a later one if it skipped newlines to get there.
_DISCARDED_RE = re.compile(r"\s*[^\n]*\n?", re.ASCII)

# A record ends with the line its last ``{...}`` string closes on. A string
# closes at its first ``}`` that no backslash escapes, and can span lines.
_STRING = r"\{(?:[^\\}]|\\.)*\}"
_TAILS = [
    re.compile(rf"(?:[^{{]*{_STRING}){{{strings}}}[^\n]*\n?", re.DOTALL)
    for strings in range(3)
]
#: The tail of each record type xschem knows, by how many strings it reads.
_RECORD_TAILS = {
    **dict.fromkeys("#F", _TAILS[0]),
    **dict.fromkeys("vGKVSENLPAB", _TAILS[1]),
    **dict.fromkeys("CT", _TAILS[2]),
}
#: The tail of any other record: every string that opens before the line ends.
_UNKNOWN_TAIL = re.compile(rf"(?:[^{{\n]|{_STRING})*(?:\n|\Z)", re.DOTALL)


def _incomplete_wire_records(text: str) -> list[tuple[int, str]]:
    """``(line, record)`` for each wire in schematic ``text`` that xschem drops.

    ``line`` is the ``N`` tag's. ``record`` is the text xschem discards, with
    each run of white space as one space, cut to 200 characters.
    """
    found: list[tuple[int, str]] = []
    pos = 0
    while (tag := _TAG_RE.search(text, pos)) is not None:
        start, pos = tag.span()
        fields = 0 if tag.group() == "N" else 4
        while fields < 4 and (field := _COORDINATE_RE.match(text, pos)) is not None:
            pos = field.end()
            fields += 1
        dropped = fields < 4
        tail = _DISCARDED_RE if dropped else _RECORD_TAILS.get(tag[0], _UNKNOWN_TAIL)
        rest = tail.match(text, pos)
        if rest is None:  # A string never closes, so xschem reads to the end.
            break
        pos = rest.end()
        if dropped:
            line = text.count("\n", 0, start) + 1
            found.append((line, " ".join(text[start:pos].split())[:200]))
    return found


def _schematic_texts(
    schematic: str, work_dir: str, exported: Iterable[str]
) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of ``schematic`` and of each distinct schematic that
    the ``exported`` files in ``work_dir`` name in a ``** sch_path:`` comment.

    A file that cannot be read here is skipped. So is a script: for a
    generated subcircuit the comment names the generator, and the schematic it
    printed is not on disk.
    """
    paths = [schematic]
    for name in exported:
        with open(os.path.join(work_dir, name), "rb") as handle:
            paths += map(os.fsdecode, _SCH_PATH_RE.findall(handle.read()))
    seen: set[str] = set()
    for path in paths:
        real = os.path.realpath(path)
        if real in seen:
            continue
        seen.add(real)
        try:
            with open(real, "rb") as handle:
                data = handle.read()
        except OSError:
            continue
        if not data.startswith(b"#!"):
            yield path, data.decode("utf-8", errors="replace")


def check_no_dropped_wire(
    stderr: str, schematic: str, work_dir: str, exported: Iterable[str]
) -> None:
    """Fail when xschem dropped a wire record (issue #10559).

    ``stderr`` is xschem's, and ``exported`` the names of the files it wrote
    in ``work_dir``. A run whose stderr has no such warning passes without
    reading anything. A run can fail with no record located.
    """
    warned = sum(
        line.removesuffix("\r").endswith(_DROPPED_WIRE_WARNING)
        for line in stderr.split("\n")
    )
    if not warned:
        return
    read: list[str] = []
    located: list[dict[str, object]] = []
    for path, text in _schematic_texts(schematic, work_dir, exported):
        read.append(path)
        located += [
            {"schematic": path, "line": line, "record": record}
            for line, record in _incomplete_wire_records(text)
        ]
    shown = located[:_MAX_REPORTED_RECORDS]
    where = "; ".join(
        f"{found['schematic']} line {found['line']}: {found['record']!r}"
        for found in shown
    )
    if len(located) > len(shown):
        where += f"; ... and {len(located) - len(shown)} more"
    if len(located) < warned:
        where += f"{'. ' if where else ''}klt located {len(located)} of them in "
        where += ", ".join(read) or "no readable schematic"
    raise NetlistError(
        f"xschem dropped {warned} wire record(s) that lack coordinates: {where}. "
        "A wire record is 'N x1 y1 x2 y2 {attributes}', and xschem ignores one "
        "without all four coordinates (its warning: 'missing fields for WIRE "
        "object'), so pins the wire joins would be on separate nets and nothing "
        "was written. Add the missing coordinates, or remove the record.",
        code=INCOMPLETE_WIRE_RECORD_CODE,
        details={
            "incomplete_wire_records": shown,
            "incomplete_wire_record_count": len(located),
            "xschem_warning_count": warned,
        },
    )
