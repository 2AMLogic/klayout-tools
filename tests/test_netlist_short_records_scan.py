"""klt's reading of a schematic for a drawing or text record that is short of
its number fields (issue #10586), with no xschem and no run.

``CASES`` comes from ``test_netlist_short_records.py``.
"""

from __future__ import annotations

import platform

import pytest

from klayout_tools import netlist_short_records as short_records
from klayout_tools.netlist_schematic_records import RECORD_SHAPES
from klayout_tools.netlist_short_records import _short_records
from test_netlist_short_records import (
    CASES,
    GLIBC_READING,
    HEADER,
    LINE,
    LINE_WARNING,
    R1,
    R2,
    _embedded,
    _then_resistors,
)


def test_an_unclosed_string_reads_to_the_end_and_is_not_reported():
    """xschem reads the rest of the file as the string, so nothing follows
    the record that could be discarded."""
    for tail in ("L 4 0 0 10 20 {a\nT\n", "Z {a\nT\n", "[\nG {}\nT\n"):
        data = (HEADER + f"{R1}\n{R2}\n" + tail).encode("utf-8")

        assert _short_records(data) == []


@pytest.mark.parametrize("name", CASES)
def test_scan_reports_each_record_that_takes_a_line(name):
    if name in GLIBC_READING and platform.libc_ver()[0] != "glibc":
        pytest.skip("this row states what xschem does on glibc")
    case = CASES[name]
    data = (HEADER + case.text).encode("utf-8")

    found = _short_records(data)

    assert [
        (data.count(b"\n", 0, start) + 1, data.count(b"\n", 0, discarded) + 1)
        for start, _, discarded, _, _ in found
    ] == case.reported


@pytest.mark.parametrize(("count", "record"), [(18, b"B 5 0 0 10"), (19, b"L 18")])
def test_layer_rejection_resumes_on_the_correct_record(count, record):
    data = _then_resistors("L 18\nB 5 0 0 10").encode()

    [(start, end, *_)] = _short_records(data, count)

    assert data[start:end] == record


def test_a_finding_carries_the_record_and_what_it_discarded():
    data = (HEADER + _then_resistors(LINE)).encode("utf-8")

    [(start, end, discarded, resume, report)] = _short_records(data)

    assert (data[start:end], data[discarded:resume]) == (LINE.encode(), R1.encode())
    assert report == LINE_WARNING


def test_what_glibc_keeps_of_a_number_is_not_part_of_the_discard():
    """glibc keeps ``N`` and the character after it when ``nan`` does not
    follow, so xschem's discard starts two characters on."""
    data = (HEADER + f"{LINE}\nN 0 0 10 0 {{}}\n" + R1 + "\n").encode("utf-8")

    [(_, _, discarded, resume, *_)] = _short_records(data)

    assert data[discarded:resume] == b"0 0 10 0 {}"


def test_a_record_may_read_its_numbers_from_several_lines():
    data = (HEADER + "L\n4\n0\n0\n10\n" + R1 + "\n").encode("utf-8")

    [(_, end, *_)] = _short_records(data)

    assert data[:end].endswith(b"L\n4\n0\n0\n10")


def test_a_large_polygon_point_count_is_followed_not_looped_through():
    """A million points are asked for and three numbers follow. The scan
    stops at the first one that is missing, as xschem does."""
    data = f"P 4 1000000\n0 0\n{R1}\n".encode()

    [(_, _, _, resume, *_)] = _short_records(data)

    assert data[:resume].endswith(R1.encode())


def test_a_rejected_layer_that_leaves_the_reader_where_it_stood_moves_it_not():
    """Without the layer count, a complete record whose layer warning is on
    stderr ends where the reader already stopped."""
    data = (HEADER + f"L 9999 0 0 10 0 {{}}\n{R1}\n").encode()
    reports = {short_records._LAYER_REPORTS[b"L"], LINE_WARNING}

    assert _short_records(data, None, layer_reports=reports) == []


def test_a_symbol_loaded_by_an_earlier_sheet_is_skipped_by_lines():
    """``loaded`` carries the symbols of the sheets read so far, and gains
    this sheet's."""
    data = (_embedded(f"{LINE}\n") + f"{R1}\n").encode("utf-8")
    loaded: set[bytes | None] = set()

    assert len(_short_records(data, loaded=loaded)) == 1
    assert b"{embed.sym}" in loaded
    assert _short_records(data, loaded=loaded) == []


@pytest.mark.parametrize(
    ("table", "kind"),
    [
        (table, kind)
        for table in (short_records._REPORTS, short_records._EMBEDDED_REPORTS)
        for kind in sorted(table)
    ],
)
def test_every_number_of_a_reported_record_has_its_report(table, kind):
    """A record is reported only through the report its failure prints, so
    each of its number steps has to name one. A step without an entry could
    never be attributed, and its record would be lost in silence."""
    steps = set(RECORD_SHAPES[kind]) & set("lpdf")

    assert steps <= table[kind].keys()
