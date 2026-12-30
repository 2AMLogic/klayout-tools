"""Named phases, with a completed/total count, inside one long extraction
stage (issue #12168).

``parasitics_compute`` is one entry of the response's ``timing.stages`` but
several passes of work. Each names itself here, so a heartbeat of
:class:`~klayout_tools.extract_progress.StageTimer` says which one is running
and, where the pass walks a list known up front, how much of it is done.
Phases go to stderr only: they add no stage, no line and no ``timing`` key.
Everything here is a no-op without an active timer.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator
from typing import TypeVar

from .extract_progress import current_timer

_T = TypeVar("_T")


def phase(name: str) -> None:
    """Make ``name`` the open stage's phase, with no count."""
    timer = current_timer()
    if timer is not None:
        timer.stage_phase(name)


def phase_counter(name: str, total: int, *, unit: str) -> Callable[[], None]:
    """Open phase ``name`` over ``total`` ``unit``; each call of the returned
    function records one more of them as done."""
    phase(name)
    timer = current_timer()
    if timer is None or total <= 0:
        return lambda: None
    done = 0
    timer.stage_count(done, total, unit=unit)

    def tick() -> None:
        nonlocal done
        done += 1
        timer.stage_count(done, total, unit=unit)

    return tick


def counted(name: str, items: Collection[_T], *, unit: str) -> Iterator[_T]:
    """``items``, in order, as phase ``name``: each one is counted as done when
    the loop comes back for the next."""
    tick = phase_counter(name, len(items), unit=unit)
    for item in items:
        yield item
        tick()
