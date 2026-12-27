"""Exercise the library-path report alongside a real rc file and real output."""

from __future__ import annotations

import json
import os
import shutil

import pytest

from klayout_tools import netlist_xschem
from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_search_path import (
    REPORT_ENV,
    symbol_file,
    symbol_search_path,
)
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


@pytest.mark.parametrize("spelled", ["{flag}", "{flag}/", "~/placed"])
def test_each_symbol_path_directory_is_labelled_however_it_got_there(
    tmp_path, monkeypatch, spelled
):
    """Placed by an rc file under its own spelling, or appended by klt."""
    monkeypatch.setenv("HOME", str(tmp_path))
    placed, appended = tmp_path / "placed", tmp_path / "appended"
    placed.mkdir()
    appended.mkdir()
    rc_entry = spelled.format(flag=placed)
    before = os.pathsep.join(["/pdk", rc_entry])
    after = os.pathsep.join([before, str(appended), ".", "/share/xschem_library"])
    report = tmp_path / "report"
    report.write_bytes(f"{before.encode().hex()}\n{after.encode().hex()}\n".encode())

    entries = symbol_search_path(
        report, [os.path.realpath(placed), os.path.realpath(appended)]
    )

    assert [(entry["path"], entry["source"]) for entry in entries] == [
        ("/pdk", "xschem_default_or_rc_file"),
        (rc_entry, "klt_symbol_path"),
        (str(appended), "klt_symbol_path"),
        (".", "klt_working_directory"),
        ("/share/xschem_library", "klt_stock_library"),
    ]


@pytest.mark.usefixtures("stock_library")
@pytest.mark.parametrize("given", [False, True], ids=["unused", "given"])
def test_real_xschem_lists_the_symbol_path_an_rc_file_left_out(
    tmp_path, monkeypatch, given
):
    """An rc file that sets one directory and ignores
    ``XSCHEM_USER_LIBRARY_PATH``: every ``--symbol-path`` directory it did not
    place is listed after it, one it did place is listed once in its position,
    and without the flag the path holds nothing new."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XSCHEM_USER_LIBRARY_PATH", raising=False)
    searched, left_out = tmp_path / "searched", tmp_path / "left out"
    searched.mkdir()
    left_out.mkdir()
    rc = tmp_path / "xschemrc"
    rc.write_text(f"set XSCHEM_LIBRARY_PATH {{{searched}/}}\n", encoding="utf-8")
    schematic = tmp_path / "block.sch"
    schematic.write_text(_PINS_ONLY + "C {absent.sym} 0 0 0 0 {name=R1}\n")

    with pytest.raises(NetlistError) as exc:
        run_netlist(
            str(schematic),
            str(tmp_path / "block.spice"),
            rcfile=str(rc),
            symbol_path=[str(left_out), str(searched)] if given else [],
        )

    entries = exc.value.details["symbol_search_path"]
    assert exc.value.code == "unresolved_symbol"
    expected = [
        (
            f"{searched}/",
            "klt_symbol_path" if given else "xschem_default_or_rc_file",
        )
    ]
    if given:
        expected.append((os.path.realpath(left_out), "klt_symbol_path"))
    assert [(entry["path"], entry["source"]) for entry in entries[:-2]] == expected
    assert [entry["source"] for entry in entries[-2:]] == [
        "klt_working_directory",
        "klt_stock_library",
    ]


# --------------------------------------------------------------------------- #
# Where xschem opens a symbol reference (issue #10619)
# --------------------------------------------------------------------------- #


def test_symbol_file_takes_the_first_directory_holding_the_reference(tmp_path):
    """xschem's search path is searched in order; a directory without the
    file is passed over."""
    first, second = tmp_path / "first", tmp_path / "second"
    for directory in (first, second):
        (directory / "devices").mkdir(parents=True)
        (directory / "devices" / "res.sym").write_text("v {}\n", encoding="utf-8")
    reference = "devices/res.sym"

    assert symbol_file(reference, [str(first), str(second)]) == str(
        first / "devices" / "res.sym"
    )
    assert symbol_file(reference, [str(second), str(first)]) == str(
        second / "devices" / "res.sym"
    )
    assert symbol_file(reference, [str(tmp_path / "nowhere"), str(second)]) == str(
        second / "devices" / "res.sym"
    )


def test_symbol_file_falls_back_to_the_working_directory(tmp_path, monkeypatch):
    """The working directory is xschem's last resort, and a ``.`` entry is
    the same directory. Either way the path reported is absolute."""
    (tmp_path / "foo.sym").write_text("v {}\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    assert symbol_file("foo.sym", []) == str(tmp_path / "foo.sym")
    assert symbol_file("foo.sym", ["."]) == str(tmp_path / "foo.sym")


def test_symbol_file_of_an_absolute_reference(tmp_path):
    (tmp_path / "abs.sym").write_text("v {}\n", encoding="utf-8")

    assert symbol_file(str(tmp_path / "abs.sym"), []) == str(tmp_path / "abs.sym")
    assert symbol_file(str(tmp_path / "missing.sym"), []) is None


@pytest.mark.parametrize("reference", ["tcleval(foo.sym)", "foo", "dir.sym"])
def test_symbol_file_of_a_reference_no_file_answers(tmp_path, reference):
    """A ``tcleval`` reference, a name without ``.sym`` (xschem adds nothing),
    and a directory are not files xschem read."""
    (tmp_path / "dir.sym").mkdir()

    assert symbol_file(reference, [str(tmp_path)]) is None
