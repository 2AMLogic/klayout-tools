"""Never-started batch job diagnostics and poll bound (#4291, #5332, #9100).

Holds both the ``klt sim --job-status`` never-started payload fields and the
blocking poller's never-started diagnostic and timeout check (moved out of
:mod:`klayout_tools.sim_batch` so its file-size ratchet stays green).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_diagnostic
from .sim_batch_contract import (
    BATCH_WAITING_STATES,
    DEFAULT_POLL_INTERVAL_S,
    BatchPollTimeout,
)
from .sim_batch_observer import current_job_observer

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig


def _format_never_started(job_id: str, elapsed_s: float, *, waiting: bool) -> str:
    """The diagnostic for a job with no ``status.json`` yet. ``waiting`` is
    ``True`` for ``--attach``, which goes on polling, and ``False`` for
    ``--job-status``, which waits for nothing and so names the withdrawal
    command instead (#11989). Elapsed time cannot prove the job abandoned."""
    outcome = (
        "still waiting, but it may never run"
        if waiting
        else f"to withdraw the job, run: klt sim --cancel {job_id}"
    )
    return (
        f"klt sim: batch job {job_id} was never started: it has a job.json "
        f"but no status.json after {elapsed_s:.0f}s, so no instance has "
        "booted for it. Elapsed time is the only evidence: its launch may "
        "have been refused (for example batch_concurrency_cap while earlier "
        "jobs sit pending), abandoned or never issued, or a client may still "
        "be waiting for capacity to launch it. To check, look in `klt sim "
        "--list-jobs --format json` for a hold with this job_id and waiting: "
        "true (a missing hold is not proof, since holds lapse between "
        f"retries); {outcome}"
    )


def _check_never_started(
    config: BatchConfig, job_id: str, last_state: str | None, elapsed: float
) -> None:
    """Raise :class:`BatchPollTimeout` when no ``status.json`` was ever
    observed within ``config.unstarted_limit_s`` (or
    :data:`_BATCH_PROVISION_SLACK_S` when unset) while ``poll_timeout_s`` has
    not itself elapsed."""
    # ``sim_batch`` imports this module, hence the function-local import.
    from . import sim_batch

    limit_s = (
        sim_batch._BATCH_PROVISION_SLACK_S
        if config.unstarted_limit_s is None
        else config.unstarted_limit_s
    )
    if last_state is None and elapsed >= limit_s and elapsed < config.poll_timeout_s:
        raise BatchPollTimeout(
            f"job {job_id} never started: no status.json after "
            f"{limit_s:g}s (last observed state: no status.json yet)",
            last_state=None,
        )


def _report_if_unstarted(
    grace_s: float | None,
    *,
    reported: bool,
    last_state: str | None,
    status: dict[str, Any] | None,
    job_id: str,
    elapsed: float,
) -> bool:
    """Print the never-started diagnostic once ``grace_s`` has passed with no
    ``status.json`` ever observed (issue #4291); return the updated
    ``reported`` flag. Kept out of :func:`poll_status` for its complexity
    budget."""
    due = (
        grace_s is not None
        and not reported
        and last_state is None
        and status is None
        and elapsed >= grace_s
    )
    if due:
        print_diagnostic(_format_never_started(job_id, elapsed, waiting=True))
    return reported or due


def _poll_waiting_states() -> tuple[str, ...]:
    """A batch-set member may observe an explicitly queued job."""
    if current_job_observer() is not None:
        return (*BATCH_WAITING_STATES, "pending")
    return BATCH_WAITING_STATES


def _pending_poll_interval(
    config: BatchConfig, job_id: str, last_state: str | None, run: CommandRunner
) -> float:
    """While a set retry is possible, let a confirmed stall end the poll.

    The poll has just read status, so a job observed running or terminal
    takes precedence. Keep checking unstarted jobs even when the configured
    interval is longer than the time the scheduler holds a stalled member.
    """
    interval_s = config.poll_interval_s
    observer = current_job_observer()
    if (
        last_state not in (None, "pending")
        or observer is None
        or observer.stall_retry_requested is None
    ):
        return interval_s
    # A sibling may already have seen this job, even before its attachment.
    if observer.on_inventory is not None:
        observer.on_inventory(config, set())
    if observer.stall_retry_requested(job_id):
        from .sim_batch_cancel import withdrawal_state

        state = withdrawal_state(config, job_id, run, observer.on_inventory)
        if state is not None and state != "pending" and observer.on_state is not None:
            observer.on_state(job_id, state)
        if state == "pending":
            raise BatchPollTimeout(
                f"job {job_id} stayed pending past the batch-set launch budget",
                last_state=last_state,
            )
    return min(interval_s, DEFAULT_POLL_INTERVAL_S)


def unstarted_seconds(
    status: dict[str, Any] | None,
    job_head: dict[str, Any] | None,
    now: datetime | None,
) -> float | None:
    """Age of ``job.json`` when no ``status.json`` ever appeared and that age
    exceeds the provision slack; ``None`` otherwise."""
    # ``sim_batch`` imports this module, hence the function-local import.
    from . import sim_batch

    if status is not None or not job_head:
        return None
    stamp = job_head.get("LastModified")
    if not isinstance(stamp, str):
        return None
    try:
        written = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if written.tzinfo is None:
        written = written.replace(tzinfo=timezone.utc)
    age = ((now or datetime.now(timezone.utc)) - written).total_seconds()
    return age if age >= sim_batch._BATCH_PROVISION_SLACK_S else None


def unstarted_fields(
    job_id: str,
    status: dict[str, Any] | None,
    job_head: dict[str, Any] | None,
    now: datetime | None,
) -> dict[str, Any]:
    """Payload fields for a never-started job (``{}`` when it is not one)."""
    seconds = unstarted_seconds(status, job_head, now)
    if seconds is None:
        return {}
    return {
        "never_started": True,
        "unstarted_seconds": seconds,
        "diagnostic": _format_never_started(job_id, seconds, waiting=False),
    }
