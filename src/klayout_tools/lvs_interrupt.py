"""What a ``klt lvs`` run was doing when a signal ended it (issue #12536).

The ``klayout`` engine runs in a worker process, which can spend an hour in
one native call that holds its interpreter lock. The CLI process only waits on
the worker's pipe, so it is the one that can still act when a caller's
``timeout`` sends ``SIGTERM``. The worker tells it each stage a timer opens or
closes and the object counts of each counted step (:func:`forwarding`). The
CLI process keeps the latest of each (:func:`record`). While it waits
(:func:`signals`), ``SIGTERM`` and ``SIGINT`` only note the time, and
:func:`receive` raises :class:`Interrupted` between two messages.

That time is the cutoff. The worker does not know of the signal and keeps
going until the CLI process ends it, so it stamps each message as it sends it
(:func:`publish`). What it sent before the signal counts, a finished report
included; a stage, a verdict or an error from after it does not.

Only a run the CLI armed (:func:`armed`) handles the signals, and only while
it waits for the worker. An engine that runs in the CLI process keeps the
default disposition: a Python handler cannot run during a native call, so it
would only delay the signal. ``SIGKILL`` cannot be caught, and nothing is
recorded for it.

Handling a signal is for the report alone. Once it is written the CLI sends
itself the signal again (:func:`pass_on`), so the process still ends by it,
as it did before the signal was handled.
"""

from __future__ import annotations

import contextlib
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from multiprocessing.connection import Connection
from typing import Any, NamedTuple

from .extract_finfet_steps import counts_observer
from .extract_progress import stage_observer

_SIGNALS = (signal.SIGTERM, signal.SIGINT)
#: Seconds between two looks at the signal flag while the worker is silent.
_POLL_S = 0.2


class _Published(NamedTuple):
    """Worker to CLI: ``message``, sent at ``at`` on the worker's monotonic
    clock, which the host shares."""

    at: float
    message: Any


class StageChange(NamedTuple):
    """Worker to CLI: the stage now open on a timer, ``None`` between stages.
    ``started`` is on the same clock as ``_Published.at``."""

    stage: str | None
    started: float | None


class StepCounts(NamedTuple):
    """Worker to CLI: the object counts ``stage`` started with."""

    stage: str
    counts: dict[str, int]


class Interrupted(BaseException):
    """A handled signal ended the wait for the worker.

    Not an :class:`Exception`: no handler between the wait and the CLI may
    take it for a failed run.
    """

    def __init__(self, signum: int, details: dict[str, Any]) -> None:
        super().__init__(details["signal"])
        self.signum = signum
        #: The ``error.interrupted`` object of the run's envelope.
        self.details = details


class _Watch:
    """The CLI process's record of one run: its latest stage and counts, and
    the first handled signal."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.stage = StageChange(None, None)
        self.counts: StepCounts | None = None
        self.handling = False
        self.signalled: tuple[int, float] | None = None

    def interrupted(self) -> Interrupted:
        assert self.signalled is not None
        signum, at = self.signalled
        stage, started = self.stage
        counts = self.counts
        return Interrupted(
            signum,
            {
                "signal": signal.Signals(signum).name,
                "stage": stage,
                "stage_seconds": None if started is None else round(at - started, 3),
                "elapsed_seconds": round(at - self.started, 3),
                "counts": (
                    None if counts is None else {"stage": counts.stage} | counts.counts
                ),
            },
        )


_watch: ContextVar[_Watch | None] = ContextVar("klt_lvs_interrupt_watch", default=None)


@contextlib.contextmanager
def armed() -> Iterator[None]:
    """CLI side: let the run in the block report a signal that ends it."""
    token = _watch.set(_Watch())
    try:
        yield
    finally:
        _watch.reset(token)


@contextlib.contextmanager
def forwarding(send: Callable[[Any], None]) -> Iterator[None]:
    """Worker side: ``send`` every stage change and every step's counts.

    Only in the worker of an :func:`armed` run, which the fork that starts it
    carries over: no other run has a reader for them. A process forked inside
    the block shares the pipe behind ``send``; it reports nothing, so two
    writers never interleave on it.
    """
    if _watch.get() is None:
        yield
        return
    owner = os.getpid()

    def stage_changed(current: tuple[Any, ...] | None) -> None:
        if os.getpid() == owner:
            send(StageChange(*(current[:2] if current is not None else (None, None))))

    def step_counted(stage: str, counts: dict[str, int]) -> None:
        if os.getpid() == owner:
            send(StepCounts(stage, counts))

    stages = stage_observer.set(stage_changed)
    steps = counts_observer.set(step_counted)
    try:
        yield
    finally:
        counts_observer.reset(steps)
        stage_observer.reset(stages)


def publish(channel: Connection, message: object) -> None:
    """Worker side: send ``message`` for :func:`receive`, stamped with now
    in an :func:`armed` run and as it is in any other."""
    if _watch.get() is not None:
        message = _Published(time.monotonic(), message)
    channel.send(message)


def record(message: object) -> bool:
    """CLI side: keep ``message`` if it is the worker's progress; whether it was."""
    watch = _watch.get()
    if isinstance(message, StageChange):
        if watch is not None:
            watch.stage = message
    elif isinstance(message, StepCounts):
        if watch is not None:
            watch.counts = message
    else:
        return False
    return True


@contextlib.contextmanager
def signals() -> Iterator[None]:
    """Have ``SIGTERM``/``SIGINT`` end :func:`receive` inside the block.

    A plain block when the run is not :func:`armed` or this is not the main
    thread, the only one that may install a handler. Signals the caller
    ignores stay ignored. Other handlers are restored when the block exits.
    """
    watch = _watch.get()
    if watch is None or threading.current_thread() is not threading.main_thread():
        yield
        return

    def handle(signum: int, _frame: Any) -> None:
        if watch.signalled is None:
            watch.signalled = (signum, time.monotonic())

    previous = {
        signum: signal.signal(signum, handle)
        for signum in _SIGNALS
        if signal.getsignal(signum) != signal.SIG_IGN
    }
    watch.handling = bool(previous)
    try:
        yield
    finally:
        watch.handling = False
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def receive(channel: Connection) -> Any:
    """The next message the worker sent with :func:`publish`.

    Inside :func:`signals`, raises :class:`Interrupted` instead once a signal
    has arrived and every message from before it has been read: the stage and
    counts are then the latest ones the worker reported by that time, and a
    report it had already sent is still returned.
    """
    watch = _watch.get()
    if watch is None or not watch.handling:
        sent = channel.recv()
    else:
        sent = _receive_or_interrupt(channel, watch)
    if not isinstance(sent, _Published):
        # The run is not armed, or its worker was spawned and does not know.
        return sent
    if watch is not None and watch.signalled is not None:
        if sent.at > watch.signalled[1]:
            raise watch.interrupted()
    return sent.message


def _receive_or_interrupt(channel: Connection, watch: _Watch) -> Any:
    try:
        while not channel.poll(0 if watch.signalled is not None else _POLL_S):
            if watch.signalled is not None:
                raise watch.interrupted()
        return channel.recv()
    except (EOFError, OSError):
        # poll() also reports EOF. A caller stopping the whole job can
        # close the worker's pipe just before the CLI gets its own signal.
        if watch.signalled is None:
            time.sleep(_POLL_S)
        if watch.signalled is not None:
            raise watch.interrupted() from None
        raise


def pass_on(signum: int) -> None:
    """Send this thread ``signum`` again, now that the run has reported it.

    The handlers that were in place before the wait are back by now, so the
    signal does what it would have done unhandled: under the default action
    the process ends here, by the signal, and a caller that checks for that
    still sees it. A caller's own handler gets the signal after the report.
    """
    signal.raise_signal(signum)
