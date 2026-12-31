"""Never-started batch job diagnostics and poll bound (#4291, #5332, #9100).

Holds both the ``klt sim --job-status`` never-started payload fields and the
blocking poller's never-started diagnostic and timeout check (moved out of
:mod:`klayout_tools.sim_batch` so its file-size ratchet stays green).
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_diagnostic
from .sim_batch_contract import (
    BATCH_WAITING_STATES,
    DEFAULT_POLL_INTERVAL_S,
    PROFILE_ENV,
    PROVISION_SCRIPT_ENV,
    REGION_ENV,
    BatchPollTimeout,
)
from .sim_batch_observer import current_job_observer
from .sim_batch_refusal import shell_arg, shell_join

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig


def _fleet_command(config: BatchConfig, request_path: str | None, *verb: str) -> str:
    """A ``klt sim`` command aimed at the fleet ``config`` resolved (#11989).
    The request file, when there is one, reapplies its ``batch`` block; the
    variables pin what came from the environment or the fleet config."""
    pins = (
        (PROVISION_SCRIPT_ENV, config.provision_script),
        (PROFILE_ENV, config.profile),
        (REGION_ENV, config.region),
    )
    prefix = "".join(f"{name}={shell_arg(value)} " for name, value in pins if value)
    request = [] if request_path is None else [request_path]
    return prefix + shell_join(["klt", "sim", *request, *verb])


def _format_never_started(
    config: BatchConfig, job_id: str, elapsed_s: float, *, waiting: bool
) -> str:
    """The diagnostic for a job with no ``status.json`` yet. ``waiting`` is
    ``True`` for ``--attach``, which goes on polling and prints this to the
    terminal. ``False`` is the ``--job-status`` JSON field, which may be
    committed as evidence: it names no local path or setting (the ready-to-run
    commands are :func:`_local_commands`) and, since nothing waits, names the
    withdrawal command instead (#11989). A missing runner report is all it
    knows: an instance may be up, and elapsed time cannot prove the job
    abandoned."""
    from .sim_batch_cancel import provisioner_owns_store  # imports ``sim_batch``

    inventory = "klt sim --list-jobs --format json"
    if waiting:
        inventory = _fleet_command(config, None, "--list-jobs", "--format", "json")
        outcome = "still waiting, but it may never run"
    elif provisioner_owns_store(config):
        outcome = (
            f"to withdraw the job, run `klt sim --cancel {job_id}`. Give both "
            "commands the request file and KLT_BATCH_* settings of this status "
            "read (the text format prints them ready to run)"
        )
    else:
        outcome = (
            "no cancel command is offered: klt sim --cancel acts only on the job "
            "store in batch-fleet.env beside the provision script, and this "
            "status was read from a different one (the listing may not show "
            "this job either), so withdraw it with the provisioner of that store"
        )
    return (
        f"klt sim: batch job {job_id} has no runner report, so klt counts it "
        "as never started: it has a job.json but no status.json after "
        f"{elapsed_s:.0f}s. Elapsed time is the only evidence: an instance may "
        "be up without having published a status yet; the launch may have been "
        "refused (for example batch_concurrency_cap while earlier jobs sit "
        "pending), abandoned or never issued; or a client may still be waiting "
        "for capacity to launch it. Before resubmitting or cancelling, run "
        f"`{inventory}` and look for this job_id in jobs (its instances) and "
        "for a row with this job_id and waiting: true in fleet.reservations (a "
        "missing row is not proof, since holds lapse between retries); "
        f"{outcome}"
    )


def _local_commands(
    config: BatchConfig, job_id: str, request_path: str | None
) -> tuple[str, ...]:
    """Ready-to-run text lines for a never-started job. They carry local paths
    and settings, so they are not part of the JSON envelope. The cancel line is
    offered only when the provisioner reads the store the status came from."""
    from .sim_batch_cancel import provisioner_owns_store  # imports ``sim_batch``

    listing = _fleet_command(config, request_path, "--list-jobs", "--format", "json")
    lines = [f"list_command: {listing}"]
    if provisioner_owns_store(config):
        cancel = _fleet_command(config, request_path, "--cancel", job_id)
        lines.append(f"cancel_command: {cancel}")
    return tuple(lines)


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
    job: tuple[BatchConfig, str],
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
        print_diagnostic(_format_never_started(*job, elapsed, waiting=True))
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
        written = written.replace(tzinfo=UTC)
    age = ((now or datetime.now(UTC)) - written).total_seconds()
    return age if age >= sim_batch._BATCH_PROVISION_SLACK_S else None


class JobStatusPayload(dict[str, Any]):
    """The ``--job-status`` envelope, plus the ``terminal_lines`` only the text
    format prints (an attribute, so JSON serialization never sees them)."""

    terminal_lines: tuple[str, ...] = ()


def _reread_status(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> tuple[dict[str, Any] | None, bool]:
    """Read ``status.json`` once more: ``(record, confirmed_missing)``.
    ``confirmed_missing`` is ``True`` only when S3 answers that there is no
    such object; with no record either, the read was inconclusive."""
    # Both import ``sim_batch``, which imports this module.
    from . import sim_batch
    from .sim_batch_cancel import _status_object_missing

    uri = f"{sim_batch.job_uri(config, job_id)}/status.json"
    argv = sim_batch._aws_argv(config, "s3", "cp", uri, "-")
    try:
        result = run(argv, sim_batch._BATCH_AWS_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return None, False
    if result.returncode != 0:
        return None, _status_object_missing(result.stderr or "", uri)
    try:
        record = json.loads(result.stdout or "")
    except ValueError:
        return None, False
    return (record if isinstance(record, dict) else None), False


def confirm_unstarted(
    config: BatchConfig,
    job_id: str,
    status: dict[str, Any] | None,
    job_head: dict[str, Any] | None,
    now: datetime | None,
    run: CommandRunner,
) -> tuple[dict[str, Any] | None, float | None]:
    """The status record to report and, for a job confirmed never started, the
    age of its ``job.json``.

    A ``None`` ``status`` covers a failed or malformed read as much as a
    missing object, so an old job gets a second read. A record it returns is
    reported like any other; only a confirmed missing object earns the
    verdict."""
    seconds = unstarted_seconds(status, job_head, now)
    if seconds is None:
        return status, None
    record, missing = _reread_status(config, job_id, run)
    return record, seconds if missing else None


def with_unstarted_fields(
    payload: dict[str, Any],
    config: BatchConfig,
    job_id: str,
    seconds: float | None,
    request_path: str | None,
) -> dict[str, Any]:
    """``payload``, flagged when the job never started (``seconds`` from
    :func:`confirm_unstarted`; ``None`` returns it unchanged)."""
    if seconds is None:
        return payload
    flagged = JobStatusPayload(
        payload,
        never_started=True,
        unstarted_seconds=seconds,
        diagnostic=_format_never_started(config, job_id, seconds, waiting=False),
    )
    flagged.terminal_lines = _local_commands(config, job_id, request_path)
    return flagged
