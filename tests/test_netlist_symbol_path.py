"""``klt netlist --symbol-path`` (issues #4952, #11138): local xschem export.

The stub cases check what klt hands the child, the ``tclsh`` cases what the
forced Tcl does with it, and the live cases that real xschem resolves a symbol
which only a ``--symbol-path`` directory holds, with no rc file's help.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_xschem import SYMBOL_PATH_ENV, SYMBOL_PATH_TCL
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_NONZERO_EXIT,
    _STUB_PREAMBLE,
    _write_schematic,
    _write_stub,
    argv_log,
)

# --------------------------------------------------------------------------- #
# --symbol-path (issue #4952)
# --------------------------------------------------------------------------- #

_STUB_RECORD_LIBPATH = (
    _STUB_PREAMBLE
    + """
printf '%s' "$XSCHEM_USER_LIBRARY_PATH" > "$LIBPATH_LOG"
printf '%s\\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)


def test_symbol_path_is_exported_ahead_of_existing_value(
    tmp_path, argv_log, monkeypatch
):
    sym_a = tmp_path / "syms a"
    sym_b = tmp_path / "syms_b"
    sym_a.mkdir()
    sym_b.mkdir()
    log = tmp_path / "libpath.log"
    monkeypatch.setenv("LIBPATH_LOG", str(log))
    monkeypatch.setenv("XSCHEM_USER_LIBRARY_PATH", "/pre/existing")
    binary = _write_stub(tmp_path, _STUB_RECORD_LIBPATH)
    report = run_netlist(
        _write_schematic(tmp_path),
        str(tmp_path / "b.spice"),
        xschem_binary=binary,
        symbol_path=[str(sym_a), str(sym_b)],
    )
    expected = [os.path.realpath(sym_a), os.path.realpath(sym_b)]
    assert log.read_text(encoding="utf-8") == os.pathsep.join(
        [*expected, "/pre/existing"]
    )
    assert report["xschem"]["symbol_path"] == expected


def test_symbol_path_defaults_to_empty_and_leaves_env_alone(
    tmp_path, argv_log, monkeypatch
):
    monkeypatch.delenv("XSCHEM_USER_LIBRARY_PATH", raising=False)
    log = tmp_path / "libpath.log"
    monkeypatch.setenv("LIBPATH_LOG", str(log))
    binary = _write_stub(tmp_path, _STUB_RECORD_LIBPATH)
    report = run_netlist(
        _write_schematic(tmp_path), str(tmp_path / "b.spice"), xschem_binary=binary
    )
    assert log.read_text(encoding="utf-8") == ""
    assert report["xschem"]["symbol_path"] == []


def test_symbol_path_must_be_a_directory(tmp_path, argv_log):
    binary = _write_stub(tmp_path, _STUB_NONZERO_EXIT)
    missing = tmp_path / "nope"
    with pytest.raises(NetlistError, match="--symbol-path is not a directory"):
        run_netlist(
            _write_schematic(tmp_path),
            str(tmp_path / "b.spice"),
            xschem_binary=binary,
            symbol_path=[str(missing)],
        )


_STUB_RECORD_TCL_ENV = (
    _STUB_PREAMBLE
    + """
printf '%s' "${KLT_XSCHEM_SYMBOL_PATH-<unset>}" > "$LIBPATH_LOG"
printf '%s\\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)


@pytest.mark.parametrize("given", [False, True], ids=["unused", "given"])
def test_only_the_flags_directories_are_handed_to_the_forced_tcl(
    tmp_path, argv_log, monkeypatch, given
):
    """Neither an inherited ``XSCHEM_USER_LIBRARY_PATH`` entry nor an inherited
    value of klt's own variable is ever appended to the search path."""
    syms = tmp_path / "syms"
    syms.mkdir()
    log = tmp_path / "libpath.log"
    monkeypatch.setenv("LIBPATH_LOG", str(log))
    monkeypatch.setenv("XSCHEM_USER_LIBRARY_PATH", "/pre/existing")
    monkeypatch.setenv(SYMBOL_PATH_ENV, "/inherited")

    run_netlist(
        _write_schematic(tmp_path),
        str(tmp_path / "b.spice"),
        xschem_binary=_write_stub(tmp_path, _STUB_RECORD_TCL_ENV),
        symbol_path=[str(syms)] if given else [],
    )

    expected = os.path.realpath(syms) if given else ""
    assert log.read_text(encoding="utf-8") == expected


def test_symbol_path_holding_the_path_separator_is_refused(tmp_path, argv_log):
    """xschem would split it, and search two directories nobody named."""
    syms = tmp_path / f"run{os.pathsep}1"
    syms.mkdir()
    with pytest.raises(NetlistError, match="--symbol-path cannot contain"):
        run_netlist(
            _write_schematic(tmp_path),
            str(tmp_path / "b.spice"),
            xschem_binary=_write_stub(tmp_path, _STUB_NONZERO_EXIT),
            symbol_path=[str(syms)],
        )


# --------------------------------------------------------------------------- #
# What the forced Tcl appends, under a real Tcl interpreter (issue #11138)
# --------------------------------------------------------------------------- #


def _appended(tmp_path: Path, before: str | None, dirs: list[str]) -> list[str]:
    """Run ``SYMBOL_PATH_TCL`` over ``XSCHEM_LIBRARY_PATH`` = ``before``.

    Returns the lines printed: the name each write reached a trace under, then
    the path, or ``<unset>``.
    """
    script = tmp_path / "probe.tcl"
    script.write_text(
        f"set tcl_platform(pathSeparator) {{{os.pathsep}}}\n"
        + (f"set XSCHEM_LIBRARY_PATH {{{before}}}\n" if before is not None else "")
        + "trace add variable XSCHEM_LIBRARY_PATH write "
        "{apply {{name args} {puts trace:$name}}}\n"
        f"{SYMBOL_PATH_TCL}\n"
        "puts [expr {[info exists XSCHEM_LIBRARY_PATH] "
        "? $XSCHEM_LIBRARY_PATH : {<unset>}}]\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [shutil.which("tclsh"), str(script)],
        cwd=tmp_path,
        env={**os.environ, SYMBOL_PATH_ENV: os.pathsep.join(dirs)},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return proc.stdout.splitlines()


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
class TestSymbolPathTcl:
    def test_appends_in_flag_order_after_the_rc_entries(self, tmp_path):
        first, second = tmp_path / "with space", tmp_path / "second"
        first.mkdir()
        second.mkdir()

        *traces, path = _appended(tmp_path, "/pdk", [str(first), str(second)])

        assert path.split(os.pathsep) == ["/pdk", str(first), str(second)]
        # xschem rebuilds the list it searches from a write trace that matches
        # the unqualified name only.
        assert set(traces) == {"trace:XSCHEM_LIBRARY_PATH"}

    @pytest.mark.parametrize(
        "spelling",
        ["{dir}", "{dir}/", "{root}/other/../syms", "syms", "{root}/link"],
        ids=["exact", "trailing-slash", "dot-dot", "relative", "symlink"],
    )
    def test_leaves_a_directory_already_on_the_path_where_it_is(
        self, tmp_path, spelling
    ):
        syms = tmp_path / "syms"
        syms.mkdir()
        (tmp_path / "other").mkdir()
        (tmp_path / "link").symlink_to(syms)
        placed = spelling.format(dir=syms, root=tmp_path)
        before = os.pathsep.join([placed, "/pdk"])

        assert _appended(tmp_path, before, [os.path.realpath(syms)]) == [before]

    def test_appends_a_repeated_flag_directory_once(self, tmp_path):
        *_, path = _appended(tmp_path, "/pdk", [str(tmp_path)] * 2)

        assert path.split(os.pathsep) == ["/pdk", str(tmp_path)]

    def test_appends_when_no_rc_file_set_a_path(self, tmp_path):
        *_, path = _appended(tmp_path, None, [str(tmp_path)])

        assert path.split(os.pathsep) == ["", str(tmp_path)]

    @pytest.mark.parametrize("before", [None, "/pdk"], ids=["unset", "set"])
    def test_does_nothing_without_the_flag(self, tmp_path, before):
        assert _appended(tmp_path, before, []) == [before or "<unset>"]


# --------------------------------------------------------------------------- #
# real xschem (issue #11138)
# --------------------------------------------------------------------------- #


def _resistor_symbol(library: Path, tag: str) -> None:
    """``<library>/mylib/cell.sym``, whose card ends in ``tag``."""
    (library / "mylib").mkdir(parents=True)
    (library / "mylib" / "cell.sym").write_text(
        "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"
        f'K {{type=resistor\nformat="@name @pinlist {tag}"\n'
        'template="name=r1"}\n'
        "V {}\nS {}\nE {}\n"
        "B 5 -1.25 -1.25 1.25 1.25 {name=p dir=inout}\n"
        "B 5 -1.25 58.75 1.25 61.25 {name=m dir=inout}\n",
        encoding="utf-8",
    )


@pytest.fixture
def isolated_project(tmp_path, monkeypatch) -> Path:
    """A working directory with no ``xschemrc``, an empty ``HOME`` and no
    inherited PDK or library variables, holding a one-instance sheet."""
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(project)
    for name in ("PDK", "PDK_ROOT", "XSCHEM_USER_LIBRARY_PATH"):
        monkeypatch.delenv(name, raising=False)
    (project / "block.sch").write_text(
        "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
        "C {mylib/cell.sym} 0 0 0 0 {name=R1}\n",
        encoding="utf-8",
    )
    return project


def _resistor_card(project: Path, **kwargs) -> str:
    run_netlist("block.sch", "block.spice", **kwargs)
    cards = (project / "block.spice").read_text(encoding="utf-8").splitlines()
    return next(card for card in cards if card.startswith("R1 "))


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.parametrize(
    "rc_body",
    [None, "set XSCHEM_LIBRARY_PATH {}\n"],
    ids=["no-rcfile", "rcfile-resets-and-ignores"],
)
def test_real_xschem_resolves_a_symbol_only_the_flag_provides(
    tmp_path, isolated_project, rc_body
):
    library = tmp_path / "library"
    _resistor_symbol(library, "from_flag")
    rcfile = None
    if rc_body is not None:
        rcfile = str(tmp_path / "reset.rc")
        Path(rcfile).write_text(rc_body, encoding="utf-8")

    with pytest.raises(NetlistError) as exc:
        run_netlist("block.sch", "block.spice", rcfile=rcfile)
    assert exc.value.code == "unresolved_symbol"

    card = _resistor_card(isolated_project, rcfile=rcfile, symbol_path=[str(library)])
    assert card.endswith("from_flag")


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
@pytest.mark.parametrize(
    ("rc_entries", "flag_dirs", "winner"),
    [
        (["rc"], ["flag"], "rc"),
        (["placed"], ["flag", "placed"], "placed"),
        (["rc", "placed"], ["placed"], "rc"),
    ],
    ids=["rc-before-appended", "placed-before-appended", "rc-order-kept"],
)
def test_real_xschem_keeps_rc_entries_ahead_of_appended_ones(
    tmp_path, isolated_project, rc_entries, flag_dirs, winner
):
    for name in ("rc", "placed", "flag"):
        _resistor_symbol(tmp_path / name, f"from_{name}")
    rc = tmp_path / "xschemrc"
    listed = os.pathsep.join(str(tmp_path / name) for name in rc_entries)
    rc.write_text(f"set XSCHEM_LIBRARY_PATH {{{listed}}}\n", encoding="utf-8")

    card = _resistor_card(
        isolated_project,
        rcfile=str(rc),
        symbol_path=[str(tmp_path / name) for name in flag_dirs],
    )

    assert card.endswith(f"from_{winner}")
