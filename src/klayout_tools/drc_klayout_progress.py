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

import re
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import IO, Any

from .drc import DrcError

#: What starts a marker line.
PROGRESS_PREFIX = "klt-drc-progress: "

_MARKER_LINE_RE = re.compile(
    rf"^{re.escape(PROGRESS_PREFIX)}([^\r\n]*)(?:\r?\n|\Z)", re.MULTILINE
)


def strip_progress(stdout: str) -> str:
    """``stdout`` without its marker lines, every other line byte for byte."""
    return _MARKER_LINE_RE.sub("", stdout)


#: The longest piece of a deck's log read at once. A longer line is no marker,
#: so no line has to fit in memory.
_SCAN_LIMIT = 64 * 1024

#: The most markers kept, the latest ones: a deck may print one per tile.
MAX_MARKERS = 1000

#: How often a running deck's output is read, and so how late a marker's time
#: can be.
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
        self._partial = b""
        self._in_long_line = False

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
        with log.open("rb") as tail:
            started = time.monotonic()
            with subprocess.Popen(cmd, stdout=stdout, stderr=stderr) as process:
                try:
                    while True:
                        left = started + timeout_s - time.monotonic()
                        try:
                            return process.wait(max(0.0, min(_POLL_S, left)))
                        except subprocess.TimeoutExpired:
                            elapsed = time.monotonic() - started
                            self.read(tail, elapsed)
                            if elapsed >= timeout_s:
                                # Before the kill: a dead process has no memory.
                                self.peak_rss_bytes = _peak_rss_bytes(process.pid)
                                raise subprocess.TimeoutExpired(
                                    cmd, timeout_s
                                ) from None
                except BaseException:
                    process.kill()
                    raise

    def read(self, tail: IO[bytes], elapsed_s: float) -> None:
        """Record the marker lines completed in ``tail`` since the last read."""
        while piece := tail.readline(_SCAN_LIMIT):
            complete = piece.endswith(b"\n")
            if self._in_long_line:
                self._in_long_line = not complete
                continue
            line = self._partial + piece
            self._partial = b""
            if complete:
                name = last_progress(line.decode(errors="replace"))
                if name is not None:
                    self.omitted += len(self.markers) == MAX_MARKERS
                    self.markers.append((name, elapsed_s))
            elif len(line) >= _SCAN_LIMIT:
                self._in_long_line = True
            else:
                self._partial = line


_VM_HWM_RE = re.compile(r"^VmHWM:\s+(\d+) kB$", re.MULTILINE)


def _peak_rss_bytes(pid: int) -> int | None:
    """The peak resident set size of ``pid``, or of its largest descendant
    (``klayout`` may be a wrapper script), from Linux's ``/proc``. ``None``
    where that cannot be read."""
    peaks: list[int] = []
    pids = [pid]
    while pids:
        proc = Path("/proc") / str(pids.pop())
        try:
            status = (proc / "status").read_text(errors="replace")
            if found := _VM_HWM_RE.search(status):
                peaks.append(int(found[1]) * 1024)
            for children in proc.glob("task/*/children"):
                pids.extend(int(child) for child in children.read_text().split())
        except OSError:
            continue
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
