"""The ``klt netlist`` gate for a record that has no ``{...}`` (issue #10575).

xschem reads a record's ``{...}`` string by skipping everything up to the
next ``{``, line breaks included (``load_ascii_string()`` in 3.4.7's
``save.c``). A record written without one, such as the wire
``N 0 30 100 30``, therefore takes the first ``{...}`` of a later record.
xschem discards the text it skipped on the way, and then the rest of the
line that string ends on. Whatever lay there is never created: an instance,
a wire, or every remaining record when no ``{`` follows at all. The export
carries no trace of it, and xschem's stderr names it only sometimes: a
consumed instance leaves a ``SKIPPING |...|`` echo of its placement fields,
and a consumed wire leaves nothing.

So :func:`check_no_record_without_braces` reads the schematics, following
xschem's reader one record at a time, and fails the run when a record's
string is found past text on a later line.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .netlist_export import NetlistError
from .netlist_schematic_records import (
    TAG_RE,
    line_end,
    line_number,
    read_record,
    schematics,
    shown,
)

#: ``error.code`` of the gate (:func:`check_no_record_without_braces`).
RECORD_WITHOUT_BRACES_CODE = "record_without_braces"

#: How many records the message and ``error.records_without_braces`` carry.
_MAX_REPORTED_RECORDS = 20
_EMBEDDED_DEPTH = {b"[": 1, b"]": -1}


def _records_without_braces(
    data: bytes, layer_count: int | None = None
) -> list[tuple[int, int, int, int]]:
    """Each record in schematic ``data`` whose string xschem finds past text
    on a later line.

    One ``(start, end, consumed, resume)`` tuple of offsets for each: the
    record runs from ``start`` to ``end``, and the text xschem consumed with
    it runs from ``consumed`` to ``resume``, where the next record is read.
    Records of an embedded symbol (between ``[`` and ``]``) are followed
    and not reported.
    """
    found: list[tuple[int, int, int, int]] = []
    pos = depth = 0
    while (tag := TAG_RE.search(data, pos)) is not None:
        kind = tag.group()
        if kind in _EMBEDDED_DEPTH:
            depth = max(0, depth + _EMBEDDED_DEPTH[kind])
            pos = line_end(data, tag.end())
            continue
        reader = read_record(data, tag, layer_count)
        pos = reader.pos
        consumed = reader.consumed
        if consumed is not None and not depth:
            found.append((tag.start(), consumed[0], consumed[1], pos))
    return found


def check_no_record_without_braces(
    schematic: str, work_dir: str, decks: Iterable[str], layer_count: int | None = None
) -> None:
    """Fail when a record with no ``{...}`` consumed later text (issue #10575).

    Reads ``schematic`` and each subcircuit schematic that the exported
    files (``decks``, file names in ``work_dir``) name; see
    :func:`schematics` for which. Measured on xschem 3.4.7, in the top sheet
    and in a subcircuit's schematic: a wire, a line, a box, an arc, a
    polygon, a text, an instance or a ``G`` record without its string takes
    the next record's, and an instance or a wire consumed that way is absent
    from the export.

    A record passes when its string follows on its own line, when only white
    space (line breaks included) or whole comment lines precede the string,
    and when it is the last record of the file, which xschem keeps. Text in
    front of the string on the record's own line passes too: xschem discards
    that text and no other record.
    """
    count = 0
    listed: list[dict[str, Any]] = []
    for path, data in schematics(schematic, work_dir, decks):
        found = _records_without_braces(data, layer_count)
        count += len(found)
        listed += [
            {
                "schematic": path,
                "line": line_number(data, start),
                "record": shown(data, start, end),
                "consumed_line": line_number(data, consumed),
                "consumed": shown(data, consumed, resume),
            }
            for start, end, consumed, resume in found[
                : _MAX_REPORTED_RECORDS - len(listed)
            ]
        ]
    if not count:
        return
    more = count - len(listed)
    raise NetlistError(
        f"{count} record(s) have no {{...}} string, so xschem read "
        "past each one for it and consumed the text on the way: "
        + "; ".join(
            f"{item['schematic']} line {item['line']}: {item['record']!r} "
            f"consumed line {item['consumed_line']}: {item['consumed']!r}"
            for item in listed
        )
        + (f"; ... and {more} more" if more else "")
        + ". xschem takes the next {...} it finds for such a record and "
        "discards what it skipped and the rest of that line, so a consumed "
        "record can be missing from the netlist. Nothing was written. "
        "Give each record its own {...} (an empty {} is enough), or remove "
        "the record.",
        code=RECORD_WITHOUT_BRACES_CODE,
        details={
            "records_without_braces": listed,
            "record_without_braces_count": count,
        },
    )
