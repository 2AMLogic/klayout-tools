"""The ``klt netlist`` gate for a wire record xschem drops (issue #10559).

xschem reads a wire record as four coordinates and an attribute string:
``N x1 y1 x2 y2 {attributes}``. When fewer than four coordinates convert, it
prints ``WARNING:  missing fields for WIRE object, ignoring`` on stderr,
discards the rest of that line and carries on. The pins the wire joined then
export on separate nets, and the export itself carries no trace of the wire.

:func:`check_no_dropped_wire` fails the run on that warning. The warning
decides the failure; the schematics are then read only to name the record,
because the warning does not say which one it was. They are read with the
shared record reader of :mod:`klayout_tools.netlist_schematic_records`, so
every gate of ``klt netlist`` names the same record for the same bytes.
"""

from __future__ import annotations

from collections.abc import Iterable

from .netlist_export import NetlistError
from .netlist_schematic_records import line_number, records, shown
from .netlist_sources import schematics

#: ``error.code`` of the gate (:func:`check_no_dropped_wire`).
INCOMPLETE_WIRE_RECORD_CODE = "incomplete_wire_record"

#: xschem's report of one dropped wire (measured on 3.4.7). It ends a line but
#: need not start one: text that an rc file left on stderr without a newline
#: is in front of it. xschem's echo of a record's leftover text
#: (``SKIPPING |...|``) ends in ``|`` and does not match.
_DROPPED_WIRE_WARNING = "WARNING:  missing fields for WIRE object, ignoring"

#: How many records the message and ``error.incomplete_wire_records`` carry.
_MAX_REPORTED_RECORDS = 20


def _incomplete_wire_records(
    data: bytes, layer_count: int | None = None
) -> list[tuple[int, str]]:
    """``(line, record)`` for each wire in schematic ``data`` that xschem drops.

    ``line`` is the ``N`` tag's. ``record`` is the text xschem discards, with
    each run of white space as one space, cut to 200 characters. A wire of an
    embedded symbol's definition is not a sheet's: xschem reports it in other
    words, which this gate does not match.
    """
    found: list[tuple[int, str]] = []
    for record in records(data, layer_count):
        reader = record.reader
        if (
            record.tag.group() == b"N"
            and not record.embedded
            and reader.failure is not None
        ):
            start = record.tag.start()
            found.append((line_number(data, start), shown(data, start, reader.pos)))
    return found


def check_no_dropped_wire(
    stderr: str,
    schematic: str,
    work_dir: str,
    exported: Iterable[str],
    layer_count: int | None = None,
) -> None:
    """Fail when xschem dropped a wire record (issue #10559).

    ``stderr`` is xschem's, and ``exported`` the names of the files it wrote
    in ``work_dir``; ``layer_count`` is the layer count xschem configured, when
    it reported one, which decides where an out-of-range drawing record ends.
    A run whose stderr has no such warning passes without reading anything. A
    run can fail with no record located.
    """
    warned = sum(
        line.removesuffix("\r").endswith(_DROPPED_WIRE_WARNING)
        for line in stderr.split("\n")
    )
    if not warned:
        return
    read: list[str] = []
    located: list[dict[str, object]] = []
    for path, data in schematics(schematic, work_dir, exported):
        read.append(path)
        located += [
            {"schematic": path, "line": line, "record": record}
            for line, record in _incomplete_wire_records(data, layer_count)
        ]
    listed = located[:_MAX_REPORTED_RECORDS]
    where = "; ".join(
        f"{found['schematic']} line {found['line']}: {found['record']!r}"
        for found in listed
    )
    if len(located) > len(listed):
        where += f"; ... and {len(located) - len(listed)} more"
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
            "incomplete_wire_records": listed,
            "incomplete_wire_record_count": len(located),
            "xschem_warning_count": warned,
        },
    )
