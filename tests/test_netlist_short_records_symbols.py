"""``klt netlist`` fails on a drawing or text record that is short of its
number fields in a symbol file, and so takes a pin with it (issue #10619).

These tests supply the warning and the loaded paths reported by xschem.
``test_netlist_short_records_symbols_real_xschem.py`` exercises source discovery.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError
from klayout_tools.netlist_short_records import check_no_short_record
from klayout_tools.netlist_sources import SYMBOL_SOURCES_REPORT, symbols
from klayout_tools.netlist_symbol_content import symbol_probe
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


def _symbol(tmp_path: Path, record: str, name: str = "foo.sym") -> str:
    """A symbol file with ``record`` on the line before pin ``Z``."""
    path = tmp_path / name
    path.write_text(CHILD_HEADER + f"{record}\n{PIN_Z}\n", encoding="utf-8")
    return str(path)


def _report(tmp_path: Path, *files: str) -> Path:
    report = tmp_path / SYMBOL_SOURCES_REPORT
    report.parent.mkdir(exist_ok=True)
    report.write_text(
        "".join(f"{file.encode().hex()}\n" for file in files), encoding="ascii"
    )
    return report


def _symbol_gate(schematic: str, tmp_path: Path, stderr: str = SYMBOL_LINE_WARNING):
    check_no_short_record(stderr, schematic, str(tmp_path), [])


@pytest.mark.parametrize(("record", "warning"), list(SYMBOL_RECORDS.items()))
def test_a_short_record_in_a_symbol_names_the_symbol_file(tmp_path, record, warning):
    """The issue's five records before a pin: the file, its line and the pin
    it discarded. No deck names the file, as none names a primitive's."""
    symbol = _symbol(tmp_path, record)
    _report(tmp_path, symbol)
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
    _report(tmp_path, _symbol(tmp_path, record))
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)


def test_without_the_probe_report_no_symbol_is_read(tmp_path):
    _symbol(tmp_path, LINE)
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)
    assert list(symbols(str(tmp_path))) == []


def test_a_symbol_absent_from_the_probe_is_not_read(tmp_path):
    """An unused malformed symbol beside the sheet was never loaded. The
    warning on stderr is another symbol's, whose record is complete."""
    _report(tmp_path, _symbol(tmp_path, CONTROL))
    _symbol(tmp_path, LINE, name="unused.sym")
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)


def test_a_generator_is_not_read_as_a_symbol(tmp_path):
    """The program's output is what xschem read, not its text."""
    (tmp_path / "foo.sym").write_text(
        f"#!/bin/sh\necho '{CHILD_HEADER}{LINE}\\n{PIN_Z}'\n", encoding="utf-8"
    )
    _report(tmp_path, str(tmp_path / "foo.sym"))
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path)


def test_a_sheet_and_a_symbol_are_both_reported_sheet_first(tmp_path):
    symbol = _symbol(tmp_path, "B 4 0 0 10")
    _report(tmp_path, symbol)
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
    _report(tmp_path, _symbol(tmp_path, LINE))
    schematic = _schematic(tmp_path, HEADER + f"{X1}\n")

    _symbol_gate(schematic, tmp_path, stderr=LINE_WARNING)


def test_symbols_deduplicates_and_preserves_reported_path_spelling(tmp_path):
    symbol = _symbol(tmp_path, LINE, name="café\nfoo.sym")
    alias = tmp_path / "alias.sym"
    alias.symlink_to(symbol)
    other = _symbol(tmp_path, CONTROL, name="another.sym")
    _report(tmp_path, symbol, str(alias), other, symbol)

    assert [path for path, _ in symbols(str(tmp_path))] == [other, symbol]


def test_symbols_skips_bad_entries_and_missing_files(tmp_path):
    symbol = _symbol(tmp_path, LINE)
    report = _report(
        tmp_path,
        "foo.sym",
        str(tmp_path / "missing.sym"),
        str(tmp_path / "bad\0name"),
        symbol,
    )
    report.write_bytes(b"not hex\nff\n" + report.read_bytes())
    assert [path for path, _ in symbols(str(tmp_path))] == [symbol]


def test_probe_reports_resolution_only_when_the_symbol_table_gains_that_name(tmp_path):
    tcl = shutil.which("tclsh")
    if tcl is None:
        pytest.skip("tclsh is unavailable")
    actual = _symbol(tmp_path, LINE, name="actual.sym")
    _symbol(tmp_path, LINE, name="lookup-only.sym")
    _symbol(tmp_path, LINE, name="embedded.sym")
    script = tmp_path / "probe.tcl"
    script.write_text(
        symbol_probe(str(tmp_path))
        + """
set lvs_netlist 0
set loaded {}
proc xschem {command key} {
    if {$command eq "get" && $key eq "symbols"} {return [llength $::loaded]}
    if {$command eq "symbols"} {return [list $key [lindex $::loaded $key]]}
    error "unsupported command: $command $key"
}
proc is_xschem_file {file} {return SCHEMATIC}
proc abs_sym_path {name ext} {return [file join [pwd] $name]}
set before_startup $lvs_netlist
is_xschem_file block.sch
abs_sym_path lookup-only.sym {}
abs_sym_path actual.sym {}
lappend loaded actual.sym embedded.sym
set before_export $lvs_netlist
""",
        encoding="utf-8",
    )
    subprocess.run([tcl, str(script)], cwd=tmp_path, check=True, timeout=5)

    assert [path for path, _ in symbols(str(tmp_path))] == [actual]
