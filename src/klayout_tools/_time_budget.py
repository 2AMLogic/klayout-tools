"""A cooperative wall-time budget for one unit of work (issue #11175).

:func:`time_budget` sets a deadline in the calling context. The loops doing the
work call :func:`checkpoint`, or iterate through :func:`checked`, which raises
:class:`TimeBudgetExceeded` once the deadline has passed. Without a budget
both do nothing, so a shared kernel may call them unconditionally.

A deadline is only noticed at a checkpoint: the step between two of them runs
to its end, so work stops at the first check after the budget is spent.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterable, Iterator
from contextvars import ContextVar
from typing import TypeVar

_T = TypeVar("_T")

#: The clock deadlines are read from. A test replaces it, so that a budget runs
#: out where the test says rather than where the host's speed puts it.
clock = time.monotonic

_deadline: ContextVar[float | None] = ContextVar("klt_time_budget", default=None)


class TimeBudgetExceeded(Exception):
    """The active :func:`time_budget` ran out."""


@contextlib.contextmanager
def time_budget(seconds: float | None) -> Iterator[None]:
    """Check the deadline on normal block exit. ``None`` sets no budget."""
    token = _deadline.set(None if seconds is None else clock() + seconds)
    try:
        yield
        checkpoint()
    finally:
        _deadline.reset(token)


def checkpoint() -> None:
    """Raise :class:`TimeBudgetExceeded` if the active budget has run out."""
    deadline = _deadline.get()
    if deadline is not None and clock() > deadline:
        raise TimeBudgetExceeded


def time_left() -> float | None:
    """Seconds left of the active budget, ``None`` without one."""
    deadline = _deadline.get()
    return None if deadline is None else deadline - clock()


def checked(items: Iterable[_T]) -> Iterator[_T]:
    """Yield ``items``, with a :func:`checkpoint` before each one."""
    for item in items:
        checkpoint()
        yield item
