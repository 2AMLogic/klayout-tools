"""``klt netlist`` fails on a drawing or text record that is short of its
number fields in a symbol file, and so takes a pin with it (issue #10619).

The stub half of the symbol cases, in ``test_netlist_short_records.py``'s
style: the gate runs on a schematic whose instance names a ``.sym``, with the
warning xschem 3.4.7 printed for the symbol and the search path to find the
file on. ``test_netlist_short_records_symbols_real_xschem.py`` runs real
xschem on the same fixtures.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest

from klayout_tools import netlist_schematic_records as schematic_records
from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_schematic_records import symbols
from klayout_tools.netlist_search_path import SEARCH_SOURCE_RC_OR_DEFAULT
from klayout_tools.netlist_short_records import check_no_short_record
from test_netlist_short_records import (
    CONTROL,
    HEADER,
    LINE,
    LINE_WARNING,
    R1,
    TEXT_WARNING,
    _schematic,
)

# --------------------------------------------------------------------------- #
# A symbol file (issue #10619)
# --------------------------------------------------------------------------- #

#: What xschem 3.4.7 printed for a short ``L`` before a pin of a ``.sym``:
#: ``load_sym_def()`` reads the file and prefixes its reports.
SYMBOL_LINE_WARNING = "l_s_d(): " + LINE_WARNING
#: A subcircuit's symbol: its header and pin ``A`` are the live module's
#: ``_CHILD_SYMBOL``, and a case's record goes on the line before pin ``Z``.
CHILD_HEADER = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
    'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
    "V {}\nS {}\nE {}\nB 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
)
PIN_Z = "B 5 7.5 -2.5 12.5 2.5 {name=Z dir=inout}"
#: The issue's five records and what xschem 3.4.7 printed for each before a
#: pin: ``load_sym_def()``'s words, which the live module confirms. A box
#: reports a LINE object.
SYMBOL_RECORDS = {
    LINE: SYMBOL_LINE_WARNING,
    "B 4 0 0 10": SYMBOL_LINE_WARNING,
    "A 4 0 0 5 0": "l_s_d(): WARNING: missing fields for ARC object, ignoring",
    "P 4 2 0 0 10": "l_s_d(): WARNING: missing fields for POLYGON object",
    "T {note} 0 0 0 0 0.4": "l_s_d(): " + TEXT_WARNING.replace("TEXT", "Text"),
}
#: The instance that loads the symbol, and the sheet holding it.
X1 = "C {foo.sym} 0 0 0 0 {name=x1}"


def _symbol(tmp_path: Path, record: str, name: str = "foo.sym", place=None) -> str:
    """A symbol file with ``record`` on the line before pin ``Z``, beside the
    sheet or in ``place``."""
    path = (tmp_path if place is None else place) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(CHILD_HEADER + f"{record}\n{PIN_Z}\n", encoding="utf-8")
    return str(path)


def _search_path(*directories: Path) -> list[dict[str, str]]:
    return [
        {"path": str(directory), "source": SEARCH_SOURCE_RC_OR_DEFAULT}
        for directory in directories
    ]


def _symbol_gate(schematic: str, tmp_path: Path, stderr: str = SYMBOL_LINE_WARNING):
    """The gate as ``run_netlist`` calls it: the sheet's directory is the
    symbol search path, and no deck names a symbol."""
    check_no_short_record(
        stderr, schematic, str(tmp_path), [], search_path=_search_path(tmp_path)
    )


@pytest.mark.parametrize(("record", "warning"), list(SYMBOL_RECORDS.items()))
def test_a_short_record_in_a_symbol_names_the_symbol_file(tmp_path, record, warning):
    """The issue's five records before a pin: the file, its line and the pin
    it discarded. No deck names the file, as none names a primitive's."""
    symbol = _symbol(tmp_path, record)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    with pytest.raises(NetlistError) as excinfo:
        _symbol_gate(schematic, tmp_path, stderr=warning)

    error = excinfo.value
    assert error.code == "short_drawing_record"
    assert error.details["short_drawing_records"] == [
        {
            "symbol": symbol,
            "line": CHILD_HEADER.count("\n") + 1,
            "record": record,
            "discarded_line": CHILD_HEADER.count("\n") + 2,
            "discarded": PIN_Z,
        }
    ]
    assert error.details["short_drawing_record_count"] == 1
    assert error.details["xschem_warning_count"] == 1
    assert f"{symbol} line 10: {record!r} discarded line 11: {PIN_Z!r}" in str(error)


@pytest.mark.parametrize("record", ["L 4 0 0 10 10 {}", "L 4 0 0 10 {}", CONTROL])
def test_the_symbol_controls_pass_with_the_same_warning(tmp_path, record):
    """The issue's regression controls: the record stops on its own line, so
    both pins survive and the run passes although xschem warned."""
    _symbol(tmp_path, record)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)


def test_a_symbol_is_looked_up_on_the_search_path_in_order(tmp_path):
    """The first directory of the path holding the reference is the file
    xschem opened."""
    first, second = tmp_path / "first", tmp_path / "second"
    _symbol(tmp_path, CONTROL, place=second)
    _symbol(tmp_path, LINE, place=first)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    with pytest.raises(NetlistError) as excinfo:
        check_no_short_record(
            SYMBOL_LINE_WARNING,
            schematic,
            str(tmp_path),
            [],
            search_path=_search_path(first, second),
        )

    (found,) = excinfo.value.details["short_drawing_records"]
    assert found["symbol"] == str(first / "foo.sym")


@pytest.mark.parametrize("directories", [(), ("elsewhere",)])
def test_the_working_directory_is_searched_last(tmp_path, monkeypatch, directories):
    """xschem's own fallback after the search path."""
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    symbol = _symbol(tmp_path, LINE)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    with pytest.raises(NetlistError) as excinfo:
        check_no_short_record(
            SYMBOL_LINE_WARNING,
            schematic,
            str(tmp_path),
            [],
            search_path=_search_path(*(tmp_path / name for name in directories)),
        )

    (found,) = excinfo.value.details["short_drawing_records"]
    assert found["symbol"] == symbol


def test_without_the_search_path_no_symbol_is_read(tmp_path, monkeypatch):
    """klt could not read the path. A file of the name is not known to be
    the one xschem read, so none is opened."""
    _symbol(tmp_path, LINE)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")
    monkeypatch.setattr(
        schematic_records, "symbol_file", lambda *args: pytest.fail("looked up")
    )

    check_no_short_record(SYMBOL_LINE_WARNING, schematic, str(tmp_path), [])
    assert list(symbols([b"{foo.sym}"], None)) == []


def test_a_symbol_no_instance_names_is_not_read(tmp_path):
    """An unused malformed symbol beside the sheet was never loaded. The
    warning on stderr is another symbol's, whose record is complete."""
    _symbol(tmp_path, CONTROL)
    _symbol(tmp_path, LINE, name="unused.sym")
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)


@pytest.mark.parametrize("embed", [" embed=true", ""])
def test_a_symbol_a_sheet_embeds_is_not_read_from_disk(tmp_path, embed):
    """The embedded definition is the symbol, whatever the file says. With
    ``embed=true`` xschem never opens the file; without it, xschem warns
    about the file and then replaces it with the definition."""
    definition = "[\n" + CHILD_HEADER.partition("}\n")[2] + f"{PIN_Z}\n]\n"
    schematic = _schematic(
        tmp_path, HEADER + f"C {{foo.sym}} 0 0 0 0 {{name=x1{embed}}}\n{definition}"
    )
    _symbol(tmp_path, LINE)

    _symbol_gate(schematic, tmp_path)


def test_only_the_embedded_symbol_is_left_out(tmp_path):
    """An embedded definition of another symbol leaves this one's file read."""
    schematic = _schematic(
        tmp_path,
        HEADER
        + "C {bar.sym} 0 0 0 0 {name=R1 embed=true}\n[\nG {}\nK {type=resistor}\n]\n"
        f"{X1}\n",
    )
    symbol = _symbol(tmp_path, LINE)

    with pytest.raises(NetlistError) as excinfo:
        _symbol_gate(schematic, tmp_path)

    assert [
        found["symbol"] for found in excinfo.value.details["short_drawing_records"]
    ] == [symbol]


def test_a_generator_is_not_read_as_a_symbol(tmp_path):
    """The program's output is what xschem read, not its text."""
    (tmp_path / "foo.sym").write_text(
        f"#!/bin/sh\necho '{CHILD_HEADER}{LINE}\\n{PIN_Z}'\n", encoding="utf-8"
    )
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)


def test_a_sheet_and_a_symbol_are_both_reported_sheet_first(tmp_path):
    symbol = _symbol(tmp_path, "B 4 0 0 10")
    schematic = _schematic(tmp_path, HEADER + f"{LINE}\n{R1}\n{X1}\n")

    with pytest.raises(NetlistError) as excinfo:
        _symbol_gate(
            schematic, tmp_path, stderr=f"{LINE_WARNING}\n{SYMBOL_LINE_WARNING}\n"
        )

    error = excinfo.value
    assert error.details["short_drawing_record_count"] == 2
    assert [
        (
            found.get("schematic"),
            found.get("symbol"),
            found["record"],
            found["discarded"],
        )
        for found in error.details["short_drawing_records"]
    ] == [
        (schematic, None, LINE, R1),
        (None, symbol, "B 4 0 0 10", PIN_Z),
    ]


def test_a_symbol_record_is_attributed_to_the_symbol_reader_only(tmp_path):
    """A sheet's reader prints the warning without the prefix. A short record
    in a symbol file is named only when ``load_sym_def()`` reported it."""
    _symbol(tmp_path, LINE)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    check_no_short_record(
        LINE_WARNING, schematic, str(tmp_path), [], search_path=_search_path(tmp_path)
    )


def test_a_symbol_used_by_a_subcircuit_sheet_is_read(tmp_path):
    """The deck names the sub-sheet, whose instances name the symbol."""
    child = _schematic(tmp_path, HEADER + f"{X1}\n", "child.sch")
    top = _schematic(tmp_path, HEADER + "C {child.sym} 0 0 0 0 {name=c1}\n")
    symbol = _symbol(tmp_path, LINE)
    (tmp_path / "block.spice").write_text(f"** sch_path: {child}\n", encoding="utf-8")

    with pytest.raises(NetlistError) as excinfo:
        check_no_short_record(
            SYMBOL_LINE_WARNING,
            top,
            str(tmp_path),
            ["block.spice"],
            search_path=_search_path(tmp_path),
        )

    (found,) = excinfo.value.details["short_drawing_records"]
    assert found["symbol"] == symbol


def test_symbols_reads_each_file_once_and_skips_a_none_reference(tmp_path):
    """Two spellings of one file, and a sheet's ``[`` with no instance before
    it, which leaves no reference to look up."""
    symbol = _symbol(tmp_path, LINE)
    located = tmp_path / "located"
    located.mkdir()
    (located / "link.sym").symlink_to(symbol)

    assert [
        path
        for path, _ in symbols(
            [None, b"{foo.sym}", b"{link.sym}", b"{foo.sym}"],
            [str(tmp_path), str(located)],
        )
    ] == [symbol]


def test_a_symbol_that_cannot_be_read_is_skipped(tmp_path):
    """Located, but not readable here: nothing is guessed about it."""
    _symbol(tmp_path, LINE)

    with mock.patch("builtins.open", side_effect=PermissionError("symbol")):
        assert list(symbols([b"{foo.sym}"], [str(tmp_path)])) == []
