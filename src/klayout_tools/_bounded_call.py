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
import signal
import sys
import time
import warnings
from collections.abc import Callable
from multiprocessing.connection import Connection, Pipe
from typing import Any, TypeVar

#: Whether a limit can be enforced here. Without ``os.fork`` (Windows) the
#: call runs in the calling process and is not limited.
CAN_LIMIT = hasattr(os, "fork")

# prctl option (linux/prctl.h): signal this process when its parent dies.
_PR_SET_PDEATHSIG = 1
#: Seconds past the limit at which an orphaned child ends itself.
_ALARM_SLACK_S = 5
#: Longest single wait on the pipe; an OS wait cannot take an arbitrary float.
_MAX_WAIT_S = 3600.0

_R = TypeVar("_R")
#: What a bounded call is handed: each value it passes reaches ``on_note``.
Note = Callable[[Any], None]


class TimeLimitExceeded(Exception):
    """The call did not return within its limit; its process was killed."""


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
    while it still runs. A child that ends without an answer (killed by the
    host, or crashed) is a :class:`RuntimeError`. ``fork_guard`` is held
    around the fork alone, for a caller with threads to stop first.
    """
    if not CAN_LIMIT:
        return func(on_note)
    reader, writer = Pipe(duplex=False)
    with reader, writer:
        parent = os.getpid()
        with fork_guard(), warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
            if pid == 0:
                try:
                    reader.close()
                    _bind_to_parent(parent, limit_s)
                    _answer(func, writer)
                finally:
                    os._exit(0)  # never resume or flush the caller's interpreter
        writer.close()
        try:
            return _wait(reader, limit_s, on_note)
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            with contextlib.suppress(ChildProcessError):  # host may reap SIGCHLD
                os.waitpid(pid, 0)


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


def _answer(func: Callable[[Note], Any], writer: Connection) -> None:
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


def _wait(reader: Connection, limit_s: float, on_note: Note) -> Any:
    deadline = time.monotonic() + limit_s
    while True:
        remaining = deadline - time.monotonic()
        if not reader.poll(min(max(remaining, 0.0), _MAX_WAIT_S)):
            if time.monotonic() >= deadline:
                raise TimeLimitExceeded
            continue
        try:
            kind, value = reader.recv()
        except EOFError:
            raise RuntimeError(
                "the worker process ended without a result (killed by the host, "
                "or crashed)"
            ) from None
        if kind == "raise":
            raise value
        if kind == "return":
            return value
        on_note(value)
