"""Exercise the library-path report alongside a real rc file and real output."""

from __future__ import annotations

import json
import os
import shutil

import pytest

from klayout_tools import netlist_xschem
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_search_path import REPORT_ENV
from klayout_tools.netlist_xschem import (
    FORCED_XSCHEM_TCL,
    STOCK_LIBRARY_TCL,
    _launch_xschem,
)
from test_netlist_stock_library import _PINS_ONLY, stock_library  # noqa: F401 (fixture)


@pytest.mark.usefixtures("stock_library")
@pytest.mark.parametrize(
    "setup",
    [
        "close stdout",
        "rename puts {}",
        'rename puts original_puts; proc puts {args} {error "output disabled"}',
        r"set XSCHEM_LIBRARY_PATH /caf\u00e9; fconfigure stdout -encoding iso8859-1",
        "puts -nonewline hello",
        f"unset -nocomplain env({REPORT_ENV})",
    ],
)
def test_report_preserves_stock_netlist_and_diagnostics(tmp_path, monkeypatch, setup):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".xschem").mkdir()
    schematic = tmp_path / "block.sch"
    schematic.write_text(_PINS_ONLY)
    output = tmp_path / "block.spice"
    rc = tmp_path / "xschemrc"
    rc.write_text("set XSCHEM_LIBRARY_PATH {}\n" + setup + "\n")

    def export():
        return run_netlist(
            str(schematic), str(output), rcfile=str(rc), provenance_header=False
        )

    with monkeypatch.context() as original:
        original.setattr(netlist_xschem, "FORCED_XSCHEM_TCL", STOCK_LIBRARY_TCL)
        baseline = export()
    expected = output.read_bytes()
    assert b"*.ipin A" in expected
    assert export()["diagnostics"] == baseline["diagnostics"]
    assert output.read_bytes() == expected


@pytest.mark.usefixtures("stock_library")
def test_path_values_round_trip_independently_of_rc_stdout(
    tmp_path, monkeypatch, capsys
):
    # Tcl takes the value from the environment so CR and LF reach it intact.
    entry = "/café\nrc path\rwith\x0bcontrols\x1b and 'quotes'"
    monkeypatch.setenv("KLT_TEST_SEARCH_ENTRY", entry)
    rc = tmp_path / "xschemrc"
    rc.write_text(
        "set XSCHEM_LIBRARY_PATH $env(KLT_TEST_SEARCH_ENTRY)\n"
        "fconfigure stdout -encoding iso8859-1\n"
        "puts {klt-xschem-library-path:/old}\n"
        "puts {klt-xschem-library-path:/old:/stock}\n"
        "puts -nonewline hello\n"
    )
    schematic = tmp_path / "block.sch"
    schematic.write_text(_PINS_ONLY)
    argv = [
        "netlist",
        str(schematic),
        "-o",
        str(tmp_path / "block.spice"),
        "--rcfile",
        str(rc),
    ]
    assert main([*argv, "--format", "json"]) == 0
    stdout = json.loads(capsys.readouterr().out)["diagnostics"]["stdout"]
    assert (
        "klt-xschem-library-path:/old\nklt-xschem-library-path:/old:/stock\n" in stdout
    )
    assert "hello" in stdout
    assert entry not in stdout

    schematic.write_text(_PINS_ONLY + "C {absent.sym} 0 0 0 0 {name=R1}\n")
    assert main([*argv, "--format", "json"]) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "unresolved_symbol"
    assert error["symbol_search_path"][0] == {
        "path": entry,
        "source": "xschem_default_or_rc_file",
    }
    assert [item["source"] for item in error["symbol_search_path"][1:]] == [
        "klt_working_directory",
        "klt_stock_library",
    ]
    assert main(argv) == 1
    message = capsys.readouterr().err
    assert repr(entry) in message
    assert entry not in message


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
def test_timeout_quotes_only_the_child_output(tmp_path):
    script = tmp_path / "hang.tcl"
    script.write_text(
        'set XSCHEM_LIBRARY_PATH "/path-before-timeout"\n'
        f"set XSCHEM_SHAREDIR {{{tmp_path}}}\n"
        "puts -nonewline {export started}; flush stdout\n"
        + FORCED_XSCHEM_TCL
        + "\nvwait forever\n"
    )
    report = tmp_path / ".klt" / "report"
    with pytest.raises(NetlistError, match="did not complete") as exc:
        _launch_xschem(
            ["tclsh", str(script)], 1, {**os.environ, REPORT_ENV: str(report)}
        )
    assert report.read_text().splitlines() == [b"/path-before-timeout".hex()] * 2
    assert (
        str(exc.value).split("xschem's own output before the hang:\n")[1]
        == "export started"
    )
