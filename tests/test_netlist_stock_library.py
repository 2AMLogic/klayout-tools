"""``klt netlist`` resolves xschem's stock ``devices/`` symbols (issue #10029).

A symbol reference carries its directory part (``devices/ipin.sym``) and
xschem looks it up as ``<search path>/devices/ipin.sym``, so the stock
library's *parent* has to be on ``XSCHEM_LIBRARY_PATH``. xschem's built-in
default names its compile-time prefix instead, which an ``XSCHEM_SHAREDIR``
wrapper or a relocated unpack leaves pointing nowhere, and the usual PDK rc
file (``set XSCHEM_LIBRARY_PATH {}`` then the PDK directories) drops the
default altogether. ``run_netlist`` now evaluates ``STOCK_LIBRARY_TCL``
inside xschem (``--tcl``, after every rc file), appending
``$XSCHEM_SHAREDIR/xschem_library`` -- the *running* xschem's own share
directory -- when it holds ``devices/``.

The stubs here extend ``test_netlist.py``'s stub-xschem contract (see its
module docstring) to record the environment they were launched with. The Tcl
itself runs under a real ``tclsh`` where one is installed, and the live cases
run real xschem: the issue's reproduction, each in a layout whose default
search path lacks the parent of ``devices/`` though the stock library is
installed. Configured libraries and the working directory must keep their
precedence over the stock library.

Split from ``test_netlist.py``, which is at its file-size ceiling.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_xschem import (
    FORCED_XSCHEM_TCL,
    STOCK_LIBRARY_TCL,
    VERSION_PROBE_TIMEOUT_S,
    _launch_xschem,
)
from test_netlist import (  # noqa: F401  (fixtures imported from the sibling module)
    _STUB_PREAMBLE,
    _fake_pdk_root,
    _recorded_argv,
    _write_schematic,
    _write_stub,
    argv_log,
)

# --------------------------------------------------------------------------- #
# The forced `--tcl`, against the stub xschem
# --------------------------------------------------------------------------- #

#: Records the environment klt built for the launch, then netlists normally.
_STUB_RECORDS_ENV = (
    _STUB_PREAMBLE
    + r"""
printf 'PDK_ROOT=%s\nPDK=%s\nXSCHEM_USER_LIBRARY_PATH=%s\n' \
  "${PDK_ROOT-<unset>}" "${PDK-<unset>}" \
  "${XSCHEM_USER_LIBRARY_PATH-<unset>}" > "$ENV_LOG"
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)


@pytest.fixture
def env_log(tmp_path, monkeypatch) -> Path:
    """Where the stub records the environment it was launched with."""
    log = tmp_path / "env.log"
    monkeypatch.setenv("ENV_LOG", str(log))
    return log


def _tcl_of(argv: list[str]) -> str:
    """The value of the stub's ``--tcl`` option."""
    return argv[argv.index("--tcl") + 1]


@pytest.mark.parametrize("check", [False, True], ids=["generate", "check"])
@pytest.mark.parametrize("rcfile", [False, True], ids=["no-rcfile", "rcfile"])
def test_stock_library_tcl_is_passed_whatever_the_caller_asks_for(
    tmp_path, argv_log, rcfile, check
):
    """Like the flag set, the Tcl is not the caller's to drop: it reaches
    xschem with and without an ``--rcfile``, in generate and ``--check``
    modes, and the payload records the exact command line that ran."""
    schematic = _write_schematic(tmp_path)
    output = tmp_path / "b.spice"
    output.write_text("**.subckt block a b\n", encoding="utf-8")
    rc = None
    if rcfile:
        rc = tmp_path / "xschemrc"
        rc.write_text("# project-local rc\n", encoding="utf-8")

    report = run_netlist(
        schematic,
        str(output),
        check=check,
        xschem_binary=_write_stub(tmp_path, _STUB_RECORDS_ENV),
        rcfile=str(rc) if rc else None,
    )

    argv = _recorded_argv(argv_log)
    assert argv.count("--tcl") == 1
    assert _tcl_of(argv) == FORCED_XSCHEM_TCL
    assert report["xschem"]["argv"] == [report["xschem"]["binary"], *argv]
    # The schematic stays the last argument: the stub's own contract for
    # finding it, and xschem's for what to netlist.
    assert argv[-1] == schematic


def test_stock_library_tcl_leaves_the_pdk_and_symbol_path_env_as_built(
    tmp_path, argv_log, env_log, monkeypatch
):
    """The stock library is added by Tcl inside xschem, so nothing klt
    already exports for the child changes: the resolved PDK overrides the
    inherited values, and ``--symbol-path`` still lands ahead of the existing
    ``XSCHEM_USER_LIBRARY_PATH``."""
    root = _fake_pdk_root(tmp_path)
    syms = tmp_path / "syms"
    syms.mkdir()
    rc = tmp_path / "xschemrc"
    rc.write_text(f"set XSCHEM_LIBRARY_PATH {tmp_path}\n", encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", "/stale/root")
    monkeypatch.setenv("PDK", "stale")
    monkeypatch.setenv("XSCHEM_USER_LIBRARY_PATH", "/pre/existing")

    run_netlist(
        _write_schematic(tmp_path),
        str(tmp_path / "b.spice"),
        xschem_binary=_write_stub(tmp_path, _STUB_RECORDS_ENV),
        rcfile=str(rc),
        pdk="sky130A",
        pdk_root=str(root),
        symbol_path=[str(syms)],
    )

    seen = dict(line.split("=", 1) for line in env_log.read_text().splitlines())
    assert seen == {
        "PDK_ROOT": str(root),
        "PDK": "sky130A",
        "XSCHEM_USER_LIBRARY_PATH": os.pathsep.join(
            [os.path.realpath(syms), "/pre/existing"]
        ),
    }
    argv = _recorded_argv(argv_log)
    assert argv[argv.index("--rcfile") + 1] == str(rc)
    assert _tcl_of(argv) == FORCED_XSCHEM_TCL


# --------------------------------------------------------------------------- #
# What the Tcl does, under a real Tcl interpreter
# --------------------------------------------------------------------------- #


def _evaluated(
    tmp_path: Path, share: Path, before: str, *, sep: str = os.pathsep
) -> str:
    """``XSCHEM_LIBRARY_PATH`` after ``STOCK_LIBRARY_TCL`` runs with xschem's
    variables as xschem sets them before evaluating ``--tcl``."""
    script = tmp_path / "probe.tcl"
    script.write_text(
        f"set tcl_platform(pathSeparator) {{{sep}}}\n"
        f"set XSCHEM_SHAREDIR {{{share.as_posix()}}}\n"
        f"set XSCHEM_LIBRARY_PATH {{{before}}}\n"
        f"{STOCK_LIBRARY_TCL}\n"
        "puts $XSCHEM_LIBRARY_PATH\n",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [shutil.which("tclsh"), str(script)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return proc.stdout.rstrip("\n")


@pytest.mark.skipif(shutil.which("tclsh") is None, reason="requires a Tcl interpreter")
class TestStockLibraryTcl:
    @pytest.mark.parametrize(
        ("sep", "configured"),
        [(":", ["/pdk", "/project"]), (";", ["C:/pdk", "D:/project"])],
        ids=["unix", "windows"],
    )
    def test_appends_the_stock_library_root_after_the_existing_path(
        self, tmp_path, sep, configured
    ):
        """The fix itself: ``<share>/xschem_library`` -- the parent of
        ``devices/``, which is how the reference is looked up -- goes on the
        end of the path, so every entry an rc file or ``--symbol-path`` put
        there is still searched first."""
        share = Path("share/xschem")
        (tmp_path / share / "xschem_library" / "devices").mkdir(parents=True)

        result = _evaluated(tmp_path, share, sep.join(configured), sep=sep)

        assert result.split(sep) == [
            *configured,
            ".",
            f"{share.as_posix()}/xschem_library",
        ]

    def test_is_a_no_op_where_the_stock_devices_are_not_installed(self, tmp_path):
        """An install without the stock library keeps the path it had: the
        command adds nothing to search, and nothing to fail over."""
        share = tmp_path / "share" / "xschem"
        (share / "xschem_library").mkdir(parents=True)

        assert _evaluated(tmp_path, share, "/pdk") == "/pdk"

    def test_keeps_a_share_directory_with_spaces_whole(self, tmp_path):
        """xschem install prefixes may contain spaces; the two uses of
        ``$XSCHEM_SHAREDIR`` stay one Tcl word each."""
        share = tmp_path / "share dir" / "xschem"
        (share / "xschem_library" / "devices").mkdir(parents=True)

        assert _evaluated(tmp_path, share, "/pdk") == os.pathsep.join(
            ["/pdk", ".", f"{share.as_posix()}/xschem_library"]
        )


# --------------------------------------------------------------------------- #
# real xschem: the issue's reproduction, and what must stay ahead of the fix
# --------------------------------------------------------------------------- #

_PROBE_MARK = "klt-stock-library:"

#: The stock symbols the live sheets reference by their directory part.
_STOCK_PINS = ("ipin.sym", "opin.sym", "lab_pin.sym")

#: A sky130-style rc: the library path is *reset*, then the PDK's symbols are
#: added through the variables klt exports. Nothing else is on it, so the
#: default search path -- whatever the host installed -- no longer holds the
#: parent of ``devices/``.
_PDK_RC = (
    "set XSCHEM_LIBRARY_PATH {}\n"
    "append XSCHEM_LIBRARY_PATH $env(PDK_ROOT)/$env(PDK)/libs.tech/xschem\n"
)

#: The same rc, honouring what ``--symbol-path`` exports.
_CALLER_RC = _PDK_RC + (
    "if {[info exists env(XSCHEM_USER_LIBRARY_PATH)]} {\n"
    "  append XSCHEM_LIBRARY_PATH $tcl_platform(pathSeparator) "
    "$env(XSCHEM_USER_LIBRARY_PATH)\n"
    "}\n"
)

_HEAD = "v {xschem version=3.4.7 file_version=1.2}\nG {}\n"

#: A two-pin PDK resistor spanning ``(0, 0)`` to ``(0, 60)``.
_RESISTOR = (
    _HEAD
    + 'K {type=resistor\nformat="@name @pinlist @value"\ntemplate="name=r1 value=1k"}\n'
    "V {}\nS {}\nE {}\n"
    "B 5 -1.25 -1.25 1.25 1.25 {name=p dir=inout}\n"
    "B 5 -1.25 58.75 1.25 61.25 {name=m dir=inout}\n"
)

_SHEET = (
    _HEAD
    + 'K {type=subcircuit\nformat="@name @pinlist @symname"\ntemplate="name=x1"}\n'
    "V {}\nS {}\nE {}\n"
    "C {devices/ipin.sym} 0 0 0 0 {name=p1 lab=A}\n"
    "C {pdkres.sym} 0 0 0 0 {name=R1 value=1k}\n"
    "C {devices/opin.sym} 0 60 0 0 {name=p2 lab=B}\n"
    "C {devices/lab_pin.sym} 0 0 0 0 {name=l1 lab=A}\n"
)

#: The sheet without the PDK device, for the run that names no PDK.
_PINS_ONLY = _SHEET.replace("C {pdkres.sym} 0 0 0 0 {name=R1 value=1k}\n", "")

_PORT_LINES = (".subckt block A B", "*.ipin A", "*.opin B")


def _pin(kind: str, fmt: str) -> str:
    """A one-pin ``kind`` symbol at the origin that emits ``fmt``."""
    return (
        f'{_HEAD}K {{type={kind}\nformat="{fmt}"\n'
        'template="name=p1 lab=xxx"}\n'
        "V {}\nS {}\nE {}\n"
        "B 5 -1.25 -1.25 1.25 1.25 {name=p dir=out}\n"
    )


def _pdk(tmp_path: Path) -> Path:
    """An install root whose ``sky130A`` variant ships ``pdkres.sym``."""
    root = _fake_pdk_root(tmp_path)
    (root / "sky130A" / "libs.tech" / "xschem").mkdir()
    (root / "sky130A" / "libs.tech" / "xschem" / "pdkres.sym").write_text(
        _RESISTOR, encoding="utf-8"
    )
    return root


def _rc(tmp_path: Path, body: str) -> str:
    rc = tmp_path / "xschemrc"
    rc.write_text(body, encoding="utf-8")
    return str(rc)


def _home_with_rc(tmp_path: Path, body: str) -> str:
    """A writable ``HOME`` whose ``~/.xschem/xschemrc`` is ``body``."""
    conf = tmp_path / "home" / ".xschem"
    conf.mkdir(parents=True)
    (conf / "xschemrc").write_text(body, encoding="utf-8")
    return str(tmp_path / "home")


def _netlist(tmp_path: Path, sheet: str, **kwargs) -> list[str]:
    """Block-export ``sheet`` with real xschem; the written cards."""
    schematic = tmp_path / "block.sch"
    schematic.write_text(sheet, encoding="utf-8")
    output = tmp_path / "block.spice"
    report = run_netlist(
        str(schematic), str(output), block=True, provenance_header=False, **kwargs
    )
    assert report["status"] == "generated"
    return output.read_text(encoding="utf-8").splitlines()


@pytest.fixture(scope="module")
def stock_library(tmp_path_factory) -> Iterator[Path]:
    """``<share dir>/xschem_library`` of the running xschem when it holds the
    stock port symbols, else every live case skips.

    The share directory is read from xschem itself, through the same
    ``--tcl`` the fix relies on, so the precondition is the acceptance
    criterion's own: *the running xschem has those files under its runtime
    share directory*, wherever this host installed it.
    """
    binary = shutil.which("xschem")
    if binary is None:
        pytest.skip("xschem not on PATH")
    try:
        _, stdout, _, _ = _launch_xschem(
            [
                binary,
                "-x",
                "-q",
                "-r",
                "--tcl",
                f'puts "{_PROBE_MARK}$XSCHEM_SHAREDIR"; flush stdout; exit 0',
            ],
            VERSION_PROBE_TIMEOUT_S,
            env={**os.environ, "HOME": str(tmp_path_factory.mktemp("xschem-home"))},
        )
    except NetlistError:
        pytest.skip("xschem did not answer the share-directory probe")
    share = next(
        (
            line.removeprefix(_PROBE_MARK)
            for line in stdout.splitlines()
            if line.startswith(_PROBE_MARK)
        ),
        None,
    )
    library = Path(share) / "xschem_library" if share else None
    if library is None or not all(
        (library / "devices" / pin).is_file() for pin in _STOCK_PINS
    ):
        pytest.skip(f"this xschem install has no stock devices/ under {share!r}")
    yield library


@pytest.mark.parametrize("with_pdk", [False, True], ids=["no-pdk", "resolved-pdk"])
def test_real_xschem_resolves_stock_devices_with_no_project_rcfile(
    tmp_path, monkeypatch, stock_library, with_pdk
):
    """The acceptance criterion's own case, on every host alike: no rc file
    of any kind (a ``HOME`` whose rc sets no path) and no ``--symbol-path``,
    so xschem's default is the whole search path -- its ``devices``-suffixed
    compile-time entry does not match a reference that carries ``devices/``
    itself. With a PDK resolved and exported, and without one, the stock pins
    and net label resolve and the block carries its ports; before the fix
    this raised ``unresolved_symbol`` on ``devices/ipin.sym``.

    A ``lab_pin`` writes no card, so its resolution is exactly the absence
    of that failure.
    """
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.setenv("HOME", _home_with_rc(tmp_path, "# no library path\n"))
    pdk = {"pdk": "sky130A", "pdk_root": str(_pdk(tmp_path))} if with_pdk else {}

    cards = _netlist(tmp_path, _PINS_ONLY, **pdk)

    assert all(line in cards for line in _PORT_LINES)


@pytest.mark.parametrize("rc_via", ["user", "project"])
def test_real_xschem_resolves_stock_devices_with_a_resolved_pdk(
    tmp_path, monkeypatch, stock_library, rc_via
):
    """With a PDK resolved and exported: its device resolves through the rc
    that reads ``$env(PDK_ROOT)``/``$env(PDK)``, the stock symbols through
    the appended library root. ``user`` is the usual sky130 setup,
    ``~/.xschem/xschemrc`` resetting the path to the PDK's symbols alone;
    ``project`` hands the same rc to ``--rcfile``, which must be honoured
    just the same."""
    root = _pdk(tmp_path)
    pdk = {"pdk": "sky130A", "pdk_root": str(root)}
    if rc_via == "project":
        pdk["rcfile"] = _rc(tmp_path, _PDK_RC)
    else:
        monkeypatch.setenv("HOME", _home_with_rc(tmp_path, _PDK_RC))

    cards = _netlist(tmp_path, _SHEET, **pdk)

    assert all(line in cards for line in _PORT_LINES)
    assert "R1 A B 1k" in cards


def test_real_xschem_keeps_the_pdk_ahead_of_the_stock_library(tmp_path, stock_library):
    """The PDK's symbols keep precedence: its own ``devices/ipin.sym`` wins
    over the stock one of the same name, while the stock symbols the PDK does
    not ship still resolve."""
    root = _pdk(tmp_path)
    devices = root / "sky130A" / "libs.tech" / "xschem" / "devices"
    devices.mkdir()
    (devices / "ipin.sym").write_text(
        _pin("ipin", "*.ipin @lab pdk_wins"), encoding="utf-8"
    )

    cards = _netlist(
        tmp_path,
        _SHEET,
        rcfile=_rc(tmp_path, _PDK_RC),
        pdk="sky130A",
        pdk_root=str(root),
    )

    assert "*.ipin A pdk_wins" in cards
    assert "*.opin B" in cards
    assert "R1 A B 1k" in cards


def test_real_xschem_keeps_a_caller_symbol_path_ahead_of_the_stock_library(
    tmp_path, stock_library
):
    """A ``--symbol-path`` directory keeps precedence the same way, through
    the ``XSCHEM_USER_LIBRARY_PATH`` the project rc honours."""
    root = _pdk(tmp_path)
    extra = tmp_path / "extra"
    (extra / "devices").mkdir(parents=True)
    (extra / "devices" / "opin.sym").write_text(
        _pin("opin", "*.opin @lab caller_wins"), encoding="utf-8"
    )

    cards = _netlist(
        tmp_path,
        _SHEET,
        rcfile=_rc(tmp_path, _CALLER_RC),
        pdk="sky130A",
        pdk_root=str(root),
        symbol_path=[str(extra)],
    )

    assert "*.ipin A" in cards
    assert "*.opin B caller_wins" in cards
    assert "R1 A B 1k" in cards


def test_real_xschem_keeps_a_project_resistor_ahead_of_stock(
    tmp_path, monkeypatch, stock_library
):
    monkeypatch.chdir(tmp_path)
    devices = tmp_path / "devices"
    devices.mkdir()
    project_resistor = _RESISTOR.replace('@value"', '@value tc1=0.002"')
    (devices / "res.sym").write_text(project_resistor, encoding="utf-8")

    cards = _netlist(
        tmp_path,
        _SHEET.replace("pdkres.sym", "devices/res.sym"),
        rcfile=_rc(tmp_path, _PDK_RC),
        pdk="sky130A",
        pdk_root=str(_pdk(tmp_path)),
    )

    assert all(line in cards for line in _PORT_LINES)
    assert "R1 A B 1k tc1=0.002" in cards
