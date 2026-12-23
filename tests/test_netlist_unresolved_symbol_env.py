"""What an `unresolved_symbol` error of `klt netlist` names about the setup.

The PDK-env note under `--symbol-path` (issue #5441) and the symbol search
path xschem used (issue #10845): an error that says only "fix the symbol
path" cannot distinguish a broken path from a version that composes it
differently, so the error lists `XSCHEM_LIBRARY_PATH` in search order and
labels what klt itself put there.

Split out of `test_netlist.py` to keep that module under its size ceiling. The
stub-`xschem` contract and helpers are shared with it; see its module
docstring.
"""

# ruff: noqa: F811  (the stock-library fixture is imported from a sibling module)

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_xschem import (
    FORCED_XSCHEM_TCL,
    LIBRARY_PATH_MARK,
    STOCK_LIBRARY_TCL,
)
from test_netlist import (
    _MISSING_BODY,
    _NETLIST_BODY,
    _STUB_NONZERO_EXIT,
    _STUB_PREAMBLE,
    _fake_pdk_root,
    _write_schematic,
    _write_stub,
    _written,
)
from test_netlist_stock_library import stock_library  # noqa: F401 (pytest fixture)

#: Prints what the forced ``--tcl`` makes xschem print -- the search path an
#: rc file leaves (``KLT_PATH_BEFORE``), then the path with klt's additions
#: (``KLT_PATH_AFTER``) -- plus whatever ``STUB_STDOUT`` / ``STUB_STDERR``
#: hold, then netlists ``NETLIST_BODY`` like the normal stub.
_STUB_REPORTS_PATH = (
    _STUB_PREAMBLE
    + "printf '%s\\n' \"$KLT_PATH_MARK$KLT_PATH_BEFORE\" "
    + '"$KLT_PATH_MARK$KLT_PATH_AFTER"\n'
    + '[ -n "${STUB_STDOUT-}" ] && echo "$STUB_STDOUT"\n'
    + '[ -n "${STUB_STDERR-}" ] && echo "$STUB_STDERR" >&2\n'
    + 'printf \'%s\\n\' "$NETLIST_BODY" > "$out_dir/$stem.spice"\n'
    + "exit 1\n"
)

_STOCK = "/opt/xschem/share/xschem/xschem_library"
_PDK_DIR = "/pdks/sky130A/libs.tech/xschem"
_LOOKUP_FAILURE = "l_s_d(): Symbol not found: no_such_lib/nfet_03v3.sym"
_HEAD = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"


@pytest.fixture
def argv_log(tmp_path, monkeypatch) -> Path:
    """Same contract as test_netlist.py's fixture: stubs log their argv here."""
    log = tmp_path / "argv.log"
    monkeypatch.setenv("ARGV_LOG", str(log))
    monkeypatch.setenv("NETLIST_BODY", _NETLIST_BODY)
    monkeypatch.setenv("KLT_PATH_MARK", LIBRARY_PATH_MARK)
    return log


def _symbol_path_error(tmp_path, monkeypatch, **kwargs) -> NetlistError:
    """Netlist a schematic whose symbol does not resolve, with `--symbol-path`.

    Returns the raised `NetlistError` so each test can assert on its message.
    `kwargs` are passed through to `run_netlist` (e.g. `pdk`/`pdk_root`).
    """
    monkeypatch.setenv("NETLIST_BODY", _MISSING_BODY)
    syms = tmp_path / "syms"
    syms.mkdir()
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(
            _write_schematic(tmp_path),
            str(tmp_path / "b.spice"),
            xschem_binary=binary,
            symbol_path=[str(syms)],
            **kwargs,
        )
    return excinfo.value


def test_unresolved_symbol_message_with_symbol_path_and_no_pdk(
    tmp_path, argv_log, monkeypatch
):
    """--symbol-path alone must not turn the error into a KeyError (#5441)."""
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.delenv("PDK_ROOT", raising=False)
    error = _symbol_path_error(tmp_path, monkeypatch)
    assert error.code == "unresolved_symbol"
    message = str(error)
    assert "--rcfile none" in message
    assert "PDK_ROOT=not set PDK=not set (inherited, not set by klt)" in message


def test_unresolved_symbol_message_labels_inherited_pdk_with_symbol_path(
    tmp_path, argv_log, monkeypatch
):
    """Inherited PDK vars are not "exported by klt" just because klt built an
    env for --symbol-path (#5441)."""
    monkeypatch.setenv("PDK_ROOT", "/inherited")
    monkeypatch.setenv("PDK", "sky130A")
    message = str(_symbol_path_error(tmp_path, monkeypatch))
    assert "PDK_ROOT=/inherited PDK=sky130A (inherited, not set by klt)" in message
    assert "(exported by klt)" not in message


@pytest.mark.parametrize("present", ["PDK_ROOT", "PDK"])
def test_unresolved_symbol_message_with_half_inherited_env(
    tmp_path, argv_log, monkeypatch, present
):
    """Only one of PDK_ROOT/PDK inherited must still not raise KeyError (#5441)."""
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.setenv(present, "/half" if present == "PDK_ROOT" else "sky130A")
    error = _symbol_path_error(tmp_path, monkeypatch)
    assert error.code == "unresolved_symbol"
    assert "(inherited, not set by klt)" in str(error)


def test_unresolved_symbol_message_with_symbol_path_and_resolved_pdk(
    tmp_path, argv_log, monkeypatch
):
    """A resolved PDK is still reported as exported by klt (#5441)."""
    root = _fake_pdk_root(tmp_path)
    message = str(
        _symbol_path_error(tmp_path, monkeypatch, pdk="sky130A", pdk_root=str(root))
    )
    assert f"PDK_ROOT={root} PDK=sky130A (exported by klt)" in message


def _run_with_report(
    tmp_path, monkeypatch, before: str = "", after: str = "", **kwargs
):
    """Run the stub that reports ``before`` and ``after``; the run's payload.

    ``stub_stdout`` / ``stub_stderr`` are what the stub itself prints, as
    xschem's own output would be.
    """
    monkeypatch.setenv("KLT_PATH_BEFORE", before)
    monkeypatch.setenv("KLT_PATH_AFTER", after)
    stub_stdout = kwargs.pop("stub_stdout", "")
    stub_stderr = kwargs.pop("stub_stderr", "")
    monkeypatch.setenv("STUB_STDOUT", stub_stdout)
    monkeypatch.setenv("STUB_STDERR", stub_stderr)
    return run_netlist(
        _write_schematic(tmp_path),
        str(tmp_path / "b.spice"),
        xschem_binary=_write_stub(tmp_path, _STUB_REPORTS_PATH),
        **kwargs,
    )


def _reported_error(tmp_path, monkeypatch, before: str, after: str, **kwargs):
    monkeypatch.setenv("NETLIST_BODY", _MISSING_BODY)
    with pytest.raises(NetlistError) as excinfo:
        _run_with_report(tmp_path, monkeypatch, before, after, **kwargs)
    return excinfo.value


#: What klt's forced ``--tcl`` appends once the stock library is installed,
#: after the separator that joins it to what the rc files left.
_KLT_ADDED = os.pathsep.join(["", ".", _STOCK])


def test_unresolved_symbol_lists_the_search_path_in_order_with_its_sources(
    tmp_path, argv_log, monkeypatch
):
    """The rc file's entries, then what klt added: a ``--symbol-path``
    directory, the working directory and the stock library (#10845)."""
    syms = os.path.realpath(tmp_path / "syms")
    Path(syms).mkdir()
    before = os.pathsep.join([_PDK_DIR, syms])

    error = _reported_error(
        tmp_path, monkeypatch, before, before + _KLT_ADDED, symbol_path=[syms]
    )

    assert (
        "Symbol search path (xschem's XSCHEM_LIBRARY_PATH, in search order): "
        f"1. {_PDK_DIR} (xschem default or rc file); "
        f"2. {syms} (klt: --symbol-path); "
        "3. . (klt: working directory); "
        f"4. {_STOCK} (klt: stock devices library). "
        "Fix the symbol path or library."
    ) in str(error)
    assert error.details == {
        "symbol_search_path": [
            {"path": _PDK_DIR, "source": "xschem_default_or_rc_file"},
            {"path": syms, "source": "klt_symbol_path"},
            {"path": ".", "source": "klt_working_directory"},
            {"path": _STOCK, "source": "klt_stock_library"},
        ]
    }


def test_search_path_lists_a_symbol_path_dir_only_when_an_rc_added_it(
    tmp_path, argv_log, monkeypatch
):
    """klt exports ``--symbol-path``; it never adds it to xschem's path. So a
    directory the rc file left out is left out of the list too."""
    syms = os.path.realpath(tmp_path / "syms")
    Path(syms).mkdir()

    error = _reported_error(
        tmp_path, monkeypatch, _PDK_DIR, _PDK_DIR + _KLT_ADDED, symbol_path=[syms]
    )

    assert (
        f"1. {_PDK_DIR} (xschem default or rc file); "
        "2. . (klt: working directory); "
        f"3. {_STOCK} (klt: stock devices library). "
    ) in str(error)
    assert syms not in str(error)


def test_search_path_does_not_call_the_rc_files_own_stock_dir_klt_addition(
    tmp_path, argv_log, monkeypatch
):
    """Only the tail klt's command appended is klt's: a stock directory an rc
    file put on the path itself is the rc file's entry."""
    before = os.pathsep.join([_PDK_DIR, _STOCK])

    error = _reported_error(tmp_path, monkeypatch, before, before)

    assert (
        f"1. {_PDK_DIR} (xschem default or rc file); "
        f"2. {_STOCK} (xschem default or rc file). "
    ) in str(error)
    assert "klt" not in str(error).split("Symbol search path")[1]


def test_stderr_lookup_failure_lists_the_search_path_too(
    tmp_path, argv_log, monkeypatch
):
    """Both error forms carry the path: a deck without the marker fails on
    xschem's stderr report instead."""
    monkeypatch.setenv("NETLIST_BODY", "M1 nfet_03v3 L=0.5u W=2u m=3\n.end")
    before = os.pathsep.join([_PDK_DIR, ".", _STOCK])

    with pytest.raises(NetlistError) as excinfo:
        _run_with_report(
            tmp_path,
            monkeypatch,
            before,
            before + _KLT_ADDED,
            stub_stderr=_LOOKUP_FAILURE,
        )
    error = excinfo.value

    assert "could not load 'no_such_lib/nfet_03v3.sym'" in str(error)
    assert (
        f"1. {_PDK_DIR} (xschem default or rc file); "
        "2. . (xschem default or rc file); "
        f"3. {_STOCK} (xschem default or rc file); "
        "4. . (klt: working directory); "
        f"5. {_STOCK} (klt: stock devices library). "
    ) in str(error)
    assert [entry["source"] for entry in error.details["symbol_search_path"]] == [
        "xschem_default_or_rc_file",
        "xschem_default_or_rc_file",
        "xschem_default_or_rc_file",
        "klt_working_directory",
        "klt_stock_library",
    ]


def test_search_path_of_only_klt_entries_lists_them_alone(
    tmp_path, argv_log, monkeypatch
):
    """An rc file that empties the path leaves klt's additions as the path."""
    error = _reported_error(tmp_path, monkeypatch, "", _KLT_ADDED)

    assert (
        f"1. . (klt: working directory); 2. {_STOCK} (klt: stock devices library). "
    ) in str(error)


def test_search_path_report_is_empty_when_nothing_is_on_the_path(
    tmp_path, argv_log, monkeypatch
):
    error = _reported_error(tmp_path, monkeypatch, "", "")

    assert (
        "Symbol search path (xschem's XSCHEM_LIBRARY_PATH, in search order): "
        "empty, so xschem searched only its working directory. "
        "Fix the symbol path or library."
    ) in str(error)
    assert error.details == {"symbol_search_path": []}


@pytest.mark.parametrize(
    "lines",
    [
        pytest.param([], id="no-report"),
        pytest.param([LIBRARY_PATH_MARK + _PDK_DIR], id="one-line"),
        pytest.param(["xschem says " + LIBRARY_PATH_MARK + _PDK_DIR], id="prefix"),
        pytest.param(["", " " + LIBRARY_PATH_MARK + _PDK_DIR], id="indented"),
    ],
)
def test_unresolved_symbol_says_when_the_search_path_is_unavailable(
    tmp_path, argv_log, monkeypatch, lines
):
    """No complete report, no list: the run still fails and says so (#10845)."""
    monkeypatch.setenv("NETLIST_BODY", _MISSING_BODY)
    printed = "".join(f"echo {shlex.quote(line)}\n" for line in lines)
    body = _STUB_PREAMBLE + printed + _STUB_NONZERO_EXIT.removeprefix(_STUB_PREAMBLE)
    output = tmp_path / "b.spice"

    with pytest.raises(NetlistError) as excinfo:
        run_netlist(
            _write_schematic(tmp_path),
            str(output),
            xschem_binary=_write_stub(tmp_path, body),
        )

    message = str(excinfo.value)
    assert excinfo.value.code == "unresolved_symbol"
    assert "The symbol search path is unavailable" in message
    assert "Symbol search path (" not in message
    assert excinfo.value.details is None
    assert not output.exists()


def test_search_path_report_stays_out_of_diagnostics_and_the_netlist(
    tmp_path, argv_log, monkeypatch
):
    """A clean run writes the netlist it wrote before: the report lines are
    klt's own transport, not xschem's output, so diagnostics does not carry
    them and nothing else changes."""
    report = _run_with_report(
        tmp_path,
        monkeypatch,
        _PDK_DIR,
        _PDK_DIR + _KLT_ADDED,
        stub_stdout="xschem's own line",
    )

    assert report["diagnostics"]["stdout"] == "xschem's own line\n"
    assert report["status"] == "generated"
    assert Path(report["output"]).read_text(encoding="utf-8") == _written(
        _NETLIST_BODY + "\n"
    )


def test_forced_tcl_reports_the_path_around_the_stock_library():
    """One ``--tcl`` value, as xschem keeps only the last: the report both
    precedes and follows the command it measures."""
    before, after = FORCED_XSCHEM_TCL.split(STOCK_LIBRARY_TCL)
    assert LIBRARY_PATH_MARK in before and LIBRARY_PATH_MARK in after


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
@pytest.mark.parametrize("stock_installed", [True, False], ids=["stock", "no-stock"])
@pytest.mark.parametrize("configured", ["/pdk", None], ids=["set", "unset"])
def test_forced_tcl_reports_the_path_before_and_after_klt_adds_to_it(
    tmp_path, stock_installed, configured
):
    """Under a real Tcl interpreter with xschem's variables as xschem sets
    them: the first line is the path as the rc files left it, the second the
    path klt's command leaves, and an unset path is reported as empty rather
    than failing the command."""
    share = tmp_path / "share dir" / "xschem"
    (share / "xschem_library").mkdir(parents=True)
    if stock_installed:
        (share / "xschem_library" / "devices").mkdir()
    stock = f"{share.as_posix()}/xschem_library"
    script = tmp_path / "probe.tcl"
    script.write_text(
        f"set tcl_platform(pathSeparator) {{{os.pathsep}}}\n"
        f"set XSCHEM_SHAREDIR {{{share.as_posix()}}}\n"
        + (f"set XSCHEM_LIBRARY_PATH {{{configured}}}\n" if configured else "")
        + FORCED_XSCHEM_TCL,
        encoding="utf-8",
    )

    proc = subprocess.run(
        [shutil.which("tclsh"), str(script)],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )

    before = configured or ""
    after = before + (os.pathsep.join(["", ".", stock]) if stock_installed else "")
    assert proc.stdout.splitlines() == [
        LIBRARY_PATH_MARK + before,
        LIBRARY_PATH_MARK + after,
    ]


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.usefixtures("stock_library")
@pytest.mark.parametrize("formatted", [False, True], ids=["marker", "stderr-report"])
def test_real_xschem_missing_symbol_lists_the_search_path(
    tmp_path, stock_library, formatted
):
    """The path a real xschem reports is the path it searched: a symbol that
    is in none of the directories an rc file and ``--symbol-path`` name fails
    with both listed, in order, then what klt appended. With its own
    ``format`` the instance writes no marker and the stderr report fails the
    run instead; the path is on that message too."""
    searched = tmp_path / "searched"
    searched.mkdir()
    via_flag = tmp_path / "via-flag"
    via_flag.mkdir()
    rc = tmp_path / "xschemrc"
    rc.write_text(
        f"set XSCHEM_LIBRARY_PATH {{{searched}}}\n"
        "if {[info exists env(XSCHEM_USER_LIBRARY_PATH)]} {\n"
        "  append XSCHEM_LIBRARY_PATH $tcl_platform(pathSeparator) "
        "$env(XSCHEM_USER_LIBRARY_PATH)\n"
        "}\n",
        encoding="utf-8",
    )
    fmt = ' format="@name @pinlist @model"' if formatted else ""
    schematic = tmp_path / "block.sch"
    schematic.write_text(
        _HEAD + f"C {{nothere.sym}} 0 0 0 0 {{name=R2 value=2k{fmt}}}\n",
        encoding="utf-8",
    )
    output = tmp_path / "block.spice"

    with pytest.raises(NetlistError) as exc:
        run_netlist(
            str(schematic), str(output), rcfile=str(rc), symbol_path=[str(via_flag)]
        )

    message = str(exc.value)
    assert exc.value.code == "unresolved_symbol"
    assert ("could not load 'nothere.sym'" if formatted else "IS MISSING") in message
    assert (
        f"1. {searched} (xschem default or rc file); "
        f"2. {os.path.realpath(via_flag)} (klt: --symbol-path); "
        "3. . (klt: working directory); "
        f"4. {stock_library} (klt: stock devices library). "
    ) in message
    assert [entry["source"] for entry in exc.value.details["symbol_search_path"]] == [
        "xschem_default_or_rc_file",
        "klt_symbol_path",
        "klt_working_directory",
        "klt_stock_library",
    ]
    assert not output.exists()
