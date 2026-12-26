"""The ``klt netlist`` gate for a drawing or text record that is short of its
number fields (issue #10586).

xschem reads a record's numbers with ``fscanf``, which skips white space to
find each of them, line breaks included. A line, box, arc, polygon or text
record with fewer numbers than its tag asks for -- ``L 4 0 0 10`` has three
of its four coordinates -- therefore makes xschem read on into the following
lines. On a failed conversion xschem warns and discards the rest of the line
where fscanf stopped. An instance on that line never reaches the export.

The same warning can occur without any loss. For example, xschem stops on
the closing attributes of ``T {note} 0 0 0 0 0.4 {}`` and keeps the next
instance. Match the warning to the failed field and check its location
using the same record reader as the missing-braces gate.

Kept out of :mod:`klayout_tools.netlist_diagnostics`, whose gates read the
export or xschem's output alone.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .netlist_export import NetlistError
from .netlist_schematic_records import (
    LINE_BREAK_RE,
    TAG_RE,
    RecordReader,
    line_end,
    line_number,
    read_record,
    schematics,
    shown,
)

#: ``error.code`` of the gate (:func:`check_no_short_record`).
SHORT_DRAWING_RECORD_CODE = "short_drawing_record"

#: What xschem prints when a conversion fails in a drawing or text record, by
#: the tag and the step that failed (``load_text()``, ``load_line()``,
#: ``load_box()``, ``load_arc()`` and ``load_polygon()`` in 3.4.7's
#: ``save.c``). A report ends a line but need not start one: text that an rc
#: file or a generator left on stderr without a newline is in front of it.
#: A report is attributed to a record only when it is the one that record's
#: failure prints: a layer number xschem rejects prints a layer report and
#: ends the record before xschem attempts any coordinates.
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

# Polygon has separate diagnostics for an out-of-range layer and a failed
# conversion. The other three loaders use their layer warning for both.
_LAYER_REPORTS = {
    b"L": _REPORTS[b"L"]["l"],
    b"B": _REPORTS[b"B"]["l"],
    b"A": _REPORTS[b"A"]["l"],
    b"P": "WARNING: wrong layer number for POLYGON object, ignoring.",
}
_KNOWN_WARNINGS = _ALL_REPORTS.union(_LAYER_REPORTS.values())

#: How many records the message and ``error.short_drawing_records`` carry.
_MAX_REPORTED_RECORDS = 20


def _embedded_end(data: bytes, pos: int) -> int:
    """Where ``read_xschem_file()`` resumes after ``[``: just past the ``]``
    that closes an embedded symbol, or the end of the file.

    The records in between are the symbol's, not the schematic's. They are
    skipped a line at a time and not reported.
    """
    while (tag := TAG_RE.search(data, pos)) is not None:
        if tag.group() == b"]":
            return tag.end()
        pos = line_end(data, tag.end())
    return len(data)


def _resume_without_layer_count(
    reader: RecordReader, kind: bytes, reports: set[str]
) -> int:
    """Resolve a missing layer-count report if the drawing warnings suffice."""
    if reader.layer_end is None or _LAYER_REPORTS[kind] not in reports:
        return reader.pos
    rejected = line_end(reader.data, reader.layer_end)
    if rejected == reader.pos:
        return reader.pos
    # Accepting this layer would have printed a warning xschem never issued.
    # It must have discarded the rest of the header line instead.
    if reader.failure and _REPORTS[kind][reader.failure.step] not in reports:
        return rejected
    raise NetlistError(
        "xschem reported a layer error but did not provide its configured "
        "layer count. The next schematic record depends on that count. "
        "Check that the xschem binary runs the supplied --command and can "
        "write to the private output directory. Nothing was written.",
        code="xschem_layer_count_unavailable",
    )


def _short_records(
    data: bytes, layer_count: int | None = None, layer_reports: set[str] | None = None
) -> list[tuple[int, int, int, int, str]]:
    """Each drawing or text record in schematic ``data`` whose numbers ran out
    past a line break, and so made xschem discard the rest of a later line.

    One ``(start, end, discarded, resume, report)`` tuple of offsets and a
    string for each: the record runs from ``start`` to ``end``, the text
    xschem discarded with it runs from ``discarded`` to ``resume``, where the
    next record is read, and ``report`` is what xschem prints for it.
    """
    found: list[tuple[int, int, int, int, str]] = []
    pos = 0
    while (tag := TAG_RE.search(data, pos)) is not None:
        kind = tag.group()
        if kind == b"[":
            pos = line_end(data, _embedded_end(data, line_end(data, tag.end())))
            continue
        reader = read_record(data, tag, layer_count)
        pos = reader.pos
        if layer_reports:
            pos = _resume_without_layer_count(reader, kind, layer_reports)
            if pos != reader.pos:
                continue
        if kind not in _REPORTS or reader.failure is None:
            continue
        after, landing, step = reader.failure
        # An empty remainder or a comment discards no subsequent record.
        if (
            landing < pos
            and data[landing : landing + 1] != b"#"
            and LINE_BREAK_RE.search(data, after, landing)
        ):
            found.append((tag.start(), after, landing, pos, _REPORTS[kind][step]))
    return found


def check_no_short_record(
    stderr: str,
    schematic: str,
    work_dir: str,
    decks: Iterable[str],
    layer_count: int | None = None,
) -> None:
    """Fail when a drawing or text record that is short of its numbers made
    xschem discard the rest of a later line (issue #10586).

    ``stderr`` is xschem's, and ``decks`` the names of the files it wrote in
    ``work_dir``. A run whose stderr has none of xschem's reports for a
    dropped drawing or text record passes without reading anything: xschem
    dropped no such record, whatever klt's own reading would say. Otherwise
    this reads ``schematic`` and each schematic that the exported files name
    (see :func:`schematics`), following xschem's reader, and reports a record
    whose numbers ran out past a line break when the report its failure
    prints is on stderr. Measured on xschem 3.4.7: such a record discards the
    instance written after it, in the top sheet and in a subcircuit's
    schematic.

    A record that is short but stops on its own line, such as
    ``T {note} 0 0 0 0 0.4 {}``, costs only that record, and the run passes
    with the same warning on stderr. So does one that stops at the end of the
    file, or on a comment line.
    """
    warnings = [
        warning
        for line in stderr.split("\n")
        for warning in _KNOWN_WARNINGS
        if line.removesuffix("\r").endswith(warning)
    ]
    warning_count = sum(warning in _ALL_REPORTS for warning in warnings)
    if not warning_count:
        return
    reported = set(warnings)
    # A rejected layer can hide a later failed conversion only when xschem
    # emitted both warnings. Supported xschem supplies the exact count.
    layer_reports = reported if layer_count is None and len(warnings) > 1 else None
    count = 0
    listed: list[dict[str, Any]] = []
    for path, data in schematics(schematic, work_dir, decks):
        found = [
            item
            for item in _short_records(data, layer_count, layer_reports)
            if item[4] in reported
        ]
        count += len(found)
        listed += [
            {
                "schematic": path,
                "line": line_number(data, start),
                "record": shown(data, start, end),
                "discarded_line": line_number(data, discarded),
                "discarded": shown(data, discarded, resume),
            }
            for start, end, discarded, resume, _ in found[
                : _MAX_REPORTED_RECORDS - len(listed)
            ]
        ]
    if not count:
        return
    more = count - len(listed)
    raise NetlistError(
        f"{count} drawing or text record(s) are short of their number fields, "
        "so xschem read past a line break for the next number and discarded "
        "the rest of the line it stopped on: "
        + "; ".join(
            f"{item['schematic']} line {item['line']}: {item['record']!r} "
            f"discarded line {item['discarded_line']}: {item['discarded']!r}"
            for item in listed
        )
        + (f"; ... and {more} more" if more else "")
        + ". xschem then ignores the record and the rest of that line, so an "
        "instance or a wire written there is missing from the netlist and "
        "nothing was written. Add the missing numbers, or remove the record.",
        code=SHORT_DRAWING_RECORD_CODE,
        details={
            "short_drawing_records": listed,
            "short_drawing_record_count": count,
            "xschem_warning_count": warning_count,
        },
    )
