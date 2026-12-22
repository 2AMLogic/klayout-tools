"""Point a standard stream whose reader has gone at the null device.

Whatever reads a ``klt`` process's stderr or stdout may close its end of the
pipe early -- ``klt pex ... 2>&1 | head -1``, ``klt drc --check ... | head``,
a supervisor that stops reading. Python ignores ``SIGPIPE``, so a later write
raises ``BrokenPipeError`` instead of ending the process, and the bytes stay
buffered: every later flush fails too, including the interpreter's own at
shutdown, which CPython reports as exit ``120``. As the Python docs advise
for ``SIGPIPE``, pointing the descriptor at the null device lets that
remainder flush harmlessly.

The CLI's stdout report, its stderr diagnostics and the PEX measure forwarder
share this remedy.
"""

from __future__ import annotations

import errno
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TextIO


def silence(stream: TextIO) -> None:
    """Point a stream whose reader has gone at the null device, as the Python
    docs advise for ``SIGPIPE``, so its buffered remainder flushes harmlessly.

    A stream without a descriptor (a test's capture, an in-memory sink) is
    left alone: it has no reader to lose."""
    try:
        fd = stream.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
    except (OSError, ValueError):
        return
    try:
        os.dup2(devnull, fd)
        stream.flush()
    except (OSError, ValueError):
        pass
    finally:
        os.close(devnull)


@contextmanager
def _ignore_closed_reader(which: str) -> Iterator[None]:
    """Guard a write or flush on ``sys.<which>`` at the point where it can
    safely be dropped."""
    try:
        yield
    except OSError as exc:
        stream = getattr(sys, which)
        if exc.errno != errno.EPIPE or stream is None:
            raise
        silence(stream)


@contextmanager
def ignore_closed_stderr() -> Iterator[None]:
    """Guard a stderr write or flush at the point where it can safely be dropped."""
    with _ignore_closed_reader("stderr"):
        yield


@contextmanager
def ignore_closed_stdout() -> Iterator[None]:
    """Guard a stdout write or flush at the point where it can safely be
    dropped.

    A report on a pipe is block-buffered, so its writes usually succeed and
    the reader's absence surfaces only at a flush: guard that too, not just
    the writes."""
    with _ignore_closed_reader("stdout"):
        yield


def print_diagnostic(message: str) -> None:
    with ignore_closed_stderr():
        print(message, file=sys.stderr, flush=True)
