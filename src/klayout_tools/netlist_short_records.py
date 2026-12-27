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

A symbol embedded in a sheet (``[`` ... ``]``) is read one of two ways. The
first time xschem meets the symbol, ``load_sym_def()`` reads the definition
record by record, so a ``]`` inside a string does not close it, and a short
record there can discard the ``]`` line, after which the sheet's instances
are read as part of the symbol. Once the symbol is loaded, xschem skips a
definition a line at a time to the first line that starts with ``]``.

A symbol file (``.sym``) on disk is read by the same ``load_sym_def()``, so a
short record before a pin discards the pin with it (issue #10619): the
subcircuit and each instance of it then lack that port, and the exit status
says nothing. The decks name a subcircuit's symbol in a ``** sym_path:``
comment but never a primitive's, so the files are found from the instances'
references instead, on the symbol search path xschem reported. A symbol a
sheet embeds is that definition, whatever its file says, and is not read.

Kept out of :mod:`klayout_tools.netlist_diagnostics`, whose gates read the
export or xschem's output alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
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
    symbols,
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
#: The same for a record of an embedded symbol's definition, which
#: ``load_sym_def()`` reads and reports in its own words. It reads wires and
#: instances there too, and no other gate of ``klt netlist`` sees them.
_SYM = "l_s_d(): "
_SYM_LINE = _SYM + "WARNING:  missing fields for LINE object, ignoring"
_SYM_POLYGON = _SYM + "WARNING: missing fields for POLYGON object, ignoring"
_SYM_TEXT = _SYM + "WARNING:  missing fields for Text object, ignoring"
_SYM_INSTANCE = _SYM + "WARNING: missing fields for COMPONENT object, ignoring"
_EMBEDDED_REPORTS: dict[bytes, dict[str, str]] = {
    b"L": {"l": _SYM + "WARNING: wrong or missing line layer", "f": _SYM_LINE},
    b"B": {"l": _SYM + "WARNING: wrong or missing box layer", "f": _SYM_LINE},
    b"A": {
        "l": _SYM + "Wrong or missing arc layer",
        "f": _SYM + "WARNING: missing fields for ARC object, ignoring",
    },
    b"P": {
        "l": _SYM_POLYGON,
        "p": _SYM_POLYGON,
        "f": _SYM + "WARNING: missing fields for POLYGON object",
    },
    b"T": {"d": _SYM_TEXT, "f": _SYM_TEXT},
    b"N": {"f": _SYM_LINE},
    b"C": {"d": _SYM_INSTANCE, "f": _SYM_INSTANCE},
}
#: Every report above, once each.
_ALL_REPORTS = frozenset(
    report
    for table in (_REPORTS, _EMBEDDED_REPORTS)
    for reports in table.values()
    for report in reports.values()
)

# Polygon has separate diagnostics for an out-of-range layer and a failed
# conversion. The other three loaders use their layer warning for both.
_LAYER_REPORTS = {
    b"L": _REPORTS[b"L"]["l"],
    b"B": _REPORTS[b"B"]["l"],
    b"A": _REPORTS[b"A"]["l"],
    b"P": "WARNING: wrong layer number for POLYGON object, ignoring.",
}
_EMBEDDED_LAYER_REPORTS = {
    b"L": _EMBEDDED_REPORTS[b"L"]["l"],
    b"B": _EMBEDDED_REPORTS[b"B"]["l"],
    b"A": _EMBEDDED_REPORTS[b"A"]["l"],
    b"P": _SYM + "WARNING: wrong polygon layer",
}
_KNOWN_WARNINGS = _ALL_REPORTS.union(
    _LAYER_REPORTS.values(), _EMBEDDED_LAYER_REPORTS.values()
)

#: How many records the message and ``error.short_drawing_records`` carry.
_MAX_REPORTED_RECORDS = 20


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


def _resume_without_layer_count(
    reader: RecordReader, kind: bytes, reports: set[str], *, embedded: bool
) -> int:
    """Resolve a missing layer-count report if the drawing warnings suffice."""
    layer_reports = _EMBEDDED_LAYER_REPORTS if embedded else _LAYER_REPORTS
    failures = _EMBEDDED_REPORTS if embedded else _REPORTS
    if reader.layer_end is None or layer_reports[kind] not in reports:
        return reader.pos
    rejected = line_end(reader.data, reader.layer_end)
    if rejected == reader.pos:
        return reader.pos
    # Accepting this layer would have printed a warning xschem never issued.
    # It must have discarded the rest of the header line instead.
    if reader.failure and failures[kind][reader.failure.step] not in reports:
        return rejected
    raise NetlistError(
        "xschem reported a layer error but did not provide its configured "
        "layer count. The next schematic record depends on that count. "
        "Check that the xschem binary runs the supplied --command and can "
        "write to the private output directory. Nothing was written.",
        code="xschem_layer_count_unavailable",
    )


def _discarded_from(reader: RecordReader, kind: bytes, *, embedded: bool) -> int | None:
    """Where the text a failed record took from a later line starts, or
    ``None`` when it took none."""
    assert reader.failure is not None
    after, landing, step = reader.failure
    if embedded and kind == b"P" and step == "f":
        # The string search, not a discard, is what takes the later line.
        return None if reader.consumed is None else reader.consumed[1]
    # An empty remainder or a comment discards no subsequent record.
    if (
        landing < reader.pos
        and reader.data[landing : landing + 1] != b"#"
        and LINE_BREAK_RE.search(reader.data, after, landing)
    ):
        return landing
    return None


def _bracket(
    data: bytes,
    tag: re.Match[bytes],
    embedded: bool,
    instance: bytes | None,
    loaded: set[bytes | None],
    defined: set[bytes | None] | None = None,
) -> tuple[int, bool] | None:
    """For a ``[``, or the ``]`` that closes a definition being read: where
    xschem resumes, and whether it is then reading a definition. ``None`` for
    any other tag. A definition read here gains its symbol in ``defined``.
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
    if defined is not None:
        defined.add(instance)
    return line_end(data, tag.end()), True


def _short_records(
    data: bytes,
    layer_count: int | None = None,
    layer_reports: set[str] | None = None,
    loaded: set[bytes | None] | None = None,
    *,
    defined: set[bytes | None] | None = None,
    embedded: bool = False,
) -> list[tuple[int, int, int, int, str]]:
    """Each drawing or text record in schematic ``data`` whose numbers ran out
    past a line break, and so made xschem discard the rest of a later line.

    One ``(start, end, discarded, resume, report)`` tuple of offsets and a
    string for each: the record runs from ``start`` to ``end``, the text
    xschem discarded with it runs from ``discarded`` to ``resume``, where the
    next record is read, and ``report`` is what xschem prints for it.

    ``loaded`` holds the symbol references xschem has loaded before this
    sheet, and gains this sheet's; ``defined`` gains each reference whose
    embedded definition is read here. A symbol file starts inside its
    definition: read it with ``embedded=True``, as xschem's ``load_sym_def()``
    does, for its reports and its polygon rule.
    """
    found: list[tuple[int, int, int, int, str]] = []
    loaded = set() if loaded is None else loaded
    instances: set[bytes | None] = set()
    instance: bytes | None = None
    pos = 0
    while (tag := TAG_RE.search(data, pos)) is not None:
        kind = tag.group()
        bracket = _bracket(data, tag, embedded, instance, loaded, defined)
        if bracket is not None:
            pos, embedded = bracket
            continue
        reader = read_record(data, tag, layer_count, embedded=embedded)
        pos = reader.pos
        if layer_reports:
            pos = _resume_without_layer_count(
                reader, kind, layer_reports, embedded=embedded
            )
            if pos != reader.pos:
                continue
        if kind == b"C" and not embedded and reader.failure is None:
            if reader.name is not None:
                instance = reader.name
                instances.add(instance)
        table = _EMBEDDED_REPORTS if embedded else _REPORTS
        if kind not in table or reader.failure is None:
            continue
        discarded = _discarded_from(reader, kind, embedded=embedded)
        if discarded is not None:
            after, _, step = reader.failure
            found.append((tag.start(), after, discarded, pos, table[kind][step]))
    loaded |= instances
    return found


def _reports_on(stderr: str) -> Iterator[str]:
    """Each known warning on ``stderr``, one for each line: the longest, since
    an embedded symbol's report can end with a sheet's."""
    for line in stderr.split("\n"):
        line = line.removesuffix("\r")
        matches = [warning for warning in _KNOWN_WARNINGS if line.endswith(warning)]
        if matches:
            yield max(matches, key=len)


def check_no_short_record(
    stderr: str,
    schematic: str,
    work_dir: str,
    decks: Iterable[str],
    layer_count: int | None = None,
    search_path: Sequence[dict[str, str]] | None = None,
) -> None:
    """Fail when a drawing or text record that is short of its numbers made
    xschem discard the rest of a later line (issues #10586, #10619).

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

    The same reading covers the symbol files the instances load
    (see :func:`symbols`), found using the reported ``search_path`` entries
    in order. There the discarded line is a pin, and the port is missing
    from the subcircuit and from every instance of it. With
    ``search_path=None``, when klt could not read the search path, no symbol
    file is read. A symbol that no instance names is not loaded and not read,
    however short its records.

    A record that is short but stops on its own line, such as
    ``T {note} 0 0 0 0 0.4 {}``, costs only that record, and the run passes
    with the same warning on stderr. So does one that stops at the end of the
    file, or on a comment line.
    """
    warnings = list(_reports_on(stderr))
    warning_count = sum(warning in _ALL_REPORTS for warning in warnings)
    if not warning_count:
        return
    reported = set(warnings)
    # A rejected layer can hide a later failed conversion only when xschem
    # emitted both warnings. Supported xschem supplies the exact count.
    layer_reports = reported if layer_count is None and len(warnings) > 1 else None
    count = 0
    listed: list[dict[str, Any]] = []
    loaded: set[bytes | None] = set()
    defined: set[bytes | None] = set()

    def keep(
        where: str,
        path: str,
        data: bytes,
        found: list[tuple[int, int, int, int, str]],
    ) -> None:
        """Count the records and keep the first of them for the report."""
        nonlocal count, listed
        count += len(found)
        listed += [
            {
                where: path,
                "line": line_number(data, start),
                "record": shown(data, start, end),
                "discarded_line": line_number(data, discarded),
                "discarded": shown(data, discarded, resume),
            }
            for start, end, discarded, resume, _ in found[
                : _MAX_REPORTED_RECORDS - len(listed)
            ]
        ]

    for path, data in schematics(schematic, work_dir, decks):
        keep(
            "schematic",
            path,
            data,
            [
                item
                for item in _short_records(
                    data, layer_count, layer_reports, loaded, defined=defined
                )
                if item[4] in reported
            ],
        )
    # A symbol whose definition a sheet embeds is that definition; its file
    # is not what the run used.
    directories = (
        None if search_path is None else [entry["path"] for entry in search_path]
    )
    for path, data in symbols(loaded - defined, directories):
        keep(
            "symbol",
            path,
            data,
            [
                item
                for item in _short_records(
                    data, layer_count, layer_reports, embedded=True
                )
                if item[4] in reported
            ],
        )
    if not count:
        return
    more = count - len(listed)
    raise NetlistError(
        f"{count} drawing or text record(s) are short of their number fields, "
        "so xschem read past a line break for the next number and discarded "
        "the rest of the line it stopped on: "
        + "; ".join(
            f"{item.get('symbol', item.get('schematic'))} line {item['line']}: "
            f"{item['record']!r} discarded line {item['discarded_line']}: "
            f"{item['discarded']!r}"
            for item in listed
        )
        + (f"; ... and {more} more" if more else "")
        + ". xschem then ignores the record and the rest of that line, so an "
        "instance or a wire written there is missing from the netlist (after "
        "a discarded ']' of an embedded symbol, so are the records that "
        "follow), and a pin written there is missing from its symbol, its "
        "subcircuit and every instance of it. Nothing was written. Add the "
        "missing numbers, or remove the record.",
        code=SHORT_DRAWING_RECORD_CODE,
        details={
            "short_drawing_records": listed,
            "short_drawing_record_count": count,
            "xschem_warning_count": warning_count,
        },
    )
