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
because the warning does not say which one it was. They are collected by
:mod:`klayout_tools.netlist_sources` and read by
:mod:`klayout_tools.netlist_schematic_records`, as every gate of ``klt
netlist`` does.

Kept out of :mod:`klayout_tools.netlist_diagnostics`, whose gates read the
export or xschem's output alone.
"""

from __future__ import annotations

from collections.abc import Iterable

from .netlist_export import NetlistError
from .netlist_schematic_records import (
    attributes_end,
    line_number,
    records,
    shown,
)
from .netlist_sources import sources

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


def _incomplete_instance_records(
    data: bytes, layer_count: int | None = None
) -> list[tuple[int, str]]:
    """``(line, record)`` for each instance record in schematic ``data`` that
    lacks its four placement fields.

    Like xschem, this takes the first string after a ``C`` tag as the symbol
    reference and reads the fields from there, on whichever lines they fall.
    It stops, as xschem does, at a ``C`` tag whose reference never closes.
    ``line`` is the tag's. ``record`` is the text through the attributes when
    they open on the reference's line, with each run of white space as one
    space, cut to 200 characters. An instance of an embedded symbol's
    definition is not a sheet's: xschem reports it in other words, which this
    gate does not match.
    """
    found: list[tuple[int, str]] = []
    for record in records(data, layer_count):
        reader = record.reader
        if record.tag.group() != b"C" or record.embedded or reader.failure is None:
            continue
        assert reader.reference_end is not None  # a field follows the reference
        start = record.tag.start()
        end = attributes_end(data, reader.reference_end)
        found.append((line_number(data, start), shown(data, start, end)))
    return found


def check_no_dropped_instance(
    stderr: str,
    schematic: str,
    work_dir: str,
    exported: Iterable[str],
    layer_count: int | None = None,
) -> None:
    """Fail when xschem dropped an instance record (issue #10552).

    ``stderr`` is xschem's. A run whose stderr has no such warning passes
    without reading anything. Otherwise this reads ``schematic`` and each
    schematic that the exported files (``exported``, file names in
    ``work_dir``) name in a ``** sch_path:`` comment, which xschem writes
    above a subcircuit it expands, and reports the instance records there
    that lack their placement fields. ``layer_count`` is the layer count
    xschem configured, when it reported one, which decides where an
    out-of-range drawing record ends. A named path that cannot be read here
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
    read: list[str] = []
    generators: list[str] = []
    located: list[dict[str, object]] = []
    for path, data in sources(schematic, work_dir, exported):
        if data is None:
            generators.append(path)
            continue
        read.append(path)
        located += [
            {"schematic": path, "line": line, "record": record}
            for line, record in _incomplete_instance_records(data, layer_count)
        ]
    listed = located[:_MAX_REPORTED_RECORDS]
    more = len(located) - len(listed)
    if listed:
        where = "; ".join(
            f"{found['schematic']} line {found['line']}: {found['record']!r}"
            for found in listed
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
            "incomplete_instance_records": listed,
            "incomplete_instance_record_count": len(located),
            "xschem_warning_count": warned,
        },
    )
