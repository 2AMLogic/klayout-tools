"""``klt netlist`` with a ``$HOME`` xschem cannot use (issue #9734).

xschem creates ``$HOME/.xschem`` in ``Tcl_AppInit()``, before it reads any rc
file, and exits when the directory cannot be made, so a read-only or unset
``HOME`` ended the export with "xschem produced no fresh netlist file".
``run_netlist`` now launches the xschem child with ``HOME`` pointed at the
run's scratch directory whenever ``$HOME`` is not a writable directory.

The stubs here add that startup step to ``test_netlist.py``'s stub: each
makes ``$HOME/.xschem``, exits when it cannot, and only then netlists --
after recording the ``HOME`` it was given. Live cases run real xschem when
it is installed: the same reproduction, and a writable ``HOME`` still
reading ``~/.xschem/xschemrc``.

Split from ``test_netlist.py``, which is at its file-size ceiling. The
stub-``xschem`` contract and helpers are shared with it; see its module
docstring.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_pdk import _with_writable_home
from test_netlist import (  # noqa: F401  (argv_log is a fixture)
    _STUB_PREAMBLE,
    _fake_pdk_root,
    _write_schematic,
    _write_stub,
    argv_log,
)
from test_netlist_block_port_order import _write_real_fixtures

_STUB_HOME_GATE = r"""
printf '%s\n' "$HOME" > "$HOME_LOG"
[ -n "$HOME" ] && { [ -d "$HOME/.xschem" ] || mkdir "$HOME/.xschem"; } 2>/dev/null || {
  echo "Tcl_AppInit(): failure creating $HOME/.xschem" >&2
  exit 1
}
"""

_STUB_NEEDS_WRITABLE_HOME = (
    _STUB_PREAMBLE
    + _STUB_HOME_GATE
    + """
printf '%s\\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)

_STUB_HOME_GATE_NO_FILE = _STUB_PREAMBLE + _STUB_HOME_GATE + "\nexit 0\n"
_STUB_HOME_GATE_HANGS = (
    _STUB_PREAMBLE + _STUB_HOME_GATE + "\nwhile : ; do sleep 0.05; done\n"
)

_STUB_RECORDS_HOME_AND_PDK_ENV = (
    _STUB_PREAMBLE
    + _STUB_HOME_GATE
    + r"""
printf 'HOME=%s\nPDK_ROOT=%s\nPDK=%s\nXSCHEM_USER_LIBRARY_PATH=%s\n' \
  "$HOME" "${PDK_ROOT-<unset>}" "${PDK-<unset>}" \
  "${XSCHEM_USER_LIBRARY_PATH-<unset>}" > "$HOME_LOG"
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
exit 1
"""
)


@pytest.fixture
def home_log(tmp_path, monkeypatch) -> Path:
    """Where the stubs record the environment they were launched with."""
    log = tmp_path / "home.log"
    monkeypatch.setenv("HOME_LOG", str(log))
    return log


@pytest.fixture(params=["read-only", "unset"])
def broken_home(request, tmp_path, monkeypatch) -> Iterator[str]:
    """Make ``$HOME`` unusable the two ways the issue names.

    Yields what ``klt``'s own ``os.environ`` must still hold afterwards: the
    read-only path, or ``""`` when there is no ``HOME`` at all.
    """
    if request.param == "unset":
        monkeypatch.delenv("HOME", raising=False)
        yield ""
        return
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0o500)
    try:
        if os.access(home, os.W_OK):
            pytest.skip("this account can write into a read-only directory")
        monkeypatch.setenv("HOME", str(home))
        yield str(home)
    finally:
        home.chmod(0o700)


def _netlist(tmp_path: Path, stub: str, **kwargs) -> dict:
    return run_netlist(
        _write_schematic(tmp_path),
        str(tmp_path / "b.spice"),
        xschem_binary=_write_stub(tmp_path, stub),
        **kwargs,
    )


def _child_home(log: Path) -> str:
    """``HOME`` as the stub saw it: ``""`` when the child was given none."""
    return log.read_text(encoding="utf-8").strip()


def _assert_run_scratch(child_home: str, argv_log: Path) -> None:
    """``child_home`` is the run's own ``klt-netlist-*`` work directory -- the
    one xschem wrote its netlist into -- and it has been removed."""
    argv = argv_log.read_text(encoding="utf-8").splitlines()
    work_dir = argv[argv.index("-o") + 1]
    assert child_home == work_dir
    assert os.path.basename(work_dir).startswith("klt-netlist-")
    assert not os.path.exists(work_dir)


def _unusable_home(tmp_path: Path, kind: str) -> str:
    if kind == "empty":
        return ""
    if kind == "missing":
        return str(tmp_path / "absent")
    path = tmp_path / "afile"
    path.write_text("not a directory\n", encoding="utf-8")
    if kind == "executable file":
        path.chmod(0o700)
    return str(path)


def test_stub_really_refuses_an_unwritable_home(
    tmp_path, argv_log, home_log, monkeypatch
):
    """Guard on the fixture itself: the stub must fail the way xschem does
    when its ``HOME`` cannot hold ``.xschem``, or the tests below would pass
    whether or not ``run_netlist`` replaces an unusable ``HOME``."""
    monkeypatch.setenv("HOME", str(tmp_path / "absent"))
    out_dir = tmp_path / "raw"
    out_dir.mkdir()
    proc = subprocess.run(
        [
            _write_stub(tmp_path, _STUB_NEEDS_WRITABLE_HOME),
            "-o",
            str(out_dir),
            _write_schematic(tmp_path),
        ],
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 1
    assert "Tcl_AppInit(): failure creating" in proc.stderr
    assert list(out_dir.iterdir()) == []


def test_unusable_home_is_replaced_by_the_run_scratch_dir(
    tmp_path, argv_log, home_log, broken_home
):
    """The issue's reproduction: a ``HOME`` that exists but cannot be written
    to, or no ``HOME`` at all. Either kills xschem before it netlists, so the
    child is given the run's own scratch directory as its home instead."""
    report = _netlist(tmp_path, _STUB_NEEDS_WRITABLE_HOME)

    assert report["status"] == "generated"
    assert (tmp_path / "b.spice").exists()
    _assert_run_scratch(_child_home(home_log), argv_log)


@pytest.mark.parametrize("kind", ["missing", "file", "executable file", "empty"])
def test_home_that_is_not_a_writable_directory_is_replaced(
    tmp_path, argv_log, home_log, monkeypatch, kind
):
    """A non-directory is unusable whatever its permission bits say: an
    executable file passes ``os.access`` and still cannot hold ``.xschem``.
    An empty ``HOME`` names the filesystem root, which xschem cannot write."""
    monkeypatch.setenv("HOME", _unusable_home(tmp_path, kind))

    report = _netlist(tmp_path, _STUB_NEEDS_WRITABLE_HOME)

    assert report["status"] == "generated"
    _assert_run_scratch(_child_home(home_log), argv_log)


@pytest.mark.parametrize(
    "existing_dot_xschem", [False, True], ids=["new", "with-.xschem"]
)
def test_writable_home_is_passed_through_unchanged(
    tmp_path, argv_log, home_log, monkeypatch, existing_dot_xschem
):
    """Only an unusable ``HOME`` is replaced. A writable one must reach xschem
    exactly as set -- with or without a ``~/.xschem`` -- or the user's
    ``~/.xschem/xschemrc`` would silently stop being read."""
    home = tmp_path / "home"
    (home / ".xschem" if existing_dot_xschem else home).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))

    assert _netlist(tmp_path, _STUB_NEEDS_WRITABLE_HOME)["status"] == "generated"

    assert _child_home(home_log) == str(home)
    assert (home / ".xschem").is_dir()


def test_override_reaches_the_child_only(tmp_path, argv_log, home_log, broken_home):
    """``klt``'s own environment keeps the ``HOME`` it started with, so
    parent-side lookups are untouched."""
    _netlist(tmp_path, _STUB_NEEDS_WRITABLE_HOME)

    assert os.environ.get("HOME") == (broken_home or None)


@pytest.mark.parametrize("with_pdk", [False, True])
@pytest.mark.parametrize("with_symbol_path", [False, True])
def test_home_override_composes_with_pdk_and_symbol_path_env(
    tmp_path, argv_log, home_log, monkeypatch, broken_home, with_pdk, with_symbol_path
):
    """The override layers onto the env klt already built for ``--pdk`` and
    ``--symbol-path``; none of them may crowd out the others."""
    root = _fake_pdk_root(tmp_path)
    syms = tmp_path / "syms"
    syms.mkdir()
    monkeypatch.setenv("XSCHEM_USER_LIBRARY_PATH", "/pre/existing")
    kwargs = {}
    if with_pdk:
        kwargs.update(pdk="sky130A", pdk_root=str(root))
    if with_symbol_path:
        kwargs.update(symbol_path=[str(syms)])

    report = _netlist(tmp_path, _STUB_RECORDS_HOME_AND_PDK_ENV, **kwargs)

    assert report["status"] == "generated"
    seen = dict(line.split("=", 1) for line in home_log.read_text().splitlines())
    _assert_run_scratch(seen["HOME"], argv_log)
    if with_pdk:
        assert seen["PDK_ROOT"] == str(root)
        assert seen["PDK"] == "sky130A"
    if with_symbol_path:
        assert seen["XSCHEM_USER_LIBRARY_PATH"] == os.pathsep.join(
            [os.path.realpath(syms), "/pre/existing"]
        )


@pytest.mark.parametrize(
    ("stub", "kwargs", "error"),
    [
        pytest.param(_STUB_NEEDS_WRITABLE_HOME, {}, None, id="generated"),
        pytest.param(
            _STUB_HOME_GATE_NO_FILE, {}, "produced no fresh netlist file", id="no-file"
        ),
        pytest.param(
            _STUB_HOME_GATE_HANGS,
            {"timeout_s": 0.5},
            "did not complete within",
            id="timeout",
        ),
    ],
)
def test_scratch_home_is_removed_whatever_the_outcome(
    tmp_path, argv_log, home_log, broken_home, stub, kwargs, error
):
    """The redirected ``HOME`` lives inside the work directory, so it goes
    with it -- on the failure paths too, which all return through ``finally``."""
    if error is None:
        assert _netlist(tmp_path, stub, **kwargs)["status"] == "generated"
    else:
        with pytest.raises(NetlistError, match=error):
            _netlist(tmp_path, stub, **kwargs)
    _assert_run_scratch(_child_home(home_log), argv_log)


def test_cli_reports_a_generated_netlist_with_an_unusable_home(
    tmp_path, argv_log, home_log, capsys, broken_home
):
    """Through the CLI the run is an ordinary success: exit 0 and the payload
    on stdout, where it used to be exit 1 and the error envelope on stderr."""
    output = tmp_path / "b.spice"
    code = main(
        [
            "netlist",
            _write_schematic(tmp_path),
            "-o",
            str(output),
            "--xschem-binary",
            _write_stub(tmp_path, _STUB_NEEDS_WRITABLE_HOME),
            "--format",
            "json",
        ]
    )

    assert code == 0
    assert json.loads(capsys.readouterr().out)["status"] == "generated"
    assert output.exists()


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
def test_real_xschem_exports_with_an_unusable_home(tmp_path, broken_home):
    """The issue's reproduction against real xschem, which the stubs stand in
    for: the export no longer ends at ``Tcl_AppInit(): failure creating
    $HOME/.xschem``, and yields the netlist a writable ``HOME`` gives."""
    rcfile, schematic = _write_real_fixtures(tmp_path, symbol=None)

    report = run_netlist(
        schematic,
        str(tmp_path / "cell.spice"),
        rcfile=rcfile,
        block=True,
        provenance_header=False,
    )

    assert report["status"] == "generated"
    written = (tmp_path / "cell.spice").read_text(encoding="utf-8")
    assert ".subckt cell vdda vssa inp outp bias" in written


@pytest.mark.skipif(shutil.which("xschem") is None, reason="xschem not on PATH")
def test_real_xschem_still_reads_the_user_rc_with_a_writable_home(
    tmp_path, monkeypatch
):
    """The other half of the contract, against real xschem: a usable ``HOME``
    is handed over as set, so ``~/.xschem/xschemrc`` is still sourced. Here
    that file is the only place the sheet's pins can be found, there being no
    ``--rcfile``."""
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    home = tmp_path / "home"
    (home / ".xschem").mkdir(parents=True)
    (home / ".xschem" / "xschemrc").write_text(
        f"set XSCHEM_LIBRARY_PATH {fixtures}\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    _, schematic = _write_real_fixtures(fixtures, symbol=None)

    report = run_netlist(
        schematic, str(tmp_path / "cell.spice"), block=True, provenance_header=False
    )

    assert report["status"] == "generated"
    written = (tmp_path / "cell.spice").read_text(encoding="utf-8")
    assert ".subckt cell vdda vssa inp outp bias" in written


def test_home_override_returns_a_new_env_and_leaves_the_input_alone(tmp_path):
    """The PDK/symbol-path env klt built is copied, never edited in place."""
    work_dir = tmp_path / "klt-netlist-unit"
    work_dir.mkdir()
    env = {"HOME": str(tmp_path / "absent"), "PDK_ROOT": "/pdks"}

    out = _with_writable_home(env, str(work_dir))

    assert out == {"HOME": str(work_dir), "PDK_ROOT": "/pdks"}
    assert env == {"HOME": str(tmp_path / "absent"), "PDK_ROOT": "/pdks"}


def test_home_override_without_a_prebuilt_env_copies_os_environ(tmp_path, monkeypatch):
    """No PDK and no --symbol-path means klt built no env at all; the child
    then gets a copy of klt's own, with only ``HOME`` replaced."""
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setenv("XSCHEM_USER_LIBRARY_PATH", "/kept")
    work_dir = str(tmp_path / "klt-netlist-unit")

    out = _with_writable_home(None, work_dir)

    assert out == {**os.environ, "HOME": work_dir}
    assert "HOME" not in os.environ


def test_writable_home_leaves_the_env_untouched(tmp_path, monkeypatch):
    """A usable ``HOME`` is not overridden: whatever klt built is handed back
    as the very same object."""
    monkeypatch.setenv("HOME", str(tmp_path))
    scratch = str(tmp_path / "scratch")
    env = dict(os.environ)

    assert _with_writable_home(None, scratch) is None
    assert _with_writable_home(env, scratch) is env
