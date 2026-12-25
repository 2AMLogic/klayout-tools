"""The report keeps ``klt``'s exit code when nobody reads stdout.

Issue #10424: ``klt drc --check report.json | head -1``, or a supervisor that
stops reading, exits with the verdict -- never CPython's shutdown-flush
status ``120``, never a ``BrokenPipeError`` traceback.

Issue #10450: the stdout writes that bypass ``emit_success`` -- a bare
``klt``'s blurb, ``--version``, argparse's help -- keep their exit ``0`` the
same way, and with stdout closed at launch (``klt ... >&-``)."""

import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools.cli.output import emit_success

#: The drifted payload a ``--check`` verb emits before returning ``3``.
_REPORT = {"report": "example.drc.json", "status": "drifted", "drift": []}
_EXIT_DRIFTED = 3

#: Both report shapes.
_FORMATS = ["json", "text"]

#: ``emit_success`` then the verdict, the way ``klt drc --check`` ends.
_EMIT_SUCCESS_IN_A_FRESH_INTERPRETER = (
    "import sys\n"
    "from klayout_tools.cli.output import emit_success\n"
    "emit_success({'report': 'example.drc.json', 'status': 'drifted',"
    " 'drift': []}, sys.argv[1],\n"
    "             lambda payload: print('report: ' + payload['report']))\n"
    "sys.exit(3)\n"
)


def _emit_success_in_a_fresh_interpreter(format, unbuffered, **run):
    """Run ``emit_success`` in a fresh interpreter: only a process can show
    the exit status its shutdown flush of stdout leaves behind, which the
    in-process return value of a swallowed error cannot. ``unbuffered`` is
    ``python -u``: the reader's absence then raises from the write itself
    instead of surfacing at a flush."""
    return subprocess.run(
        [
            sys.executable,
            *(["-u"] if unbuffered else []),
            "-c",
            _EMIT_SUCCESS_IN_A_FRESH_INTERPRETER,
            format,
        ],
        stderr=subprocess.PIPE,
        timeout=120,
        **run,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize("format", _FORMATS)
@pytest.mark.parametrize("unbuffered", [False, True], ids=["buffered", "unbuffered"])
def test_emit_success_exit_status_does_not_depend_on_its_stdout_reader(
    format, unbuffered
):
    """With nobody left to read the report it cannot be delivered, but the
    exit code still is -- the one a connected reader gets, in both formats.

    Before the fix a block-buffered stdout (a pipe by default) only heard of
    the reader at its shutdown flush, which CPython reports as exit ``120``,
    and an unbuffered one raised ``BrokenPipeError`` out of the command for
    exit ``1`` with a traceback.
    """
    read_end, write_end = os.pipe()
    os.close(read_end)  # whoever read klt's report has gone away
    try:
        deserted = _emit_success_in_a_fresh_interpreter(
            format, unbuffered, stdout=write_end
        )
    finally:
        os.close(write_end)
    connected = _emit_success_in_a_fresh_interpreter(
        format, unbuffered, stdout=subprocess.PIPE
    )

    assert deserted.returncode == connected.returncode == _EXIT_DRIFTED
    assert deserted.stderr == connected.stderr == b""
    stdout = connected.stdout.decode()
    if format == "json":
        assert json.loads(stdout) == _REPORT
    else:
        assert stdout == "report: example.drc.json\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize("format", _FORMATS)
def test_emit_success_points_a_deserted_stdout_at_the_null_device(monkeypatch, format):
    """The stream itself is sent to the null device once its reader is gone,
    as the Python docs advise for ``SIGPIPE``: the report's buffered remainder
    and every later write flush harmlessly, so the shutdown flush has nothing
    left to fail on. A block-buffered sink shows that the reader's absence is
    surfaced by the report's own flush, not left for the first later one."""
    read_end, write_end = os.pipe()
    sink = open(write_end, "w", encoding="utf-8")
    os.close(read_end)
    monkeypatch.setattr(sys, "stdout", sink)
    try:
        emit_success(_REPORT, format, lambda payload: print(payload["status"]))
        sink.write("later diagnostic\n")
        sink.flush()
    finally:
        sink.close()


class _Failing:
    """A stream whose ``failing`` method (``write`` or ``flush``) raises
    ``error``; every other write is accepted."""

    def __init__(self, failing, error):
        self.failing = failing
        self.error = error

    def write(self, text):
        if self.failing == "write":
            raise self.error
        return len(text)

    def flush(self):
        if self.failing == "flush":
            raise self.error


@pytest.mark.parametrize("format", _FORMATS)
@pytest.mark.parametrize("failing", ["write", "flush"])
def test_emit_success_still_raises_any_other_stdout_write_error(
    monkeypatch, format, failing
):
    """Only a reader that has gone is undeliverable-by-design. Any other
    failure of the stream -- a full disk, a closed descriptor -- is still an
    error the caller hears about, whether the report's write or its flush
    meets it."""
    monkeypatch.setattr(
        sys, "stdout", _Failing(failing, OSError(errno.EIO, "I/O error"))
    )

    with pytest.raises(OSError, match="I/O error"):
        emit_success(_REPORT, format, lambda payload: print(payload["status"]))


_REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize("format", _FORMATS)
def test_cli_check_keeps_its_verdict_without_a_stdout_reader(format):
    """Regression test for #10424, the invocation from the issue: ``klt drc
    --check report.json | true``. The checked-in example report drifts, so
    the verdict a gate reads from the exit code is ``3`` whether or not
    anybody is left to read the report."""
    cmd = [
        sys.executable,
        "-m",
        "klayout_tools.cli",
        "drc",
        "--check",
        "examples/drc/example.drc.json",
        "--format",
        format,
    ]
    connected = subprocess.run(cmd, capture_output=True, cwd=_REPO_ROOT, timeout=120)
    # Closing fd 1 before Python starts gives it sys.stdout = None.
    closed = subprocess.run(
        ["sh", "-c", 'exec "$@" >&-', "sh", *cmd],
        capture_output=True,
        cwd=_REPO_ROOT,
        timeout=120,
    )
    read_end, write_end = os.pipe()
    os.close(read_end)  # whoever read klt's report has gone away
    try:
        deserted = subprocess.run(
            cmd, stdout=write_end, stderr=subprocess.PIPE, cwd=_REPO_ROOT, timeout=120
        )
    finally:
        os.close(write_end)

    assert closed.returncode == _EXIT_DRIFTED, closed.stderr
    assert deserted.returncode == connected.returncode == _EXIT_DRIFTED
    assert closed.stderr == deserted.stderr == connected.stderr == b""
    report = connected.stdout.decode()
    if format == "json":
        assert json.loads(report)["status"] == "drifted"
    else:
        assert "status: drifted\n" in report


#: Invocations that write to stdout outside ``emit_success``, each exiting
#: ``0`` with a connected reader: the blurb ``cli.main`` prints for a bare
#: ``klt``, the ``--version`` action, and argparse's help for the top level
#: and for a subcommand (issue #10450).
_OUTSIDE_EMIT_SUCCESS = [
    [],
    ["--version"],
    ["--help"],
    ["version", "--help"],
]


def _klt_command(args: list[str], unbuffered: bool) -> list[str]:
    """``klt args`` in a fresh interpreter; ``unbuffered`` is ``python -u``."""
    return [
        sys.executable,
        *(["-u"] if unbuffered else []),
        "-m",
        "klayout_tools.cli",
        *args,
    ]


def _run_klt(cmd: list[str], **run) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, stderr=subprocess.PIPE, cwd=_REPO_ROOT, timeout=120, **run
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize(
    "args", _OUTSIDE_EMIT_SUCCESS, ids=["bare", "--version", "--help", "version --help"]
)
@pytest.mark.parametrize("unbuffered", [False, True], ids=["buffered", "unbuffered"])
def test_cli_stdout_writes_outside_emit_success_keep_exit_0_without_a_reader(
    args, unbuffered
):
    """Regression test for #10450: ``klt``, ``klt --version`` and ``klt
    --help`` exit ``0`` with a connected stdout, with stdout closed at
    launch (``>&-``), and with a pipe whose reader closed its end before the
    process started.

    Before the fix, with the reader gone, the blurb and the version line
    exited ``120`` (buffered) or ``1`` with a ``BrokenPipeError`` traceback
    (unbuffered), and a subcommand's help -- short enough to stay in the
    stream's buffer until the shutdown flush -- exited ``120``. The top
    level's help is the long case, which already came out ``0``: its write
    fails inside argparse's own ``_print_message``, which swallows the error.

    Closed at launch leaves ``sys.stdout`` ``None``: the ``print`` calls are
    no-ops then, and argparse writes the help text to stderr instead.
    """
    connected = _run_klt(_klt_command(args, unbuffered), stdout=subprocess.PIPE)
    closed = _run_klt(
        ["sh", "-c", 'exec "$@" >&-', "sh", *_klt_command(args, unbuffered)],
        stdout=subprocess.PIPE,
    )
    read_end, write_end = os.pipe()
    os.close(read_end)
    try:
        deserted = _run_klt(_klt_command(args, unbuffered), stdout=write_end)
    finally:
        os.close(write_end)

    assert connected.stdout
    assert connected.returncode == closed.returncode == deserted.returncode == 0
    assert connected.stderr == deserted.stderr == b""
    assert closed.stdout == b""
    assert closed.stderr == (connected.stdout if "--help" in args else b"")
