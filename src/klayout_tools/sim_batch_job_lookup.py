"""Looking up the job a ``klt sim --backend batch`` re-attach names, and telling
a missing job from one that could not be looked up (issue #10605)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .sim_batch_contract import BatchError
from .sim_batch_transport import (
    BATCH_COLLECT_CREDENTIALS_CODE,
    BATCH_LAUNCH_CREDENTIALS_CODE,
    BatchCredentialError,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig

#: ``BatchError.code`` when the lookup of a recorded job's ``job.json`` failed
#: for a reason other than a missing object or credentials.
BATCH_JOB_LOOKUP_FAILED_CODE = "batch_job_lookup_failed"

#: Failures that do not say what became of a recorded job. It may be running or
#: finished, so a resume must not pay for another one in its place.
JOB_UNKNOWN_CODES = frozenset(
    {
        BATCH_LAUNCH_CREDENTIALS_CODE,
        BATCH_COLLECT_CREDENTIALS_CODE,
        BATCH_JOB_LOOKUP_FAILED_CODE,
    }
)


def require_recorded_job(
    config: BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Raise unless ``job_id`` has a ``job.json``. Only a confirmed missing
    object is ``batch_unknown_job``; a lookup that failed any other way keeps
    its credential code or gets :data:`BATCH_JOB_LOOKUP_FAILED_CODE`, and names
    the job so the caller can find it again (issue #10605).

    A missing ``job.json`` stops a job being collected, not running: one the
    fleet shows at work raises
    :class:`~klayout_tools.sim_batch_launch_seen.JobStillAtWork`, which no
    caller answers with a second launch (issue #10665)."""
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE, job_exists
    from .sim_batch_launch_seen import JobStillAtWork

    try:
        found = job_exists(config, job_id, runner=runner)
    except BatchError as exc:
        raise BatchError(
            f"cannot look up batch job {job_id!r} ({exc.detail}).",
            code=exc.code or BATCH_JOB_LOOKUP_FAILED_CODE,
            recovery_hint=(
                "The job may be running or finished, so nothing was launched in "
                "its place. Retry with --resume or --attach."
            ),
        ) from exc
    if not found:
        kind: type[BatchError] = BatchError
        seen = ""
        if _shown_at_work(config, job_id, runner):
            kind = JobStillAtWork
            seen = (
                ". The fleet shows it at work, so it was not launched again; "
                f"--cancel {job_id} to give it up"
            )
        raise kind(
            f"no batch job {job_id!r} in the configured bucket under "
            f"prefix {config.jobs_prefix!r} (never submitted, wrong "
            f"bucket/profile/region, or expired){seen}",
            code=BATCH_UNKNOWN_JOB_CODE,
        )


def _shown_at_work(
    config: BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> bool:
    """Whether the fleet's inventory lists ``job_id``, or its status is one of
    a job at work. An unreadable source is no evidence, except credentials."""
    from . import sim_batch
    from .sim_batch_launch_record import instance_listed
    from .sim_batch_launch_seen import _AT_WORK_STATES, observed_state

    run = runner if runner is not None else sim_batch._run_subprocess
    if instance_listed(config, job_id, run) is True:
        return True
    try:
        status = sim_batch._read_status(config, job_id, run)
    except BatchCredentialError:
        raise  # not evidence that the job is unknown
    except (BatchError, UnicodeError):
        return False
    return observed_state(status) in _AT_WORK_STATES
