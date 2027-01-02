"""Named phases, with a completed/total count, inside one long extraction
stage (issue #12168).

``parasitics_compute`` is one entry of the response's ``timing.stages`` but
several passes of work. Each names itself here, so a heartbeat of
:class:`~klayout_tools.extract_progress.StageTimer` says which one is running
and, where the pass walks a list known up front, how much of it is done.
Phases go to stderr only: they add no stage, no line and no ``timing`` key.
Everything here is a no-op without an active timer.

One item of a counted phase can itself run for many heartbeats -- a supply
net's level against thousands of nets above it -- with the phase's count
standing still. :func:`detail` says what that item is and :func:`checked`
how far through its own work it is (issue #12521).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Iterator
from typing import TypeVar

from .extract_progress import current_timer

_T = TypeVar("_T")

#: Characters of a name on the heartbeat: the first and last of a longer one.
_NAME_HEAD, _NAME_TAIL = 120, 40


def phase(name: str) -> None:
    """Make ``name`` the open stage's phase, with no count."""
    timer = current_timer()
    if timer is not None:
        timer.stage_phase(name)


def phase_counter(name: str, total: int, *, unit: str) -> Callable[[], None]:
    """Open phase ``name`` at 0 of ``total`` ``unit``; each call of the returned
    function records one more of them as done, and drops its :func:`detail`
    first: the count that includes an item never comes with that item's."""
    timer = current_timer()
    if timer is None or total <= 0:
        phase(name)
        return lambda: None
    done = 0
    timer.stage_phase(name, (done, total, unit))

    def tick() -> None:
        nonlocal done
        done += 1
        timer.stage_detail(None)
        timer.stage_count(done, total, unit=unit)

    return tick


def counted(name: str, items: Collection[_T], *, unit: str) -> Iterator[_T]:
    """``items``, in order, as phase ``name``: each one is counted as done when
    the loop comes back for the next."""
    tick = phase_counter(name, len(items), unit=unit)
    for item in items:
        yield item
        tick()


def detail(text: str | None) -> None:
    """Say what the open phase is working on right now; ``None`` clears it.

    Heartbeat lines alone carry it, after the phase and its count
    (:meth:`~klayout_tools.extract_progress.StageTimer.stage_detail`)."""
    timer = current_timer()
    if timer is not None:
        timer.stage_detail(text)


def quoted(name: str) -> str:
    """``name`` in quotes for a :func:`detail`, the middle of a long one cut and
    its length given instead.

    A net's name joins every label on it, so it has no bound, and what follows
    it on the line has to stay there: a heartbeat line is kept short enough to
    be written without waiting, and the forked heartbeat cuts a long detail."""
    if len(name) <= _NAME_HEAD + _NAME_TAIL:
        return repr(name)
    short = f"{name[:_NAME_HEAD]}...{name[-_NAME_TAIL:]}"
    return f"{short!r} ({len(name)} characters)"


@contextlib.contextmanager
def detailed() -> Iterator[None]:
    """A block whose :func:`detail` ends with it, however the block ends: an
    item of one pass is never named on the heartbeat of a later phase or stage,
    or after an error."""
    try:
        yield
    finally:
        detail(None)


def checked(what: str, candidates: Collection[_T]) -> Iterator[_T]:
    """``candidates``, in order, as the work of ``what``, one item of a counted
    phase: the heartbeat detail reads ``<what>: <done>/<total> candidates
    checked``.

    ``total`` is on the heartbeat before the first candidate is looked at. A
    candidate is counted when the loop comes back for the next, whatever the
    loop made of it, so the one the loop is on -- or raised on -- never is."""
    timer = current_timer()
    if timer is None:
        yield from candidates
        return
    total = len(candidates)
    for done, candidate in enumerate(candidates):
        timer.stage_detail(f"{what}: {done}/{total} candidates checked")
        yield candidate
    timer.stage_detail(f"{what}: {total}/{total} candidates checked")
