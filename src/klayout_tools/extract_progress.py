"""Per-stage wall-clock timing and stderr progress for ``klt extract`` (issue #3181).

A large routed block can spend tens of minutes in ``klt extract`` with no
output, which a caller cannot tell from a hang. :class:`StageTimer` records
monotonic wall seconds per named stage (the additive ``timing`` object on the
response envelope) and, when enabled, writes stage start/finish lines plus a
periodic heartbeat to **stderr** -- stdout stays the pure envelope.

``run_extract`` is wrapped by
:func:`~klayout_tools.extract_progress_wrapper._timed`, which installs a timer
with :func:`active_timer`; code deeper in the call stack opens stages through
:func:`stage`, or through :func:`advance` for a phase of a function too long
to wrap in a ``with`` block. Either is a no-op when no timer is installed, so
library callers that never ask for timing pay nothing. A loop inside a stage
reports its position with :func:`stage_count`, which the heartbeat and the
narrated ``finished`` line carry (issue #10075). :func:`stage_detail` names
what the stage is working on, on the heartbeat line alone (issue #11175), and
:func:`~klayout_tools.extract_progress_wrapper.nested_heartbeat` turns that
heartbeat on for a verb that runs ``run_extract`` itself.
A nested timer can return its stage timings with :meth:`StageTimer.credit`
(issue #11432).

The heartbeat thread needs the interpreter lock, which KLayout holds for the
whole of some calls, so on a descriptor stream a forked child writes the
same line once the thread has been silent for a stage too long (issue
#11647; :mod:`klayout_tools._stall_heartbeat`).
"""

from __future__ import annotations

import contextlib
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any, TextIO

from ._broken_pipe import accepts_line, print_best_effort
from ._stall_heartbeat import Stall, fork_stall

# Seconds between "still running" lines while one stage is open.
HEARTBEAT_INTERVAL_S = 30.0

_active: ContextVar[StageTimer | None] = ContextVar("klt_extract_timer", default=None)
#: Called with the stage now open, or ``None``, whenever a timer's open stage
#: changes: for a process that supervises this one (issue #12536).
stage_observer: ContextVar[Callable[[_Stage | None], None] | None] = ContextVar(
    "klt_stage_observer", default=None
)

# Publish the stage name, start and count as one immutable snapshot so the
# heartbeat can read them together while the extraction thread advances.
_Count = tuple[int, int, str]
# Name, start, count, and the phase that count belongs to (issue #12168).
_Stage = tuple[str, float, _Count | None, str | None]
# Opening a stage saves the enclosing snapshot and its accumulated child time.
_Saved = tuple[_Stage | None, float]


class StageTimer:
    """Accumulates per-stage wall seconds; optionally narrates to a stream."""

    def __init__(
        self,
        *,
        progress: bool | str = False,
        stream: TextIO | None = None,
        heartbeat_s: float = HEARTBEAT_INTERVAL_S,
        label: str = "klt extract",
    ) -> None:
        # `True`: stage start/finish lines plus heartbeat. `"heartbeat"`: the
        # heartbeat only, so a short run (and any stderr error envelope that
        # follows it) stays byte-clean while a long one still shows life.
        self._progress = bool(progress)
        self._narrate_stages = progress is True
        self._stream = stream if stream is not None else sys.stderr
        self._heartbeat_s = heartbeat_s
        # Prefix of every line: the verb whose timer this is (issue #10074).
        self._label = label
        self._t0 = time.monotonic()
        self._stages: dict[str, float] = {}
        #: ``<stage name>`` -> the ``timing`` object of another timer whose
        #: seconds were :meth:`credit`ed to that stage (issue #11432).
        self.credited: dict[str, dict[str, Any]] = {}
        self._current: _Stage | None = None
        # Wall seconds already credited to stages nested inside the open one;
        # subtracted on close so a parent reports exclusive time (issue #5716).
        self._child_seconds = 0.0
        self._cursor: _Saved | None = None
        # What the open stage is working on; heartbeat lines only (#11175).
        self._detail: str | None = None
        # Orders the heartbeat's read against a stage opening or closing. In
        # narrated mode the heartbeat also writes under it, so no line is
        # printed about a stage after its own `finished` line (or before its
        # `started` line); heartbeat-only mode never writes under it.
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # Open `heartbeat_paused` blocks: the heartbeat thread is stopped for
        # the outermost one and restarted when it exits, unless closed since.
        self._pauses = 0
        self._closed = False
        # Issue #11647: the forked heartbeat for a stage whose native call
        # holds the interpreter lock, `None` without a descriptor stream.
        self._stall_lock = threading.Lock()
        self._stall: Stall | None = None
        self._count_published = 0.0

    def _emit(self, message: str) -> None:
        # Progress must never change a run's outcome: a line that a full,
        # unread stderr cannot take now is skipped, not waited for (issue
        # #10747), and a closed or broken stderr never fails the run.
        if self._progress and accepts_line(self._stream):
            print_best_effort(f"{self._label}: {message}", self._stream)

    def _elapsed(self) -> float:
        return time.monotonic() - self._t0

    @staticmethod
    def _count_suffix(count: _Count | None, phase: str | None = None) -> str:
        suffix = "" if phase is None else f" -- phase {phase}"
        if count is None:
            return suffix
        done, total, unit = count
        return f"{suffix} -- {done}/{total} {unit}"

    def _heartbeat_line(self) -> str | None:
        """The ``still running`` line for the open stage, or None if none is open.

        Name, start and count come from one snapshot. Call with ``self._lock``
        held, so the stage cannot change between the read and the clock.
        """
        current = self._current
        if current is None:
            return None
        name, started, count, phase = current
        now = time.monotonic()
        detail = self._detail
        return (
            f"{name} still running "
            f"({now - started:.0f}s in stage, "
            f"{now - self._t0:.0f}s total){self._count_suffix(count, phase)}"
            f"{'' if detail is None else f' -- {detail}'}"
        )

    def _heartbeat(self, stop: threading.Event) -> None:
        while not stop.wait(self._heartbeat_s):
            with self._lock:
                line = self._heartbeat_line()
                if line is not None and self._narrate_stages:
                    # Narrated: the extraction thread writes this stage's
                    # `started` and `finished` lines to the same stream, so a
                    # line sampled from the stage is written before the stage
                    # can finish or be replaced. It then never lands after
                    # `finished`, and a count never goes backwards. The
                    # extraction thread writes to the same stderr itself, so
                    # this adds no new way to stall it.
                    self._emit(line)
                    line = None
            if line is not None:
                # Heartbeat-only: this thread is the sole writer, so its lines
                # stay in sample order without the lock. Written after the
                # release, so a stderr that still blocks (one `accepts_line`
                # cannot ask) stalls only this thread and never a stage
                # transition in the extraction thread.
                self._emit(line)
            self.note_reported()

    @contextlib.contextmanager
    def heartbeat_paused(self) -> Iterator[None]:
        """Stop the heartbeat for a block that reports its own.

        The open stage stays open and timed; only its ``still running`` lines
        stop, so a caller that writes a periodic line of its own for the block
        does not get a second one for the same interval (issue #10074). The
        heartbeat thread itself is stopped, so a block that forks does so
        without it, and is started again when the block exits: the next line
        comes a full interval later, never right behind the caller's last.
        Blocks nest: the heartbeat resumes when the outermost one exits.

        The block's own lines count through :meth:`note_reported`; the forked
        heartbeat (issue #11647) writes for a block that goes silent too.
        """
        self._pauses += 1
        resume = self._pauses == 1 and self._halt()
        try:
            yield
        finally:
            self._pauses -= 1
            if resume and not self._closed:
                self.start()

    def start(self) -> None:
        self._closed = False
        if self._progress and self._stall is None:
            self._stall = fork_stall(self, self._heartbeat_s)
        if self._progress and self._thread is None:
            # A fresh event per thread, so one that `_halt` could not join in
            # time still ends on its own and never beats alongside this one.
            self._stop = threading.Event()
            self._thread = threading.Thread(
                target=self._heartbeat,
                args=(self._stop,),
                name="klt-extract-heartbeat",
                daemon=True,
            )
            self._thread.start()

    def _halt(self) -> bool:
        """Stop the heartbeat thread; whether there was one to stop."""
        self._stop.set()
        if self._thread is None:
            return False
        self._thread.join(timeout=1.0)
        self._thread = None
        return True

    def close(self) -> None:
        self._closed = True
        self._halt()
        if self._cursor is not None:
            self._close(self._cursor)
            self._cursor = None
        with self._stall_lock:
            if self._stall is not None:
                self._stall.stop()
                self._stall = None

    def _publish(self, message: dict[str, Any], *, closing: bool = False) -> None:
        # The compare reporter may be on a different thread. Serialize pipe
        # writes with retirement without taking the stage/output lock.
        with self._stall_lock:
            if self._stall is not None and not self._stall.send(
                message, closing=closing
            ):
                self._stall.stop()
                self._stall = None
        if "current" in message and (observe := stage_observer.get()) is not None:
            observe(message["current"])

    def note_reported(self) -> None:
        """Restart the fallback heartbeat's silence interval."""
        if self._stall is not None:
            self._publish({"reported": True})

    def _open(self, name: str, note: str | None, count: _Count | None) -> _Saved:
        with self._lock:
            saved = (self._current, self._child_seconds)
            self._current = (name, time.monotonic(), count, None)
            self._child_seconds = 0.0
            if self._narrate_stages:
                suffix = f" -- {note}" if note else ""
                self._emit(f"{name} started ({self._elapsed():.0f}s total){suffix}")
            self._publish({"current": self._current})
        return saved

    def _close(self, saved: _Saved) -> None:
        previous, previous_child = saved
        with self._lock:
            assert self._current is not None
            name, started, count, phase = self._current
            took = time.monotonic() - started
            # Exclusive time: a nested stage's seconds belong to the nested
            # stage alone, so sum(stages) never exceeds the wall total.
            exclusive = max(took - self._child_seconds, 0.0)
            self._stages[name] = self._stages.get(name, 0.0) + exclusive
            self._current = previous
            self._child_seconds = previous_child + took
            self._publish({"current": self._current}, closing=self._narrate_stages)
            if self._narrate_stages:
                self._emit(
                    f"{name} finished in {took:.1f}s ({self._elapsed():.0f}s total)"
                    f"{self._count_suffix(count if phase is None else None)}"
                )

    @contextlib.contextmanager
    def stage(
        self, name: str, *, note: str | None = None, count: _Count | None = None
    ) -> Iterator[None]:
        """Open a nested stage, optionally with an initial progress count."""
        # Each context owns its own cursor. An advance inside this context
        # cannot close an enclosing advanced stage, even with the same name.
        cursor_at_entry = self._cursor
        self._cursor = None
        saved = self._open(name, note, count)
        try:
            yield
        finally:
            if self._cursor is not None:
                self._close(self._cursor)
            self._cursor = cursor_at_entry
            self._close(saved)

    def advance(self, name: str, *, note: str | None = None) -> None:
        """Make ``name`` the current stage without a ``with`` block.

        The stage an earlier :meth:`advance` opened in this context closes
        first. The new stage then runs until the next
        :meth:`advance` or, failing that, until the ``stage()`` block it was
        opened inside exits, which closes it; :meth:`close` closes one left
        open at the top level. Timed like any nested stage (issue #10075).
        """
        if self._cursor is not None:
            self._close(self._cursor)
        self._cursor = self._open(name, note, None)

    def stage_count(self, done: int, total: int, *, unit: str) -> None:
        """Record ``done`` of ``total`` ``unit`` for the open stage.

        The stage's next heartbeat line and its narrated ``finished`` line end
        with ``-- done/total unit``. Prints nothing itself, so a loop can call
        it once per item without a line per item (issue #10075). In a stage
        with a :meth:`stage_phase` the count is the phase's: heartbeats only.
        """
        if self._current is not None:
            name, started, _, phase = self._current
            self._current = (name, started, (done, total, unit), phase)
            # The forked heartbeat reads the count at its next line, so a
            # loop's per-item calls reach it a few times a second at most.
            if self._stall is None:
                return
            now = time.monotonic()
            if now - self._count_published >= 0.25:
                self._count_published = now
                self._publish({"count": self._current[2], "phase": phase})

    def stage_phase(self, phase: str) -> None:
        """Name the part of the open stage now running (issue #12168).

        Drops the count, so one phase's fraction never reads as a later one's.
        """
        if self._current is not None:
            name, started = self._current[:2]
            self._current = (name, started, None, phase)
            self._publish({"count": None, "phase": phase})

    def stage_took(self, seconds: float) -> None:
        """Have the open stage report ``seconds`` when it closes, for work
        another process timed and this one only watched (issue #11743)."""
        if self._current is not None:
            name, _, count, phase = self._current
            self._current = (name, time.monotonic() - seconds, count, phase)

    def note(self, note: str) -> None:
        """Print one line ``<stage> <note>`` about the open stage.

        Written under the lock, so it lands after the stage's ``started``
        line and before its ``finished`` one, never beside a heartbeat.
        Nothing when no stage is open or narration is off (issue #11644).
        """
        with self._lock:
            if self._current is not None and self._narrate_stages:
                self._emit(f"{self._current[0]} {note}")

    def stage_detail(self, detail: str | None) -> None:
        """Say what the open stage is working on; ``None`` clears it.

        Only the heartbeat line carries it, so a run too short for one, and a
        narrated ``finished`` line, read as before. Prints nothing itself.
        """
        self._detail = detail
        # The forked heartbeat reads this at its next line. No pipe write: a
        # loop over many small nets must not fill the pipe and retire it.
        if self._stall is not None:
            self._stall.set_detail(detail)

    def credit(self, name: str, seconds: float, report: dict[str, Any]) -> None:
        """Count ``seconds`` another timer measured as stage ``name`` (#11432).

        That timer ran inside this one's run on its own stage clock, so no
        stage of this timer saw the time and it would read as
        ``unattributed_seconds``. ``report`` is that timer's :meth:`report`,
        kept under :attr:`credited` for the caller to publish beside this
        timer's own stages. A stage of this timer that is open excludes the
        credit, as it excludes a nested stage.
        """
        with self._lock:
            self._stages[name] = self._stages.get(name, 0.0) + seconds
            self._child_seconds += seconds
            self.credited[name] = report

    def report(self, *, stages_only: bool = False) -> dict[str, Any]:
        """The envelope's ``timing`` object.

        ``stages`` is per-stage wall seconds -- *exclusive* of any stage nested
        inside it, so ``sum(stages) + unattributed_seconds == total_seconds``
        under nesting -- ``total_seconds`` the whole run, and
        ``unattributed_seconds`` the remainder no named stage covers (report
        assembly and the like) so the three always reconcile.
        """
        # An inline extraction is enclosed by a single root stage. Its
        # exclusive seconds and those of its descendants partition exactly
        # the interval narrated for that stage, excluding timer setup/cleanup.
        staged = sum(self._stages.values())
        total = staged if stages_only else self._elapsed()
        return {
            "stages": {name: round(sec, 3) for name, sec in self._stages.items()},
            "total_seconds": round(total, 3),
            "unattributed_seconds": round(max(total - staged, 0.0), 3),
        }


@contextlib.contextmanager
def active_timer(timer: StageTimer) -> Iterator[StageTimer]:
    """Install ``timer`` in the calling context for the duration of the block."""
    token = _active.set(timer)
    try:
        timer.start()
        try:
            yield timer
        finally:
            timer.close()
    finally:
        _active.reset(token)


def current_timer() -> StageTimer | None:
    """The active timer, or ``None``: for a caller about to run a second timer
    inside its run and credit that timer's seconds back (issue #11432)."""
    return _active.get()


@contextlib.contextmanager
def stage(
    name: str, *, note: str | None = None, count: _Count | None = None
) -> Iterator[None]:
    """Open stage ``name`` on the active timer; a no-op without one.

    ``note`` is appended to the narrated ``started`` line only (issue #8469):
    for a stage that holds the interpreter lock until it returns, so the
    heartbeat thread cannot print meanwhile, it tells the caller the silence
    is expected rather than a hang. Silent in ``"heartbeat"`` mode.
    ``count`` supplies the initial (done, total, unit) reading on entry.
    """
    timer = _active.get()
    if timer is None:
        yield
        return
    with timer.stage(name, note=note, count=count):
        yield


def advance(name: str, *, note: str | None = None) -> None:
    """Make ``name`` the active timer's current stage; a no-op without one.

    :meth:`StageTimer.advance` for a phase of a function too long to
    re-indent into ``with stage(...)``: it runs until the next
    :func:`advance` call or until the enclosing ``stage()`` block exits.
    """
    timer = _active.get()
    if timer is not None:
        timer.advance(name, note=note)


def stage_count(done: int, total: int, *, unit: str) -> None:
    """Record ``done`` of ``total`` ``unit`` for the active timer's open stage.

    The stage's heartbeat and narrated ``finished`` lines carry the latest
    reading as ``-- done/total unit``; nothing else is printed, so a loop may
    call it per item (issue #10075). A no-op without an active timer.
    """
    timer = _active.get()
    if timer is not None:
        timer.stage_count(done, total, unit=unit)


def announce(message: str) -> None:
    """Write one narrated ``<label>: <message>`` line on the active timer,
    in either progress mode; nothing without a timer or without progress.

    For an event of a stage that is no stage of its own, like a run resuming
    from a checkpoint (issue #11647): the heartbeat-only mode gets it too, as
    such a run is never the short one that mode keeps silent.
    """
    timer = _active.get()
    if timer is not None:
        timer._emit(message)


def stage_detail(detail: str | None) -> None:
    """:meth:`StageTimer.stage_detail` on the active timer; a no-op without one."""
    timer = _active.get()
    if timer is not None:
        timer.stage_detail(detail)


@contextlib.contextmanager
def heartbeat_paused() -> Iterator[None]:
    """Pause the active timer's heartbeat for the block; a no-op without one.

    :meth:`StageTimer.heartbeat_paused` for a caller that reports the block
    periodically itself, like the ``klt lvs`` compare (issue #10074).
    """
    timer = _active.get()
    if timer is None:
        yield
        return
    with timer.heartbeat_paused():
        yield
