"""A heartbeat that survives a native call holding the interpreter lock
(issue #11647).

:class:`~klayout_tools.extract_progress.StageTimer` reports a long stage
from a thread of the process doing the work. That thread needs the
interpreter lock to run, and KLayout holds it for the whole of some calls:
``NetlistComparer.compare()`` and ``Netlist.combine_devices()`` never let go
(measured on KLayout 0.30.14), and a stretch of the extraction's
``device_extraction`` stage does not either. For as long as such a call runs
the thread prints nothing, so a six-hour compare and a hang look the same.

When the timer's stream is a descriptor (``stderr`` as a ``klt`` process has
it; a test's in-memory stream keeps the thread alone), :func:`fork_stall`
starts a child process that writes the same ``still running`` line from a
copy of the timer once nothing has been reported for a stage for
:data:`MIN_STALL_S` or three intervals, whichever is longer, and then once
per interval until something is. The parent tells it, over a pipe, whenever
the stage changes or a line was written for the timer -- by the thread, or
by a block that reports for itself under
:meth:`~klayout_tools.extract_progress.StageTimer.heartbeat_paused` -- and
the child beats only while that stays silent.

A stage's ``finished`` line is written once the child has acknowledged the
stage's close, so no line of the child's lands after it, and the child never
waits for a reader: it writes through the timer's own :meth:`_emit`.

The child is killed and reaped when the timer closes. It stops by itself
when its parent is gone (the pipe's write end closes, or its parent ID
changes), and it is in the parent's process group, so a group kill takes it.
"""

from __future__ import annotations

import json
import os
import select
import signal
import time
import warnings
from typing import Any

#: Silence shorter than this never counts as a stall, whatever the interval:
#: a timer beating every few milliseconds in a test is late by more than that
#: on a loaded host without its thread being held.
MIN_STALL_S = 1.0

#: How long a stage's close waits for the child's acknowledgement.
ACK_TIMEOUT_S = 0.25


def _descriptor_of(stream: Any) -> int | None:
    try:
        return stream.fileno()
    except (AttributeError, OSError, ValueError):
        return None


def fork_stall(timer: Any, interval_s: float) -> Stall | None:
    """The forked heartbeat for ``timer``, or ``None`` where it cannot run:
    no ``fork`` on this platform, or a stream without a descriptor."""
    if not hasattr(os, "fork") or _descriptor_of(timer._stream) is None:
        return None
    parent_read, child_write = os.pipe()
    child_read, parent_write = os.pipe()
    with warnings.catch_warnings():
        # Another thread of this process is nothing the child touches: it
        # polls, reads its pipe and writes one line at a time.
        warnings.simplefilter("ignore", DeprecationWarning)
        pid = os.fork()
    if pid == 0:
        os.close(parent_write)
        os.close(parent_read)
        try:
            _run(timer, child_read, child_write, interval_s)
        finally:
            os._exit(0)  # never resume or flush the parent's interpreter
    os.close(child_read)
    os.close(child_write)
    for fd in (parent_read, parent_write):
        os.set_blocking(fd, False)
    return Stall(pid, parent_read, parent_write)


class _Beat:
    """The child's state: the open stage, when anything last reported for it,
    and whether the child has taken the reporting over."""

    def __init__(self, timer: Any, interval_s: float) -> None:
        self._timer = timer
        self._interval_s = interval_s
        self._stall_s = max(3 * interval_s, MIN_STALL_S)
        self._current: Any = None
        self._reported = 0.0
        self._child_beat = 0.0
        self._starved = False
        self._pending = b""

    def wait(self, poller: select.poll, reader: int, writer: int) -> bool:
        """Handle messages until a line is due; ``False`` once the parent is
        gone (its end of the pipe closed)."""
        while True:
            now = time.monotonic()
            if self._current is None:
                wait = None
            elif self._starved:
                wait = max(self._child_beat + self._interval_s - now, 0.0)
            else:
                wait = max(self._reported + self._stall_s - now, 0.0)
            if wait is not None and wait <= 0:
                return True
            if not poller.poll(None if wait is None else int(wait * 1000)):
                continue
            try:
                chunk = os.read(reader, 65536)
            except OSError:
                return False
            if not chunk:
                return False
            self._pending += chunk
            while b"\n" in self._pending:
                line, self._pending = self._pending.split(b"\n", 1)
                self._handle(json.loads(line), writer)

    def _handle(self, message: dict[str, Any], writer: int) -> None:
        if message.get("ack"):
            os.write(writer, f"{message['seq']}\n".encode())
        if "current" in message:
            self._current = _tuple(message["current"])
            self._reported = time.monotonic()
            self._starved = False
        elif "count" in message:
            if self._current is not None:
                self._current = (
                    self._current[0],
                    self._current[1],
                    _count(message["count"]),
                )
        elif message.get("reported"):
            self._reported = time.monotonic()
            self._starved = False

    def beat(self) -> None:
        """Write the open stage's line and take the reporting over."""
        self._timer._current = self._current
        line = self._timer._heartbeat_line()
        if line is not None:
            self._timer._emit(line)
        self._starved = True
        self._child_beat = time.monotonic()


def _run(timer: Any, reader: int, writer: int, interval_s: float) -> None:
    """The child: beat while a stage is open and nobody reports for it."""
    parent = os.getppid()
    beat = _Beat(timer, interval_s)
    poller = select.poll()
    poller.register(reader, select.POLLIN | select.POLLHUP)
    while beat.wait(poller, reader, writer):
        if os.getppid() != parent:
            return
        beat.beat()


def _count(count: Any) -> tuple[int, int, str] | None:
    return None if count is None else (count[0], count[1], count[2])


def _tuple(current: Any) -> tuple[str, float, tuple[int, int, str] | None] | None:
    if current is None:
        return None
    name, started, count = current
    return (name, started, _count(count))


class Stall:
    """The parent's end: publishes to the child and reads its acknowledgements."""

    def __init__(self, pid: int, reader: int, writer: int) -> None:
        self._pid: int | None = pid
        self._reader = reader
        self._writer = writer
        self._seq = 0

    def send(self, message: dict[str, Any]) -> int:
        """Write ``message`` with the next sequence number; a pipe the child
        is not reading is dropped into silently, never waited for."""
        self._seq += 1
        try:
            os.write(
                self._writer, json.dumps(message | {"seq": self._seq}).encode() + b"\n"
            )
        except OSError:
            pass
        return self._seq

    def acknowledged(self, seq: int) -> bool:
        """Whether the child has handled ``seq`` within :data:`ACK_TIMEOUT_S`."""
        poller = select.poll()
        poller.register(self._reader, select.POLLIN)
        deadline = time.monotonic() + ACK_TIMEOUT_S
        seen = b""
        while time.monotonic() < deadline:
            if not poller.poll(max(int((deadline - time.monotonic()) * 1000), 0)):
                break
            try:
                chunk = os.read(self._reader, 4096)
            except (BlockingIOError, OSError):
                break
            if not chunk:
                break
            seen += chunk
            if str(seq).encode() in seen.split():
                return True
        return False

    def stop(self) -> None:
        """Kill and reap the child; the heartbeat's lines end with it."""
        pid, self._pid = self._pid, None
        for fd in (self._reader, self._writer):
            try:
                os.close(fd)
            except OSError:
                pass
        if pid is None:
            return
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass  # a host may reap SIGCHLD itself
