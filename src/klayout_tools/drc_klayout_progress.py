"""Progress markers a native KLayout DRC deck prints on stdout (issue #12297).

A run that exceeds its time limit is killed, so it leaves no report to say how
far it got. A deck can announce the rule or section it is about to evaluate
with one stdout line::

    klt-drc-progress: <name>

and flush it (``$stdout.flush``): KLayout buffers ``puts``, and a killed
process loses whatever is still in the buffer. The timeout diagnostic names
the last marker reached (:func:`timeout_progress`). With no marker it names
nothing rather than guess.

The packaged ASAP7 deck prints these; any ``--deck-file`` deck may. They are
progress, not deck output, so :func:`strip_progress` keeps them out of the
report's ``deck_output``. The raw logs ``--keep-deck-artifacts`` retains are
untouched.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import TextIO

from .drc import DrcError
from .drc_klayout_artifacts import STDOUT

#: What starts a marker line.
PROGRESS_PREFIX = "klt-drc-progress: "

_MARKER_LINE_RE = re.compile(
    rf"^{re.escape(PROGRESS_PREFIX)}([^\r\n]*)(?:\r?\n|\Z)", re.MULTILINE
)


def strip_progress(stdout: str) -> str:
    """``stdout`` without its marker lines, every other line byte for byte."""
    return _MARKER_LINE_RE.sub("", stdout)


#: The longest piece of a retained log read at once. A longer line is no
#: marker, so no line has to fit in memory.
_SCAN_LIMIT = 64 * 1024


def last_progress(stdout: str) -> str | None:
    """The name on the last marker line of ``stdout``, or ``None``.

    Only a newline-terminated line counts: a kill can cut the final write
    short, and a truncated name could read as a different rule."""
    complete = stdout[: stdout.rfind("\n") + 1]
    names = [name.strip() for name in _MARKER_LINE_RE.findall(complete)]
    return next((name for name in reversed(names) if name), None)


def timeout_progress(
    exc: subprocess.TimeoutExpired, raw_log_dir: Path | None
) -> str | None:
    """The last marker a timed-out run reached, or ``None``.

    With ``raw_log_dir`` the deck wrote straight to a file there, which is
    scanned a line at a time: it can be larger than memory, and failing here
    would lose both the timeout and the retained logs. Otherwise the exception
    carries what was captured before the kill -- as ``bytes`` on POSIX, even
    for a text-mode run."""
    if raw_log_dir is None:
        captured = exc.stdout or ""
        if isinstance(captured, bytes):
            captured = captured.decode(errors="replace")
        return last_progress(captured)
    reached = None
    try:
        with (raw_log_dir / STDOUT).open(errors="replace", newline="\n") as log:
            for line in _lines(log):
                reached = last_progress(line) or reached
    except OSError:
        return None
    return reached


def _lines(log: TextIO) -> Iterator[str]:
    """``log``'s lines. A line longer than :data:`_SCAN_LIMIT` yields only its
    start, which has no newline and so is never read as a marker."""
    starts_line = True
    while piece := log.readline(_SCAN_LIMIT):
        if starts_line:
            yield piece
        starts_line = piece.endswith("\n")


class KlayoutDeckTimeout(DrcError):
    """A native deck run exceeded its time limit. When the deck had printed a
    marker, the message names it and ``details`` carries it as
    ``error.last_progress`` in the JSON envelope."""

    def __init__(self, message: str, reached: str | None) -> None:
        if reached is not None:
            message = f"{message}; last reached in the deck: {reached}"
        super().__init__(message)
        self.details = None if reached is None else {"last_progress": reached}
