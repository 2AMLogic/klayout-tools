"""Whether a recorded batch job whose launch has no recorded success may still
get an instance, and so whether ``--resume`` may launch it under its recorded
job id.

One rule answers for a single job's submit receipt (:func:`never_launched`,
issue #10567) and for a shard map row (:func:`shard_never_launched`, issue
#11574). What is read to answer it, and the record of the launch itself, are
:mod:`klayout_tools.sim_batch_launch_record`'s.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_diagnostic
from .sim_batch_contract import (
    _BATCH_PROVISION_SLACK_S,
    _LAUNCHING_UNSTARTED_LIMIT_S,
    DEFAULT_POLL_INTERVAL_S,
    BatchError,
)
from .sim_batch_launch_record import (
    LAUNCHING_STATE,
    OUTCOME_UNKNOWN,
    _age_s,
    _probe_launch,
    shard_launch_unconfirmed,
    wait_for_unknown_launch,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import sim_batch_receipt
    from .sim_batch import BatchConfig, _ShardManifest


def _landed_by_s(receipt: dict[str, Any], started_s: float) -> float:
    """How long after its start a launch can still produce a listed instance."""
    if "launch_ended_at" not in receipt:
        return _LAUNCHING_UNSTARTED_LIMIT_S
    ran_s = started_s - _age_s(receipt, "launch_ended_at")
    return ran_s + DEFAULT_POLL_INTERVAL_S


def never_launched(config: BatchConfig, job: sim_batch_receipt.ResumableJob) -> bool:
    """Whether ``job`` has a receipt still in ``launching`` and never got an
    instance, so that launching it now pays for it once.

    An unknown launch can still land. In that case this checks for an instance
    or a state that requires one up to the attach startup grace, then raises
    without authorizing a launch. For other receipts any published status
    prevents a second launch.
    For other receipts, the following windows apply when the status is missing:

    - ``launch_ended_at`` is recorded: one poll interval after it, since a new
      instance takes a moment to be listed.
    - It is not: the client was killed, which its launch command can outlive.
      :data:`_LAUNCHING_UNSTARTED_LIMIT_S` after the command started.
    - The inventory cannot be read: only age is left.
      :data:`_BATCH_PROVISION_SLACK_S` after the start, when every batch path
      takes a job with no status for one that never started.

    Until then this waits, looking again every poll interval. Age decides
    nothing while the status cannot be read, since the job may be running or
    finished: that raises, after a second look at the least."""
    return _never_launched(config, job.job_id, job.receipt, time.sleep)


def shard_never_launched(
    config: BatchConfig,
    manifest: _ShardManifest,
    index: int,
    entry: dict[str, Any],
    sleep: Callable[[float], None] | None = None,
) -> bool:
    """Whether a resumed dispatch may launch the job of a ``launching`` shard
    map entry under its recorded id (issue #11574): :func:`never_launched` on
    a shard row with no unknown outcome. The row records no
    ``launch_ended_at``, so its window is :data:`_LAUNCHING_UNSTARTED_LIMIT_S`
    from ``launch_started_at`` when the inventory is readable and does not
    list the job, and :data:`_BATCH_PROVISION_SLACK_S` when it cannot be read.
    Evidence that the job did land is recorded ``launched``, as a read state
    is, so that no later ``--resume`` pays for it twice."""
    job_id = str(entry["job_id"])
    if shard_launch_unconfirmed(entry):
        return False
    if _never_launched(config, job_id, entry, sleep or time.sleep):
        return True
    from .sim_batch_launch_seen import record_observed_launch

    # The job did land after all: that is worth what a read state is.
    record_observed_launch(manifest, index, job_id, "launched")
    return False


def _never_launched(
    config: BatchConfig,
    job_id: str,
    receipt: dict[str, Any],
    sleep: Callable[[float], None],
) -> bool:
    confirmed = receipt.get("allocation_confirmed") is True
    if confirmed or receipt.get("state") != LAUNCHING_STATE:
        return False
    from . import sim_batch

    run = sim_batch._run_subprocess
    if receipt.get(OUTCOME_UNKNOWN) is True:
        wait_for_unknown_launch(config, job_id, run, sleep)
        return False
    started_s = _age_s(receipt, "launch_started_at")
    landed_by_s = _landed_by_s(receipt, started_s)
    unreadable_since_s: float | None = None
    announced = False
    while True:
        listed, unreadable = _probe_launch(
            config, job_id, run, require_allocation=False
        )
        if listed:
            return False
        if unreadable is None:
            unreadable_since_s = None
            limit_s = _BATCH_PROVISION_SLACK_S if listed is None else landed_by_s
        else:
            if unreadable_since_s is None:
                unreadable_since_s = started_s
            limit_s = max(landed_by_s, unreadable_since_s + DEFAULT_POLL_INTERVAL_S)
        remaining_s = limit_s - started_s
        if remaining_s <= 0:
            if unreadable is not None:
                raise unreadable
            return True
        if not announced:
            _announce_wait(job_id, started_s, remaining_s, unreadable)
            announced = True
        # Count the time slept rather than re-reading the clock, so a clock
        # that is stepped back cannot prolong the wait.
        pause_s = min(DEFAULT_POLL_INTERVAL_S, remaining_s)
        sleep(pause_s)
        started_s += pause_s


def _announce_wait(
    job_id: str, started_s: float, remaining_s: float, unreadable: BatchError | None
) -> None:
    if unreadable is None:
        line = (
            f"batch job {job_id} may still be starting: its launch began "
            f"{started_s:.0f}s ago and has no recorded outcome; waiting up to "
            f"{remaining_s:.0f}s for it before launching it again"
        )
    else:
        line = f"{unreadable.detail}; trying again for up to {remaining_s:.0f}s"
    print_diagnostic(f"klt sim: {line}")
