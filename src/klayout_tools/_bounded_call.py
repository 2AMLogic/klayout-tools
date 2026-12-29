"""Run a call that may not return within reason in a forked child, under a
wall-clock limit (issue #11743).

A long native KLayout call holds the interpreter lock until it returns, so
neither a thread nor a signal handler of the calling process can end it. A
child process can be killed, whatever it is doing.
"""

from __future__ import annotations

import contextlib
import ctypes
import math
import os
import pickle
import selectors
import signal
import struct
import sys
import time
import warnings
from collections.abc import Callable, Iterator
from typing import Any, BinaryIO, TypeVar

from ._broken_pipe import silence

#: Whether a limit can be enforced here. Without ``os.fork`` (Windows) the
#: call runs in the calling process and is not limited.
CAN_LIMIT = hasattr(os, "fork")

# prctl option (linux/prctl.h): signal this process when its parent dies.
_PR_SET_PDEATHSIG = 1
#: Seconds past the limit at which an orphaned child ends itself.
_ALARM_SLACK_S = 5
#: Longest single wait on the pipe; an OS wait cannot take an arbitrary float.
_MAX_WAIT_S = 3600.0
#: A message on the pipe: its length, then that many bytes of pickle.
_HEADER = struct.Struct("!Q")
_READ_BYTES = 1 << 16

_R = TypeVar("_R")
#: What a bounded call is handed: each value it passes reaches ``on_note``.
Note = Callable[[Any], None]


class TimeLimitExceeded(Exception):
    """The call did not return within its limit; its process was killed."""


class _Sender:
    """The child's end of the pipe."""

    def __init__(self, sink: BinaryIO) -> None:
        self._sink = sink

    def send(self, value: Any) -> None:
        payload = pickle.dumps(value)
        unsent = memoryview(_HEADER.pack(len(payload)) + payload)
        while unsent:
            unsent = unsent[self._sink.write(unsent) :]


def call_with_time_limit(
    func: Callable[[Note], _R],
    limit_s: float,
    *,
    on_note: Note,
    fork_guard: Callable[[], contextlib.AbstractContextManager[Any]] = (
        contextlib.nullcontext
    ),
) -> _R:
    """``func(note)``'s result, or :class:`TimeLimitExceeded`.

    ``func`` runs in a forked child. Its return value and its exception come
    back pickled, and each ``note(value)`` it makes reaches ``on_note`` here
    while it still runs. The limit covers the delivery of the result too. A
    child that ends without an answer (killed by the host, or crashed) is a
    :class:`RuntimeError`. ``fork_guard`` is held around the fork alone, for a
    caller with threads to stop first.
    """
    if not CAN_LIMIT:
        return func(on_note)
    with _pipe() as (source, sink):
        parent = os.getpid()
        with fork_guard(), warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            _flush_std_streams()
            pid = os.fork()
            if pid == 0:
                try:
                    source.close()
                    _bind_to_parent(parent, limit_s)
                    _answer(func, _Sender(sink))
                finally:
                    os._exit(0)  # never resume or flush the caller's interpreter
            pidfd = _open_pidfd(pid)
        sink.close()  # so that the child's exit reads as end of file
        answer = None
        try:
            answer = _wait(source.fileno(), limit_s, on_note)
        finally:
            _end(pid, pidfd, answered=answer is not None)
            if pidfd is not None:
                os.close(pidfd)
    kind, value = answer
    if kind == "raise":
        raise value
    return value


@contextlib.contextmanager
def _pipe() -> Iterator[tuple[BinaryIO, BinaryIO]]:
    read_fd, write_fd = os.pipe()
    with open(read_fd, "rb", buffering=0) as source:
        with open(write_fd, "wb", buffering=0) as sink:
            yield source, sink


def _flush_std_streams() -> None:
    """Write out what the caller has buffered, so that the child does not
    inherit a copy of it and write it a second time."""
    for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        if stream is None:
            continue
        try:
            stream.flush()
        except BrokenPipeError:
            # Drain the pending bytes so the interpreter's exit flush succeeds.
            silence(stream)
        except (AttributeError, OSError, ValueError):
            pass


def _open_pidfd(pid: int) -> int | None:
    """A handle on the process ``pid`` names now, where the platform has one."""
    if not hasattr(os, "pidfd_open"):
        return None
    try:
        return os.pidfd_open(pid)
    except OSError:  # an old kernel, a sandbox, or the child is already gone
        return None


def _end(pid: int, pidfd: int | None, *, answered: bool) -> None:
    """Reap the worker, first killing it if it is still at work.

    One that answered is on its way out and is only waited for. A host that
    reaps ``SIGCHLD`` itself may already have let its pid go to another
    process, so no signal is sent for a worker that is gone, and one that is
    sent goes through ``pidfd``, which names this worker and no other.
    """
    try:
        if not answered:
            if os.waitpid(pid, os.WNOHANG)[0]:
                return  # already over, and reaped just now
            _kill(pid, pidfd)
        os.waitpid(pid, 0)
    except ChildProcessError:  # the host reaped it
        pass


def _kill(pid: int, pidfd: int | None) -> None:
    with contextlib.suppress(ProcessLookupError):
        if pidfd is None:
            os.kill(pid, signal.SIGKILL)
        else:
            signal.pidfd_send_signal(pidfd, signal.SIGKILL)


def _bind_to_parent(parent: int, limit_s: float) -> None:
    """Whatever ends the caller, a job ceiling's SIGKILL included, ends the
    child too: Linux signals it at once, and elsewhere SIGALRM's default
    action ends it shortly after the limit. Neither needs the interpreter, so
    both work inside a native call."""
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM):
        signal.signal(signum, signal.SIG_DFL)
    signal.alarm(min(math.ceil(limit_s) + _ALARM_SLACK_S, 2**31 - 1))
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    if os.getppid() != parent:  # it died before the binding took
        os._exit(1)


def _answer(func: Callable[[Note], Any], writer: _Sender) -> None:
    try:
        answer = ("return", func(lambda value: writer.send(("note", value))))
    except BaseException as exc:  # relayed to the parent
        answer = ("raise", _portable(exc))
    writer.send(answer)


def _portable(exc: BaseException) -> BaseException:
    """``exc``, or a stand-in naming it when it does not survive pickling."""
    try:
        pickle.loads(pickle.dumps(exc))  # noqa: S301 -- our own bytes
    except Exception:
        return RuntimeError(f"{type(exc).__name__}: {exc}")
    return exc


def _wait(fd: int, limit_s: float, on_note: Note) -> tuple[str, Any]:
    """The child's answer, ``("return", value)`` or ``("raise", exception)``,
    passing its notes on as they arrive.

    One deadline covers the whole delivery. The pipe is read only as far as it
    has bytes, so a message that stops half way cannot hold the read past the
    limit, and an answer that is complete only after it is not accepted.
    """
    deadline = time.monotonic() + limit_s
    received = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(fd, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeLimitExceeded
            if not selector.select(min(remaining, _MAX_WAIT_S)):
                continue
            chunk = os.read(fd, _READ_BYTES)
            if not chunk:
                return "raise", RuntimeError(
                    "the worker process ended without a result (killed by the "
                    "host, or crashed)"
                )
            received += chunk
            for kind, value in _messages(received):
                if kind == "note":
                    on_note(value)
                    continue
                if time.monotonic() >= deadline:
                    raise TimeLimitExceeded
                return kind, value


def _messages(received: bytearray) -> Iterator[tuple[str, Any]]:
    """Take each complete message off the front of ``received``."""
    while len(received) >= _HEADER.size:
        end = _HEADER.size + _HEADER.unpack_from(received)[0]
        if len(received) < end:
            return
        message = pickle.loads(received[_HEADER.size : end])  # noqa: S301 -- ours
        del received[:end]
        yield message
