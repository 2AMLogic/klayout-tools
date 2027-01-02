"""Observe retained batch jobs until their member's slot can be reused (#11334)."""

from __future__ import annotations

from collections.abc import Callable
from threading import Condition, Event
from typing import TYPE_CHECKING

from .sim_batch_contract import (
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    BatchError,
)

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_set_tracker import _ShardTracker


def watch_held_slot(
    tracker: _ShardTracker,
    *,
    condition: Condition,
    stop: Event,
    poll_interval_s: float,
    slot_is_held: Callable[[], bool],
) -> None:
    """Poll on the idle worker and wake the scheduler on a terminal status.
    A started job still holds the slot, but its state is kept for the report.

    Check the slot under the scheduler condition, then release it before
    reading fleet status so other slots can be admitted during the read.
    """
    while not stop.is_set():
        with condition:
            if not slot_is_held():
                return
        fleet, jobs = tracker.unfinished_snapshot()
        if fleet is None or not jobs:
            return
        for job_id in jobs:
            if stop.is_set():
                return
            state = _read_state(fleet, job_id)
            if state in BATCH_TERMINAL_STATES:
                tracker.on_state(job_id, state)
                with condition:
                    condition.notify_all()
            elif state in BATCH_WAITING_STATES:
                tracker.on_held_state(job_id, state)
        stop.wait(poll_interval_s)


def _read_state(config: BatchConfig, job_id: str) -> str:
    """One bounded read; empty if the status is missing or unreadable."""
    from . import sim_batch

    try:
        status = sim_batch._read_status(
            config,
            job_id,
            lambda argv, timeout: sim_batch._run_subprocess(argv, min(timeout, 30.0)),
        )
    except (BatchError, UnicodeDecodeError):
        return ""
    state = (status or {}).get("state")
    return state if isinstance(state, str) else ""
