"""``batch.max_concurrent_jobs`` over the paid jobs of one sharded run.

A client can stop waiting for a job that is still running. That job keeps its
slot, so nothing launches in its place (issues #10669, #12554). Shared by the
split deck runs and the capacity retries of corner shards.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import sim_batch_launch_process as launch_process

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


class JobSlots:
    """The job slots of one run. A followed job holds a slot from the start.
    It, like a job this run launches, keeps its slot when the client stops
    waiting while the job may still be running. ``occupied`` counts earlier
    jobs this run does not collect (:func:`sim_decks_reattach.occupied_slots`)."""

    def __init__(self, cap: int | None, followed: int = 0, occupied: int = 0) -> None:
        self._free = math.inf if cap is None else cap - followed - occupied
        self._releasable = followed
        self._changed = threading.Condition()

    def acquire(self) -> bool:
        """Wait for a slot. ``False`` when every slot is held by a job that
        will not release it in this run."""
        with self._changed:
            while self._free <= 0:
                if not self._releasable:
                    return False
                self._changed.wait()
            return self._take()

    def reserve_spare(self, active: int) -> bool:
        """Take a slot without competing with any job already dispatched.

        Of the active futures, only the releasable jobs already own slots.
        Allow for all the others, even those yet to enter acquire().
        """
        with self._changed:
            if self._free <= active - self._releasable:
                return False
            return self._take()

    def take(self) -> None:
        """Count a job that launches whether or not a slot is free."""
        with self._changed:
            self._take()

    def _take(self) -> bool:
        self._free -= 1
        self._releasable += 1
        return True

    def exhausted(self) -> bool:
        """Whether no slot is free and none will be released in this run."""
        with self._changed:
            return self._free <= 0 and not self._releasable

    def release(self, keep: Callable[[], bool] = lambda: False) -> None:
        """Give the slot back unless ``keep()`` says its job may still run. A
        ``keep`` that raises holds it, and never leaves a waiter blocked."""
        held = True
        try:
            held = keep()
        finally:
            with self._changed:
                self._releasable -= 1
                if not held:
                    self._free += 1
                self._changed.notify_all()


def job_keeps_slot(config: BatchConfig, job_id: str) -> bool:
    """Whether ``job_id``, which the client no longer waits for, may still be
    running. A stopped run launches nothing more, so it skips the read, and a
    stop ends one already in progress; either way the job keeps its slot."""
    from .sim_decks_liveness import may_still_run

    if launch_process.stop_requested():
        return True
    with launch_process.stoppable_transfers(job_id):
        return may_still_run(config, job_id)
