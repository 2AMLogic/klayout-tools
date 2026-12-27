"""The one record walk that the schematic-reading gates of ``klt netlist``
share (issue #10588).

:func:`klayout_tools.netlist_schematic_records.records` follows xschem's
reader; each gate selects from what it yields. So for any schematic, the
records a gate names start exactly where the walk starts a record with that
gate's defect, and each such record is named. Before the walk, three gates
kept private readers that disagreed on a backslash before a carriage
return, on carriage-return line endings and on a bare ``C`` tag.
"""

from __future__ import annotations

import re

import pytest

from klayout_tools.netlist_diagnostics import _empty_symbol_references
from klayout_tools.netlist_dropped_instances import _incomplete_instance_records
from klayout_tools.netlist_dropped_wires import _incomplete_wire_records
from klayout_tools.netlist_record_braces import _records_without_braces
from klayout_tools.netlist_schematic_records import line_number, records
from klayout_tools.netlist_short_records import _short_records
from test_netlist_record_braces import HEADER, R1, R2
from test_netlist_short_records import BRACKET_TEXT, _embedded

#: A layer count to walk with, as the gates do when xschem reports one.
LAYERS = 18
WIRE = "N 0 30 100 {lab=MID}"
INSTANCE = "C {devices/res.sym} 0 0 {name=X1 value=1k m=1}"
EMPTY = "C {} 0 0 0 0 {name=M1}"
#: A line record short of a coordinate, which takes the next line with it.
SHORT = "L 4 0 0 10"
RESISTORS = f"{R1}\n{R2}\n"
DEFECTS = f"{WIRE}\n{INSTANCE}\n{EMPTY}\n{SHORT}\n{RESISTORS}"

#: The text after ``HEADER`` of each sheet, and the resistors xschem keeps:
#: those whose ``C`` tag the walk starts a complete record of the sheet at.
#: ``_embedded()`` brings ``R0``, an ordinary instance of the embedded symbol.
SHEETS: dict[str, tuple[str, set[str]]] = {
    "plain": (DEFECTS, {"R2"}),
    "after-a-multiline-text": (
        f"T {{a\nb}} 0 0 0 0 0.4 0.4 {{}}\n{DEFECTS}",
        {"R2"},
    ),
    # xschem drops each carriage return before it looks at the character.
    "after-a-backslash-before-a-cr": (
        f"T {{a\\\r}}b}} 0 0 0 0 0.4 0.4 {{}}\n{DEFECTS}",
        {"R2"},
    ),
    "after-an-escaped-brace": (
        f"T {{a\\}} b}} 0 0 0 0 0.4 0.4 {{}}\n{DEFECTS}",
        {"R2"},
    ),
    "after-a-comment-with-a-brace": (f"# bias {{\nF {{\n{DEFECTS}", {"R2"}),
    # The short record in the definition takes the ``]`` with it, so the
    # sheet's records are read as the symbol's.
    "short-record-inside-an-embedded-symbol": (
        _embedded(f"{SHORT}\n") + f"{WIRE}\n{INSTANCE}\n{EMPTY}\n{RESISTORS}",
        {"R0"},
    ),
    "after-an-embedded-symbol": (_embedded() + DEFECTS, {"R0", "R2"}),
    # A loaded symbol's second definition is skipped by lines.
    "after-an-embedded-symbol-read-before": (
        _embedded()
        + _embedded(f"{SHORT}\n", "R9")
        + f"{WIRE}\n{INSTANCE}\n{EMPTY}\n{RESISTORS}",
        {"R0", "R9", "R1", "R2"},
    ),
    # The definition is read record by record, so the ``]`` in the string
    # does not close it.
    "after-an-embedded-string-with-a-bracket": (
        _embedded(BRACKET_TEXT) + DEFECTS,
        {"R0", "R2"},
    ),
    # xschem loads the instance and saves it back as one record.
    "bare-c-tag": (
        f"C\n{{devices/res.sym}} 0 0 0 0 {{name=R1 value=1k m=1}}\n{R2}\n",
        {"R1", "R2"},
    ),
    "cr-only-line-endings": (DEFECTS.replace("\n", "\r"), {"R2"}),
    # A rejected layer ends the record before any coordinate is read.
    "after-an-out-of-range-layer": (
        f"L 9999 0 0 10 0 {{}}\n{WIRE}\n{INSTANCE}\n{EMPTY}\n{RESISTORS}",
        {"R1", "R2"},
    ),
    "after-a-short-out-of-range-layer": (
        f"L 9999 0 0 10\n{WIRE}\n{INSTANCE}\n{EMPTY}\n{RESISTORS}",
        {"R1", "R2"},
    ),
    "fields-and-attributes-on-later-lines": (
        f"{WIRE}\nC\n\n{{devices/res.sym}} 0 0\n{{name=X1}}\n"
        f"{EMPTY}\n{SHORT}\n{RESISTORS}",
        {"R2"},
    ),
}


def _walk(data: bytes, layers: int | None = LAYERS) -> dict[int, object]:
    return {record.tag.start(): record for record in records(data, layers)}


def _on_lines(data: bytes, walk: dict, lines: list[int]) -> list:
    """The walked records that start on each of ``lines``."""
    found = []
    for line in lines:
        [record] = [
            record
            for record in walk.values()
            if line_number(data, record.tag.start()) == line
        ]
        found.append(record)
    return found


def _sheet_records(walk: dict) -> list:
    return [record for record in walk.values() if not record.embedded]


@pytest.mark.parametrize("sheet", SHEETS.values(), ids=SHEETS.keys())
def test_each_gate_names_the_sheet_records_the_walk_starts_with_its_defect(sheet):
    text, _ = sheet
    data = (HEADER + text).encode()
    walk = _walk(data)
    on_sheet = _sheet_records(walk)

    wires = _on_lines(
        data, walk, [line for line, _ in _incomplete_wire_records(data, LAYERS)]
    )
    assert wires == [
        record
        for record in on_sheet
        if record.tag.group() == b"N" and record.reader.failure is not None
    ]
    instances = _on_lines(
        data, walk, [line for line, _ in _incomplete_instance_records(data, LAYERS)]
    )
    assert instances == [
        record
        for record in on_sheet
        if record.tag.group() == b"C" and record.reader.failure is not None
    ]
    empty = _on_lines(
        data, walk, [line for line, _ in _empty_symbol_references(data, LAYERS)]
    )
    assert empty == [record for record in on_sheet if record.reader.empty_reference]

    without_braces = _records_without_braces(data, LAYERS)
    assert [start for start, *_ in without_braces] == [
        start
        for start, record in walk.items()
        if record.reader.consumed is not None and not record.embedded
    ]
    assert [resume for *_, resume in without_braces] == [
        walk[start].resume for start, *_ in without_braces
    ]

    # A short record is reported only when it took a later line with it,
    # which is this gate's own reading; where it starts is the walk's.
    short = _short_records(data, LAYERS)
    for start, end, _, resume, _ in short:
        [record] = [record for record in walk.values() if record.tag.start() == start]
        assert record.reader.failure is not None
        assert (end, resume) == (record.reader.failure.after, record.resume)


@pytest.mark.parametrize("sheet", SHEETS.values(), ids=SHEETS.keys())
def test_the_walk_keeps_the_resistors_xschem_does(sheet):
    text, kept = sheet
    data = (HEADER + text).encode()

    assert _kept_resistors(data) == kept


def _kept_resistors(data: bytes) -> set[str]:
    """The resistors whose ``C`` tag starts a complete record of the sheet."""
    kept = set()
    for record in _sheet_records(_walk(data)):
        reader = record.reader
        if record.tag.group() != b"C" or reader.failure or reader.empty_reference:
            continue
        kept.update(
            name.decode()
            for name in re.findall(
                rb"\{name=(R\d) ", data[record.tag.start() : record.resume]
            )
        )
    return kept


def test_the_issues_fixture_with_carriage_return_line_endings():
    """The version record, a wire short of a field, an empty reference and two
    resistors, each line ended by a carriage return alone."""
    data = (
        b"v {xschem version=3.4.7 file_version=1.2}\rN 1 2 {}\r"
        b"C {} 0 0 0 0 {name=a}\r" + RESISTORS.encode().replace(b"\n", b"\r")
    )

    assert _incomplete_wire_records(data) == [(2, "N 1 2 {}")]
    assert _empty_symbol_references(data) == [(3, "C {} 0 0 0 0 {name=a}")]
    assert _incomplete_instance_records(data) == []
    assert _records_without_braces(data) == []
    assert _kept_resistors(data) == {"R1", "R2"}


def test_a_record_is_named_by_its_tag_line_whatever_it_took_with_it():
    """``fields-and-attributes-on-later-lines``: the dropped instance by the
    line of its tag, the empty reference by its own, and the short record by
    the resistor it discarded."""
    text, _ = SHEETS["fields-and-attributes-on-later-lines"]
    data = (HEADER + text).encode()

    assert _incomplete_wire_records(data) == [(7, WIRE)]
    # The attributes open on a later line than the reference, so the record
    # is shown up to the reference's line only.
    assert _incomplete_instance_records(data) == [(8, "C {devices/res.sym} 0 0")]
    assert _empty_symbol_references(data) == [(12, EMPTY)]
    [(_, _, discarded, resume, report)] = _short_records(data, LAYERS)
    assert (data[discarded:resume], report) == (
        R1.encode(),
        "WARNING:  missing fields for LINE object, ignoring",
    )


def test_a_skipped_definition_that_never_closes_takes_the_rest_of_the_file():
    """The second definition of a loaded symbol is skipped a line at a time
    to the first ``]``; with none, nothing after it is read as the sheet's."""
    data = b"C {a.sym} 0 0 0 0 {name=x1}\n[\n]\n[\nK {}\nC {} 0 0 0 0 {name=M1}\n"

    assert [record.tag.group() for record in records(data)] == [b"C"]
