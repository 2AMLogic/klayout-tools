"""Progress markers a native KLayout DRC deck prints on stdout (issue #12297),
and what a run shows from outside while it prints them (issue #12373).

A run that exceeds its time limit is killed, so it leaves no report to say how
far it got. A deck can announce the rule or section it is about to evaluate
with one stdout line::

    klt-drc-progress: <name>

and flush it (``$stdout.flush``): KLayout buffers ``puts``, and a killed
process loses whatever is still in the buffer. :class:`DeckWatch` follows the
deck's output as it is written, so the timeout diagnostic lists the markers
reached, when each one was seen, and the memory the process had used. With no
marker it names nothing rather than guess.

The packaged ASAP7 deck prints these; any ``--deck-file`` deck may. They are
progress, not deck output, so :func:`strip_progress` keeps them out of the
report's ``deck_output``. The raw logs ``--keep-deck-artifacts`` retains are
untouched.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from pathlib import Path
from threading import Event
from typing import IO, Any

from ._engine_proc import run_with_group_deadline
from .drc import DrcError

#: What starts a marker line.
PROGRESS_PREFIX = "klt-drc-progress: "

_MARKER_LINE_RE = re.compile(
    rf"^{re.escape(PROGRESS_PREFIX)}([^\r\n]*)(?:\r?\n|\Z)", re.MULTILINE
)
# Raw logs use the same marker syntax. Their line limit is in bytes.
_RAW_MARKER_RE = re.compile(_MARKER_LINE_RE.pattern.encode("ascii"), re.MULTILINE)


def strip_progress(stdout: str) -> str:
    """``stdout`` without its marker lines, every other line byte for byte."""
    return _MARKER_LINE_RE.sub("", stdout)


#: The longest piece of a deck's log read at once. A longer line is no marker,
#: so no line has to fit in memory.
_SCAN_LIMIT = 64 * 1024

#: The most markers kept, the latest ones: a deck may print one per tile.
MAX_MARKERS = 1000

#: Time between snapshots of a running deck's stdout.
_POLL_S = 0.1


def last_progress(stdout: str) -> str | None:
    """The name on the last marker line of ``stdout``, or ``None``.

    Only a newline-terminated line counts: a kill can cut the final write
    short, and a truncated name could read as a different rule."""
    complete = stdout[: stdout.rfind("\n") + 1]
    names = [name.strip() for name in _MARKER_LINE_RE.findall(complete)]
    return next((name for name in reversed(names) if name), None)


class DeckWatch:
    """The markers one deck run prints, each with the seconds since launch at
    which it was seen, and the peak memory of a run that was killed."""

    def __init__(self) -> None:
        self.markers: deque[tuple[str, float]] = deque(maxlen=MAX_MARKERS)
        #: Earlier markers dropped to hold :data:`MAX_MARKERS`.
        self.omitted = 0
        #: Set only when the time limit expires and it could be measured.
        self.peak_rss_bytes: int | None = None
        # None means the unfinished line already exceeds the marker length limit.
        self._partial: bytes | None = b""

    def run(
        self,
        cmd: list[str],
        *,
        stdout: IO[bytes],
        stderr: IO[bytes],
        log: Path,
        timeout_s: float,
    ) -> int:
        """Run ``cmd`` to its exit status, reading ``log`` (the file ``stdout``
        writes) as it grows.

        As :func:`subprocess.run` does, a process still running after
        ``timeout_s`` is killed and :class:`subprocess.TimeoutExpired` raised."""
        started = time.monotonic()
        stopped = Event()
        timed_out = False

        def sample_memory(pgid: int) -> None:
            self.peak_rss_bytes = _peak_rss_bytes(pgid)

        def follow() -> None:
            # A failed diagnostic read must still leave the deck's outcome intact.
            with suppress(OSError), log.open("rb") as tail:
                while not stopped.wait(_POLL_S):
                    self.read(tail, min(time.monotonic() - started, timeout_s))
                if timed_out:
                    # The group has been killed. Include lines flushed after
                    # the last poll, even on a timeout shorter than one poll.
                    self.read(tail, timeout_s)

        with ThreadPoolExecutor(max_workers=1) as pool:
            reader = pool.submit(follow)
            try:
                return run_with_group_deadline(
                    cmd,
                    stdout=stdout,
                    stderr=stderr,
                    deadline=started + timeout_s,
                    on_timeout=sample_memory,
                )
            except subprocess.TimeoutExpired:
                timed_out = True
                raise subprocess.TimeoutExpired(cmd, timeout_s) from None
            finally:
                stopped.set()
                reader.result()

    def read(self, tail: IO[bytes], elapsed_s: float) -> None:
        """Record lines present at this poll. Bytes written during the scan
        belong to a later timestamp."""
        remaining = os.fstat(tail.fileno()).st_size - tail.tell()
        while remaining > 0:
            chunk = tail.read(min(remaining, _SCAN_LIMIT))
            if not chunk:
                break
            remaining -= len(chunk)
            self._scan_chunk(chunk, elapsed_s)

    def _scan_chunk(self, chunk: bytes, elapsed_s: float) -> None:
        if self._partial is None:
            # Discard the rest of an oversized line, even across several polls.
            _, newline, chunk = chunk.partition(b"\n")
            if not newline:
                return
        else:
            chunk = self._partial + chunk

        end = chunk.rfind(b"\n") + 1
        partial = chunk[end:]
        self._partial = partial if len(partial) < _SCAN_LIMIT else None
        for marker in _RAW_MARKER_RE.finditer(chunk, 0, end):
            if marker.end() - marker.start() > _SCAN_LIMIT:
                continue
            name = marker[1].decode(errors="replace").strip()
            if name:
                self.omitted += len(self.markers) == MAX_MARKERS
                self.markers.append((name, elapsed_s))


_VM_HWM_RE = re.compile(r"^VmHWM:\s+(\d+) kB$", re.MULTILINE)


def _peak_rss_bytes(pgid: int) -> int | None:
    """Largest Linux VmHWM in the deck's group, including workers whose
    launcher has already exited. A group with no readable sample yields None."""
    peaks: list[int] = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if os.getpgid(int(proc.name)) != pgid:
                continue
            status = (proc / "status").read_text(errors="replace")
            if found := _VM_HWM_RE.search(status):
                peaks.append(int(found[1]) * 1024)
        except OSError:
            continue  # The process was reaped or its status is inaccessible.
    return max(peaks, default=None)


class KlayoutDeckTimeout(DrcError):
    """A native deck run exceeded its time limit. ``details`` carries what
    ``watch`` saw and the ``execution`` mode the deck stated, if any, into the
    JSON error envelope; the message names the mode and the last marker."""

    def __init__(
        self, message: str, watch: DeckWatch, execution: dict[str, Any]
    ) -> None:
        details = dict(execution)
        if execution:
            message = (
                f"{message}; execution mode: {execution['deck_execution']['mode']}"
            )
        if watch.markers:
            reached = watch.markers[-1][0]
            message = f"{message}; last reached in the deck: {reached}"
            details["last_progress"] = reached
            details["progress"] = [
                {"name": name, "elapsed_s": round(elapsed, 1)}
                for name, elapsed in watch.markers
            ]
        if watch.omitted:
            details["progress_omitted"] = watch.omitted
        if watch.peak_rss_bytes is not None:
            details["peak_rss_bytes"] = watch.peak_rss_bytes
        super().__init__(message)
        self.details = details or None
