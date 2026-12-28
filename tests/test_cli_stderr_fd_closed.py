"""``klt`` started with file descriptor 2 closed (``klt ... 2>&-``).

Issue #10415: CPython then leaves ``sys.stderr`` as ``None``. The command
still exits with its own code, and nothing meant for stderr is written to
stdout in its place."""

import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager

import pytest

from klayout_tools._broken_pipe import ensure_stderr
from klayout_tools.cli import main

#: Runs its arguments as a command whose descriptor 2 is closed, not redirected.
_WITH_FD_2_CLOSED = ["/bin/sh", "-c", 'exec "$@" 2>&-', "sh"]

_USAGE_ERROR = 2
_PDK_EXPECTATION_UNMET = 6

#: One invocation per way ``klt`` reaches stderr, with the exit code a reader
#: of stderr sees.
_INVOCATIONS = [
    # A command's own usage check.
    pytest.param(["sim"], _USAGE_ERROR, id="sim"),
    pytest.param(["sim", "--format", "json"], _USAGE_ERROR, id="sim-json"),
    pytest.param(
        ["netlist", "x.sch", "--ignore-comments", "-o", "y.spice"],
        _USAGE_ERROR,
        id="netlist",
    ),
    pytest.param(
        ["netlist", "x.sch", "--ignore-comments", "-o", "y.spice", "--format", "json"],
        _USAGE_ERROR,
        id="netlist-json",
    ),
    # The error envelope.
    pytest.param(
        ["sim", "x.json", "--max-in-flight", "2"], _USAGE_ERROR, id="envelope"
    ),
    pytest.param(
        ["sim", "x.json", "--max-in-flight", "2", "--format", "json"],
        _USAGE_ERROR,
        id="envelope-json",
    ),
    # argparse's usage and help output.
    pytest.param(["nosuchverb"], _USAGE_ERROR, id="unknown-verb"),
    pytest.param(["drc", "--format", "json"], _USAGE_ERROR, id="missing-argument"),
    pytest.param(["pdk"], _USAGE_ERROR, id="group-without-subcommand"),
]


def _klt(args, cwd, *, fd_2_closed):
    command = [sys.executable, "-m", "klayout_tools.cli", *args]
    if fd_2_closed:
        return subprocess.run(
            [*_WITH_FD_2_CLOSED, *command],
            stdout=subprocess.PIPE,
            cwd=cwd,
            timeout=120,
        )
    return subprocess.run(command, capture_output=True, cwd=cwd, timeout=120)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX descriptor semantics")
@pytest.mark.parametrize(("args", "exit_code"), _INVOCATIONS)
def test_exit_code_and_stdout_do_not_depend_on_descriptor_2(tmp_path, args, exit_code):
    """Before the fix a write through the missing stream raised
    ``AttributeError`` (exit ``1``), and ``print`` and argparse, handed
    ``None`` for a file, wrote the error line or the usage text to stdout."""
    connected = _klt(args, tmp_path, fd_2_closed=False)
    closed = _klt(args, tmp_path, fd_2_closed=True)

    assert closed.returncode == connected.returncode == exit_code
    assert closed.stdout == connected.stdout == b""
    assert connected.stderr  # the invocation does have something to say


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX descriptor semantics")
def test_a_diagnostic_after_a_json_report_stays_off_stdout(tmp_path):
    """``klt pdk find --expect-version`` reports, then says on stderr why it
    exits ``6``. Before the fix that line followed the report on stdout, which
    then no longer parsed as one JSON document."""
    variant = tmp_path / "root" / "sky130A"
    (variant / "libs.tech" / "ngspice").mkdir(parents=True)
    (variant / "SOURCES").write_text(
        "open_pdks 0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8"
    )
    args = ["pdk", "find", "--pdk", "sky130A", "--pdk-root", str(tmp_path / "root")]
    args += ["--expect-version", "zzz", "--format", "json"]

    connected = _klt(args, tmp_path, fd_2_closed=False)
    closed = _klt(args, tmp_path, fd_2_closed=True)

    assert closed.returncode == connected.returncode == _PDK_EXPECTATION_UNMET
    assert connected.stderr.startswith(b"klt: PDK version expectation mismatch")
    assert closed.stdout == connected.stdout
    assert json.loads(closed.stdout)["variant"] == "sky130A"


@contextmanager
def _started_without_stderr():
    """``sys.stderr`` as CPython leaves it when descriptor 2 is closed at launch.

    For use inside a test's body: pytest's capture puts its own stream back
    at the start of every phase, so a ``None`` set by a fixture would be gone
    before the test ran."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "stderr", None)
        try:
            yield
        finally:
            if sys.stderr is not None:
                sys.stderr.close()


def test_main_gives_a_missing_stderr_the_null_device(monkeypatch):
    """In process, where coverage can see it: ``main`` replaces the missing
    stream before argparse can report the unknown verb on stdout."""
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)

    with _started_without_stderr():
        with pytest.raises(SystemExit) as usage_error:
            main(["nosuchverb"])
        stderr = sys.stderr

    assert usage_error.value.code == _USAGE_ERROR
    assert stdout.getvalue() == ""
    assert stderr is not None and stderr.name == os.devnull


def test_the_null_device_stderr_takes_text_that_cannot_be_encoded():
    """A path with undecodable bytes reaches a diagnostic as lone surrogates.
    CPython's own stderr escapes them; a strict stream would raise
    ``UnicodeEncodeError`` in place of the exit code."""
    with _started_without_stderr():
        ensure_stderr()

        print("klt: no such file: caf\udce9.gds", file=sys.stderr, flush=True)


def test_a_stderr_that_exists_is_left_alone(monkeypatch):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stderr", stream)

    ensure_stderr()

    assert sys.stderr is stream
