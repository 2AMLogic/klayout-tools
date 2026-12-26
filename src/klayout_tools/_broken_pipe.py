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
import select
import stat
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import TextIO

#: Held while a shared descriptor is switched to non-blocking and back.
_mode_lock = threading.RLock()
#: ``(st_dev, st_ino)`` of each pipe whose last line was cut short.
_cut_short: set[tuple[int, int]] = set()


def silence(stream: TextIO) -> None:
    """Point a stream whose reader has gone at the null device, as the Python
    docs advise for ``SIGPIPE``, so its buffered remainder flushes harmlessly.

    A stream without a descriptor (a test's capture, an in-memory sink, a
    stand-in with no ``fileno``) is left alone: it has no reader to lose."""
    try:
        fd = stream.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
    except (AttributeError, OSError, ValueError):
        return
    try:
        os.dup2(devnull, fd)
        stream.flush()
    except (OSError, ValueError):
        pass
    finally:
        os.close(devnull)


def print_best_effort(message: str, stream: TextIO | None = None) -> None:
    """Write a line that must never fail or hold up the run to ``stream``
    (stderr when omitted).

    For progress and advisories a run can do without (issues #10747, #10881):
    a line a full, unread pipe cannot take is skipped rather than waited for,
    and whatever the write raises -- a closed stream object, a full disk -- is
    dropped. The line goes to the descriptor, past the stream's buffer, so a
    refused one leaves nothing for the shutdown flush to fail on. A reader
    that has gone also has its stream silenced, as for every other writer."""
    if stream is None:
        stream = sys.stderr
    try:
        try:
            # `select` and non-blocking mode are for sockets alone on Windows.
            fd = None if sys.platform == "win32" else stream.fileno()
        except (AttributeError, OSError):
            fd = None  # no descriptor, so no reader to wait for
        if fd is None:
            print(message, file=stream, flush=True)
        else:
            encoding = getattr(stream, "encoding", None) or "utf-8"
            errors = getattr(stream, "errors", None) or "backslashreplace"
            _write_now(fd, f"{message}\n".encode(encoding, errors))
    except OSError as exc:
        if exc.errno == errno.EPIPE:
            silence(stream)
    except ValueError:
        pass


def _write_now(fd: int, data: bytes) -> None:
    """Write as much of ``data`` to ``fd`` as it takes without stalling.

    A pipe takes a line of up to ``PIPE_BUF`` bytes whole or not at all. A
    longer one can be cut short when there is not room for all of it; the next
    line then starts on a line of its own."""
    info = os.fstat(fd)
    if not (stat.S_ISFIFO(info.st_mode) or stat.S_ISSOCK(info.st_mode)):
        os.write(fd, data)  # a file or a terminal: no reader to fall behind
        return
    pipe = (info.st_dev, info.st_ino)
    if pipe in _cut_short:
        data = b"\n" + data
    rest = memoryview(data)
    with _nonblocking(fd) as target, suppress(BlockingIOError):
        while rest:
            rest = rest[os.write(target, rest) :]
            # More than the pipe holds at once goes on only while its reader
            # keeps making room.
            if rest and not select.select([], [target], [], 0.1)[1]:
                break
    if not rest:
        _cut_short.discard(pipe)
    elif len(rest) < len(data):
        _cut_short.add(pipe)


@contextmanager
def _nonblocking(fd: int) -> Iterator[int]:
    """A descriptor for ``fd``'s pipe or socket on which a write never waits.

    Non-blocking mode belongs to the open file description, which other
    descriptors and processes share. Linux reopens a pipe through procfs,
    which gives this write a description of its own. Elsewhere, and for a
    socket, the mode is switched for the one write and then restored."""
    try:
        own = os.open(f"/proc/self/fd/{fd}", os.O_WRONLY | os.O_NONBLOCK)
    except OSError:
        own = None
    if own is not None:
        try:
            yield own
        finally:
            os.close(own)
        return
    with _mode_lock:
        blocking = os.get_blocking(fd)
        os.set_blocking(fd, False)
        try:
            yield fd
        finally:
            os.set_blocking(fd, blocking)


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


def ensure_stderr() -> None:
    """Give a process started with descriptor 2 closed (``klt ... 2>&-``) the
    null device for its stderr.

    CPython leaves ``sys.stderr`` as ``None`` then. A write through it raises
    ``AttributeError`` in place of the command's exit code, and to ``print``
    and to argparse ``file=None`` means *stdout*, where a ``--format json``
    report must stay one document (issue #10415). Nobody can read this stderr,
    so what is written to it is dropped, as it is once a reader has gone."""
    if sys.stderr is None:
        # The error handler is the one CPython gives the stderr it creates.
        sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="backslashreplace")


def accepts_line(stream: TextIO) -> bool:
    """Whether ``stream`` takes a short line now, without waiting for whoever
    reads it.

    ``False`` for a pipe that is open but full because nobody is reading it: a
    write there blocks until somebody does, possibly for good (issue #10747).
    A pipe reported writable has room for at least ``PIPE_BUF`` bytes. One
    whose reader has gone is writable too, since the write fails at once
    instead of waiting. So is a stream that cannot be asked: one without a
    descriptor, or any on Windows, where ``select`` takes only sockets."""
    try:
        return bool(select.select([], [stream.fileno()], [], 0)[1])
    except (AttributeError, OSError, ValueError):
        return True
