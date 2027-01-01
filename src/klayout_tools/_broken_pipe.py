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
import socket
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from functools import partial
from typing import TextIO

#: ``(st_dev, st_ino)`` of each pipe or socket whose last line was cut short.
_cut_short: set[tuple[int, int]] = set()


def silence(stream: TextIO, *, restore: bool = False) -> None:
    """Point a stream whose reader has gone at the null device, as the Python
    docs advise for ``SIGPIPE``, so its buffered remainder flushes harmlessly.

    ``restore`` puts the descriptor back afterwards, so only that remainder is
    lost: for a failure that may pass, such as a full disk.

    A stream without a descriptor (a test's capture, an in-memory sink, a
    stand-in with no ``fileno``) is left alone: it has no reader to lose."""
    try:
        fd = stream.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
    except (AttributeError, OSError, ValueError):
        return
    saved = None
    try:
        if restore:
            saved = os.dup(fd)
        os.dup2(devnull, fd)
        stream.flush()
    except (OSError, ValueError):
        pass
    finally:
        os.close(devnull)
        if saved is not None:
            os.dup2(saved, fd)
            os.close(saved)


def print_best_effort(message: str, stream: TextIO | None = None) -> None:
    """Write a line that must never fail or hold up the run to ``stream``
    (stderr when omitted).

    For progress and advisories a run can do without (issues #10747, #10881):
    a line a full, unread pipe cannot take is skipped rather than waited for,
    and whatever the write raises -- a closed stream object, a full disk -- is
    dropped, along with anything it left buffered for the shutdown flush to
    fail on. A reader that has gone also has its stream silenced, as for every
    other writer.

    A file or a terminal is written through ``stream`` itself; a pipe or a
    socket by :func:`_write_now`, which never waits for the reader. With no
    stderr at all the line is dropped."""
    if stream is None:
        stream = sys.stderr
    try:
        reader = _reader_of(stream)
        if reader is not None:
            _write_now(stream, *reader, message)
        elif stream is not None:
            # The newline goes in the same write: `print` sends it on its own,
            # and another writer's line can land in between (issue #12196).
            stream.write(f"{message}\n")
            stream.flush()
    except OSError as exc:
        silence(stream, restore=exc.errno != errno.EPIPE)
    except ValueError:
        pass


def _reader_of(stream: TextIO) -> tuple[int, os.stat_result] | None:
    """``stream``'s descriptor and its status when a write there can wait for
    whoever reads it: a pipe or a socket."""
    if sys.platform == "win32":
        return None  # `select` takes only sockets there
    try:
        fd = stream.fileno()
        info = os.fstat(fd)
    except (AttributeError, OSError, ValueError):
        return None
    if stat.S_ISFIFO(info.st_mode) or stat.S_ISSOCK(info.st_mode):
        return fd, info
    return None


def _write_now(stream: TextIO, fd: int, info: os.stat_result, message: str) -> None:
    """Write as much of ``message`` as ``fd``'s pipe or socket takes without a
    wait for its reader.

    A line there is no room for is dropped, or cut between two characters; the
    next one then starts on a line of its own."""
    is_pipe = stat.S_ISFIFO(info.st_mode)
    key = (info.st_dev, info.st_ino)
    if key in _cut_short:
        message = "\n" + message
    # A unix socket takes a write of 1 KiB whole, as a pipe does PIPE_BUF.
    pieces = _pieces(f"{message}\n", stream, select.PIPE_BUF if is_pipe else 1024)
    begun = sent = 0
    with _sender(stream, fd, is_pipe) as send, suppress(BlockingIOError):
        for piece in pieces:
            # More than there is room for goes on only while the reader keeps
            # making it.
            if not select.select([], [fd], [], 0.1 if sent else 0)[1]:
                break
            begun += 1
            send(piece)
            sent += 1
    if sent == len(pieces):
        _cut_short.discard(key)
    elif begun:
        _cut_short.add(key)


def _pieces(text: str, stream: TextIO, limit: int) -> list[str]:
    """``text`` cut between characters into writes of at most ``limit`` bytes
    as ``stream`` encodes them, so what a reader gets of a cut line decodes."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    if len(text.encode(encoding, "backslashreplace")) <= limit:
        return [text]
    step = limit // 10  # `backslashreplace` takes at most 10 bytes a character
    return [text[start : start + step] for start in range(0, len(text), step)]


@contextmanager
def _sender(stream: TextIO, fd: int, is_pipe: bool) -> Iterator[Callable[[str], None]]:
    """How to write a piece of a line to ``stream``'s pipe or socket.

    Where it can, the write goes to the descriptor and never waits, even if
    another writer takes the room first. That needs the interpreter's own
    stderr, the one stream known to add nothing on the way there (unlike one
    that compresses), and an encoding with no byte-order mark, whose pieces
    need no memory of what came before. Otherwise it goes through ``stream``,
    safe only for as long as the room :func:`_write_now` saw is still there.

    Non-blocking mode belongs to the open file description, which other
    descriptors and processes share, so it is never switched. A socket takes a
    per-call flag. Linux reopens a pipe through procfs, which gives this write
    a description of its own."""

    def through_stream(piece: str) -> None:
        stream.write(piece)
        stream.flush()

    def to_descriptor(write: Callable[[memoryview], int]) -> Callable[[str], None]:
        def send(piece: str) -> None:
            rest = memoryview(piece.encode(stream.encoding, stream.errors or "strict"))
            while rest:
                rest = rest[write(rest) :]

        return send

    if stream is not sys.__stderr__ or "".encode(stream.encoding):
        yield through_stream
    elif not is_pipe:
        if socket.getdefaulttimeout() is not None:
            yield through_stream  # a socket object would switch the shared mode
            return
        with socket.socket(fileno=os.dup(fd)) as sock:
            yield to_descriptor(lambda data: sock.send(data, socket.MSG_DONTWAIT))
    else:
        try:
            own = os.open(f"/proc/self/fd/{fd}", os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            yield through_stream  # no procfs, or no reader left to open for
            return
        try:
            yield to_descriptor(partial(os.write, own))
        finally:
            os.close(own)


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
