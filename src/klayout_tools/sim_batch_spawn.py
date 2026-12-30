"""Carry a bounded command's deadline through the default transport's spawn queue."""

from __future__ import annotations

import contextlib
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .remote_transport import CommandRunner


@dataclass(frozen=True)
class Deadline:
    end: float
    monotonic: Callable[[], float]
    expired: Callable[[], Exception]

    def remaining(self) -> float:
        left = self.end - self.monotonic()
        if left <= 0:
            raise self.expired()
        return left

    @contextlib.contextmanager
    def active(self) -> Iterator[None]:
        token = _deadline.set(self)
        try:
            yield
        finally:
            _deadline.reset(token)


_deadline: ContextVar[Deadline | None] = ContextVar(
    "batch_spawn_deadline", default=None
)


@contextlib.contextmanager
def slot(semaphore: threading.BoundedSemaphore | threading.Lock) -> Iterator[None]:
    deadline = _deadline.get()
    if deadline is None:
        with semaphore:
            yield
        return
    if not semaphore.acquire(timeout=deadline.remaining()):
        raise deadline.expired()
    try:
        yield
    finally:
        semaphore.release()


def timeout(limit_s: float) -> float:
    """Recheck immediately before dispatch, after waiting for a slot."""
    deadline = _deadline.get()
    return limit_s if deadline is None else min(limit_s, deadline.remaining())


def check() -> None:
    """Raise once the active deadline has passed: what a command it cut short
    answered settles nothing."""
    if (deadline := _deadline.get()) is not None:
        deadline.remaining()


def backoff(delay_s: float, sleep: Callable[[float], None]) -> None:
    """Wait before a retry, unless the retry would start past the deadline."""
    deadline = _deadline.get()
    if deadline is not None and delay_s >= deadline.remaining():
        raise deadline.expired()
    sleep(delay_s)


def bounded_runner(
    run: CommandRunner, end: float, monotonic: Callable[[], float]
) -> CommandRunner:
    """Give each command its share of one absolute deadline, queueing included."""

    def bounded(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        now = monotonic()
        limit = min(timeout_s, end - now)
        if limit <= 0:
            raise subprocess.TimeoutExpired(argv, 0)
        deadline = Deadline(
            min(end, now + limit),
            monotonic,
            lambda: subprocess.TimeoutExpired(argv, limit),
        )
        with deadline.active():
            return run(argv, limit)

    return bounded
