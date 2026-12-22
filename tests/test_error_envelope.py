"""The error envelope keeps ``klt``'s exit code when nobody reads stderr.

Issue #10317: ``klt pex ... 2>&1 | head -1`` exits with the documented error
code, never CPython's shutdown-flush status ``120``."""

import errno
import json
import os
import subprocess
import sys

import pytest

from klayout_tools.cli.output import (
    ERROR_EXIT_CODE,
    EXIT_USAGE_ERROR,
    emit_error,
)

#: Every envelope shape and both documented codes.
_EMIT_ERROR_CASES = [
    ("json", ERROR_EXIT_CODE),
    ("text", ERROR_EXIT_CODE),
    ("json", EXIT_USAGE_ERROR),
    ("text", EXIT_USAGE_ERROR),
]

#: ``emit_error`` in a fresh interpreter: only a process can show the exit
#: status its shutdown flush of stderr leaves behind, which the in-process
#: return value of a swallowed error cannot.
_EMIT_ERROR_IN_A_FRESH_INTERPRETER = (
    "import sys\n"
    "from klayout_tools.cli.output import emit_error\n"
    "sys.exit(emit_error('pex', 'layout missing', sys.argv[1],"
    " exit_code=int(sys.argv[2])))\n"
)


def _emit_error_in_a_fresh_interpreter(format, exit_code, **run):
    return subprocess.run(
        [
            sys.executable,
            "-c",
            _EMIT_ERROR_IN_A_FRESH_INTERPRETER,
            format,
            str(exit_code),
        ],
        stdout=subprocess.PIPE,
        timeout=120,
        **run,
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize(("format", "exit_code"), _EMIT_ERROR_CASES)
def test_emit_error_exit_status_does_not_depend_on_its_reader(format, exit_code):
    """With nobody left to read stderr the envelope cannot be delivered, but
    the exit code still is -- the same one a connected reader gets, for a
    post-parse usage error (2) as for an application error (1).

    Before the fix the write raised ``BrokenPipeError`` out of the command,
    and the interpreter's shutdown flush of stderr then failed as well, which
    CPython reports as exit ``120``: an unknown status in place of the class.
    """
    read_end, write_end = os.pipe()
    os.close(read_end)  # whoever read klt's stderr has gone away
    try:
        deserted = _emit_error_in_a_fresh_interpreter(
            format, exit_code, stderr=write_end
        )
    finally:
        os.close(write_end)
    connected = _emit_error_in_a_fresh_interpreter(
        format, exit_code, stderr=subprocess.PIPE
    )

    assert deserted.returncode == connected.returncode == exit_code
    assert deserted.stdout == connected.stdout == b""
    stderr = connected.stderr.decode()
    if format == "json":
        assert json.loads(stderr) == {
            "schema_version": 1,
            "error": {"command": "pex", "message": "layout missing"},
        }
    else:
        assert stderr == "klt pex: layout missing\n"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize(("format", "exit_code"), _EMIT_ERROR_CASES)
def test_emit_error_points_a_deserted_stderr_at_the_null_device(
    monkeypatch, format, exit_code
):
    """The stream itself is sent to the null device once its reader is gone,
    as the Python docs advise for ``SIGPIPE``: the envelope's buffered
    remainder and every later write flush harmlessly, so the shutdown flush
    has nothing left to fail on. A block-buffered sink shows that the failure
    is surfaced by the envelope write, not left for the first later flush."""
    read_end, write_end = os.pipe()
    sink = open(write_end, "w", encoding="utf-8")
    os.close(read_end)
    monkeypatch.setattr(sys, "stderr", sink)
    try:
        code = emit_error("pex", "layout missing", format, exit_code=exit_code)
        sink.write("later diagnostic\n")
        sink.flush()
    finally:
        sink.close()

    assert code == exit_code


class _Unwritable:
    """A stream every write to fails with the given error."""

    def __init__(self, error):
        self.error = error

    def write(self, text):
        raise self.error


@pytest.mark.parametrize("format", ["json", "text"])
def test_emit_error_still_raises_any_other_stderr_write_error(monkeypatch, format):
    """Only a reader that has gone is undeliverable-by-design. Any other
    failure of the stream -- a full disk, a closed descriptor -- is still an
    error the caller hears about."""
    monkeypatch.setattr(sys, "stderr", _Unwritable(OSError(errno.EIO, "I/O error")))

    with pytest.raises(OSError, match="I/O error"):
        emit_error("pex", "layout missing", format)
