"""stderr progress for a long IR solve (issue #11561).

A solve that runs for minutes and prints nothing cannot be told from a
hung one. :class:`SolveProgress` is fed every iteration's count and relative
residual by the solver and, once a solve has run longer than
:data:`QUIET_SECONDS`, writes one line per :data:`INTERVAL_SECONDS` to a
stream the caller supplies -- ``klt power`` passes stderr, so stdout stays
the pure JSON envelope and a sub-second solve prints nothing. A line a full
or closed stream cannot take is skipped rather than waited for
(:mod:`klayout_tools._broken_pipe`): progress never changes a run's outcome.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TextIO

from ._broken_pipe import accepts_line, print_best_effort

#: A solve shorter than this prints nothing at all.
QUIET_SECONDS = 5.0
#: Seconds between two progress lines of a longer solve.
INTERVAL_SECONDS = 10.0


class SolveProgress:
    """Progress of one component's solve, labelled ``label`` on every line."""

    __slots__ = ("_label", "_stream", "_clock", "_started", "_next", "_shown")

    def __init__(
        self,
        label: str,
        stream: TextIO,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._label = label
        self._stream = stream
        self._clock = clock
        self._started = clock()
        self._next = self._started + QUIET_SECONDS
        self._shown = False

    def step(self, iteration: int, residual: float) -> None:
        """Record the solver's ``(iteration, relative residual)``; write a
        line if the interval has elapsed."""
        now = self._clock()
        if now < self._next:
            return
        self._next = now + INTERVAL_SECONDS
        self._shown = True
        self._emit(
            f"iteration {iteration}, relative residual {residual:.3g} "
            f"({now - self._started:.0f} s)"
        )

    def finish(self, iterations: int, residual: float, solved: bool) -> None:
        """The closing line, only if progress was shown at all."""
        if not self._shown:
            return
        self._emit(
            f"{'finished' if solved else 'stopped unconverged'} after "
            f"{iterations} iteration(s), relative residual {residual:.3g} "
            f"({self._clock() - self._started:.1f} s)"
        )

    def _emit(self, message: str) -> None:
        if accepts_line(self._stream):
            print_best_effort(f"{self._label}: {message}", self._stream)
