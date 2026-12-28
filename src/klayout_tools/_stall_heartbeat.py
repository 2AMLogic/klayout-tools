"""Report a stage whose native call holds the interpreter lock (issue #11647).

The parent publishes stage changes on a nonblocking pipe. The child only
takes the output lock when a heartbeat is due, then checks the pipe again
before writing. A narrated close publishes the new stage and waits only for
a write already in flight. A child asleep in poll, or descheduled between
beats, never has to run for a stage to finish.
"""

from __future__ import annotations

import json
import math
import multiprocessing
import os
import select
import signal
import time
import warnings
from contextlib import suppress
from typing import Any

MIN_STALL_S = 1.0
# Even a fork in the host that inherits the writer must not hide parent death.
_PARENT_CHECK_S = 1.0
# Only an in-flight output write can hold the lock. Retire a stuck writer.
_WRITE_TIMEOUT_S = 0.25


def fork_stall(timer: Any, interval_s: float) -> Stall | None:
    """Start a fallback heartbeat when the platform and progress stream allow."""
    if not hasattr(os, "fork"):
        return None
    try:
        os.fstat(timer._stream.fileno())
        writing = multiprocessing.get_context("fork").Lock()
        reader, writer = os.pipe()
    except (AttributeError, OSError, TypeError, ValueError):
        return None

    parent = os.getpid()
    try:
        os.set_blocking(writer, False)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid = os.fork()
    except OSError:
        os.close(reader)
        os.close(writer)
        return None

    if pid == 0:
        try:
            os.close(writer)
            _run(timer, reader, writing, interval_s, parent)
        finally:
            os._exit(0)
    os.close(reader)
    return Stall(pid, writer, writing)


class _Beat:
    """The child's copy of the stage and the earliest time it may emit."""

    def __init__(self, timer: Any, interval_s: float) -> None:
        self.timer = timer
        self.interval_s = interval_s
        self.stall_s = max(3 * interval_s, MIN_STALL_S)
        self.due = math.inf

    def update(self, message: dict[str, Any]) -> None:
        if "current" in message:
            self.timer._current = message["current"]
        elif "count" in message:
            if self.timer._current is not None:
                name, started, _ = self.timer._current
                self.timer._current = (name, started, message["count"])
            return
        # A stage change or a heartbeat from the parent resets the silence.
        self.due = (
            math.inf if self.timer._current is None else time.monotonic() + self.stall_s
        )

    def emit(self) -> None:
        line = self.timer._heartbeat_line()
        if line is not None:
            self.timer._emit(line)
        self.due = time.monotonic() + self.interval_s


def _run(timer: Any, reader: int, writing: Any, interval_s: float, parent: int) -> None:
    beat = _Beat(timer, interval_s)
    poller = select.poll()
    poller.register(reader, select.POLLIN)
    pending = b""
    while os.getppid() == parent:
        wait = min(beat.due - time.monotonic(), _PARENT_CHECK_S)
        if poller.poll(max(0, math.ceil(wait * 1000))):
            chunk = os.read(reader, 65536)
            if not chunk:
                return
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                beat.update(json.loads(line))
        elif time.monotonic() >= beat.due and writing.acquire(timeout=_PARENT_CHECK_S):
            try:
                # A transition queued before this check wins. A later close
                # sees the lock held until the old stage's line is written.
                if not poller.poll(0) and os.getppid() == parent:
                    beat.emit()
            finally:
                writing.release()


class Stall:
    """Parent endpoint. Only a heartbeat already writing can delay a close."""

    def __init__(self, pid: int, writer: int, writing: Any) -> None:
        self._pid = pid
        self._writer = writer
        self._writing = writing

    def send(self, message: dict[str, Any], *, closing: bool = False) -> bool:
        """False if the child must be retired before it can print stale state."""
        data = json.dumps(message).encode() + b"\n"
        try:
            # One atomic, nonblocking write even when two reporters publish.
            if len(data) > select.PIPE_BUF or os.write(self._writer, data) != len(data):
                return False
        except OSError:
            return False
        if closing:
            if not self._writing.acquire(timeout=_WRITE_TIMEOUT_S):
                return False
            self._writing.release()
        return True

    def stop(self) -> None:
        """Stop and reap this timer's child even if it is no longer polling."""
        os.close(self._writer)
        # Check ownership before signalling: a host can reap SIGCHLD itself.
        with suppress(ChildProcessError):
            if os.waitpid(self._pid, os.WNOHANG) == (0, 0):
                with suppress(ProcessLookupError):
                    os.kill(self._pid, signal.SIGKILL)
                os.waitpid(self._pid, 0)
