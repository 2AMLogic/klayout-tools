"""Report a stage whose native call holds the interpreter lock (issue #11647).

The child writes every heartbeat while it runs: when the parent's heartbeat
thread asks for one, or by itself once the parent has been silent too long.
With two writers, a line the thread had sampled could wait for the interpreter
lock while the child reported later items, then land after them with an older
count (issue #12521).

The parent announces stage changes on a nonblocking pipe. The child only
takes the output lock when a heartbeat is due, then checks the pipe again
before writing. A narrated stage change publishes the new stage and waits only
for a write already in flight. A child asleep in poll, or descheduled between
beats, never has to run for a stage to finish.

What a line says -- the stage, its count (issue #10075) and what it is working
on (issue #11175) -- changes per item of a loop, so it goes through shared
memory instead: an update costs no system call and the child reads only the
latest value, when it writes a line. It is one value, so a line never pairs an
item with the count from before it (issue #12521).
"""

from __future__ import annotations

import io
import json
import marshal
import math
import mmap
import multiprocessing
import os
import select
import signal
import stat
import time
import warnings
from contextlib import suppress
from typing import Any

from ._broken_pipe import silence

MIN_STALL_S = 1.0
# Even a fork in the host that inherits the writer must not hide parent death.
_PARENT_CHECK_S = 1.0
# Only an in-flight output write can hold the lock. Retire a stuck writer.
_WRITE_TIMEOUT_S = 0.25
# Characters of the stage detail the child gets; a longer one is cut.
_DETAIL_CHARS = 4096
# Room for one published state: that detail at four bytes a character, and the
# stage, phase and unit names.
_SLOT_BYTES = 32768


def fork_stall(timer: Any, interval_s: float) -> Stall | None:
    """Start a fallback heartbeat when the platform and progress stream allow."""
    if not hasattr(os, "fork"):
        return None
    try:
        if not _shareable(timer._stream):
            return None
        writing = multiprocessing.get_context("fork").Lock()
        state = _State()
        if not state.write(timer._current, timer._detail):
            return None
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
            # Text the parent still buffers is the parent's to write: drop
            # this copy of it. Only the child's descriptor is redirected.
            silence(timer._stream, restore=True)
            _run(timer, reader, writing, state, interval_s, parent)
        finally:
            os._exit(0)
    os.close(reader)
    return Stall(pid, writer, writing, state)


def _shareable(stream: Any) -> bool:
    """Whether two processes can each write whole lines through ``stream``.

    Only when a line goes to the descriptor as it is: a compressor, a
    byte-order mark or a wrapper keeps state that the two would not share. The
    heartbeat thread writes alone to any other stream.

    The parent must not hold back earlier lines either, which the child's would
    overtake. stderr holds back an unfinished line at most. A file is flushed
    here. A pipe or a terminal is not: that could wait for its reader.
    """
    kind = type(stream)
    if not (
        isinstance(stream, io.TextIOWrapper)
        and kind.write is io.TextIOWrapper.write
        and kind.flush is io.TextIOWrapper.flush
    ):
        return False
    binary = stream.buffer
    raw = binary.raw if type(binary) is io.BufferedWriter else binary
    if type(raw) is not io.FileIO or "".encode(stream.encoding):
        return False
    if stat.S_ISREG(os.fstat(raw.fileno()).st_mode):
        stream.flush()
        return True
    return stream.line_buffering or stream.write_through


class _State:
    """The open stage and its detail, in memory the parent and the forked
    child share.

    Two slots and the number of the last write, whose parity says which slot
    it filled. The parent fills the other slot, then moves the number on; the
    child keeps what it read only if the number stood still meanwhile. So no
    line mixes two writes, and neither process ever waits for the other: a
    parent that is descheduled halfway through a write leaves the one before
    it in place.
    """

    def __init__(self) -> None:
        self._map = mmap.mmap(-1, 8 + 2 * _SLOT_BYTES)
        self._writes = 0

    def write(self, current: Any, detail: str | None) -> bool:
        """Whether the state could be published. On failure the old one remains."""
        text = None if detail is None else detail[:_DETAIL_CHARS]
        # Both ends are one interpreter, so `marshal` is safe, and it is cheap
        # enough to run for every item of a loop.
        try:
            data = marshal.dumps((current, text))
        except ValueError:
            # Even a valid stage, phase or unit can be a str subclass.
            return False
        if len(data) > _SLOT_BYTES - 4:
            return False
        self._writes += 1
        start = 8 + self._writes % 2 * _SLOT_BYTES
        self._map[start : start + 4 + len(data)] = (
            len(data).to_bytes(4, "little") + data
        )
        self._map[:8] = self._writes.to_bytes(8, "little")
        return True

    def read(self) -> tuple[Any, str | None]:
        while True:
            writes = self._map[:8]
            start = 8 + writes[0] % 2 * _SLOT_BYTES
            size = int.from_bytes(self._map[start : start + 4], "little")
            data = self._map[start + 4 : start + 4 + size]
            if self._map[:8] == writes:
                return marshal.loads(data)


class _Beat:
    """When the child may next emit, and the line it then writes."""

    def __init__(self, timer: Any, state: _State, interval_s: float) -> None:
        self.timer = timer
        self.state = state
        self.interval_s = interval_s
        self.stall_s = max(3 * interval_s, MIN_STALL_S)
        self.open = timer._current is not None
        self.asked = False
        self.due = math.inf

    def update(self, message: dict[str, Any]) -> None:
        # A narrated stage change writes lines of its own, so it replaces a
        # heartbeat asked for just before it. Without them that one still goes
        # out: stages changing quickly must not read as silence.
        kept = self.asked and "open" in message and not self.timer._narrate_stages
        self.open = message.get("open", self.open)
        self.asked = self.open and (kept or "beat" in message)
        # Anything else from the parent restarts the silence.
        wait = 0.0 if self.asked else self.stall_s
        self.due = time.monotonic() + wait if self.open else math.inf

    def emit(self) -> None:
        self.timer._current, self.timer._detail = self.state.read()
        line = self.timer._heartbeat_line()
        if line is not None:
            self.timer._emit(line)
        # A thread that asked will ask again, unless it stalls.
        wait = self.stall_s if self.asked else self.interval_s
        self.asked = False
        self.due = time.monotonic() + wait


def _run(
    timer: Any,
    reader: int,
    writing: Any,
    state: _State,
    interval_s: float,
    parent: int,
) -> None:
    beat = _Beat(timer, state, interval_s)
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

    def __init__(self, pid: int, writer: int, writing: Any, state: _State) -> None:
        self._pid = pid
        self._writer = writer
        self._writing = writing
        self._state = state
        self.set_state = state.write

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
