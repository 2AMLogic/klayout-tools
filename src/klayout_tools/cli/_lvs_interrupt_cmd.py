"""Report a ``klt lvs`` run that a signal ended (issue #12536).

A run stopped by its caller's ``timeout`` used to leave nothing: no line on
stderr, and at ``-o PATH`` either no file or the report of an earlier run. The
run now writes the error envelope first (``error.code`` ``"interrupted"``),
naming the stage that was open, how long it had been, and the last object
counts the extraction reported, and the same envelope replaces whatever
``-o PATH`` held. It has no ``status`` and no ``mismatches``, so nothing reads
it as a verdict. The signal then takes its effect: the process ends by it, as
it always did.

Nothing here may keep the process from ending, so no write waits for a reader
that may never come: a full stderr pipe gets :data:`_STDERR_S` to make room,
and a FIFO or device at ``-o PATH`` gets what it takes at once. An envelope
that cannot be delivered is dropped, and the signal is passed on regardless.
"""

from __future__ import annotations

import argparse
import contextlib
import gzip
import io
import json
import os
import signal
import stat
import sys
import time
from typing import Any

from .._broken_pipe import accepts_line, print_best_effort, silence
from ..lvs_interrupt import Interrupted, pass_on
from ._error_envelope import error_envelope
from .output import emit_error, write_json_file

#: ``error.code`` of a run ended by ``SIGTERM`` or ``SIGINT``.
CODE = "interrupted"
#: Seconds a stderr that takes nothing now has to make room for the envelope.
_STDERR_S = 1.0


def _save(envelope: dict[str, Any], path: str) -> None:
    """Write ``envelope`` to ``path`` as a report is written, except that a
    FIFO or device is never waited for: :class:`OSError` if it is not ready."""
    try:
        regular = stat.S_ISREG(os.stat(path).st_mode)
    except FileNotFoundError:
        regular = True  # a new file
    if regular:
        write_json_file(envelope, path)
        return
    data = f"{json.dumps(envelope, indent=2)}\n".encode()
    if path.endswith(".gz"):
        data = gzip.compress(data, mtime=0)
    fd = os.open(path, os.O_WRONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        while data:
            data = data[os.write(fd, data) :]
    finally:
        os.close(fd)


def _write_stderr(text: str, signum: int) -> None:
    """Write ``text`` to stderr if it can take it within :data:`_STDERR_S`."""
    deadline = time.monotonic() + _STDERR_S
    while not (ready := accepts_line(sys.stderr)) and time.monotonic() < deadline:
        time.sleep(0.05)
    if ready:
        print_best_effort(text)
    if signal.getsignal(signum) is signal.default_int_handler and not accepts_line(
        sys.stderr
    ):
        # The KeyboardInterrupt traceback goes there next, and would wait.
        silence(sys.stderr)


def emit_interrupted(exc: Interrupted, args: argparse.Namespace) -> int:
    """Write the interrupted run's envelope to stderr and to ``-o PATH``,
    then pass the signal on. Returns the exit code for a caller whose own
    handler survives the signal; the ``klt`` process ends by it instead."""
    try:
        return _report(exc, args)
    finally:
        pass_on(exc.signum)


def _report(exc: Interrupted, args: argparse.Namespace) -> int:
    state = exc.details
    stage = state["stage"]
    where = (
        f" during {stage} ({state['stage_seconds']:.1f}s in that stage)"
        if stage is not None
        else ""
    )
    message = (
        f"interrupted by {state['signal']}{where} after "
        f"{state['elapsed_seconds']:.1f}s; no LVS verdict was reached"
    )
    details = {"interrupted": state}
    carried: tuple[str, ...] = ()
    if args.output:
        try:
            _save(error_envelope("lvs", message, CODE, details), args.output)
        except OSError as failure:
            carried = (args.output,)
            message += (
                f"; the partial report could not be written to "
                f"'{args.output}': {failure}"
            )
    with contextlib.redirect_stderr(io.StringIO()) as composed:
        code = emit_error(
            "lvs", message, args.format, code=CODE, details=details, carried=carried
        )
    _write_stderr(composed.getvalue().removesuffix("\n"), exc.signum)
    return code
