"""Look up a recorded batch job before anything is paid for in its place
(issue #10605). Split out of :mod:`sim_batch_reattach` for size."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .sim_batch_contract import BatchError
from .sim_batch_reattach import BATCH_JOB_LOOKUP_FAILED_CODE

if TYPE_CHECKING:
    from . import remote_transport
    from .sim_batch import BatchConfig


def require_recorded_job(
    config: BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Raise unless ``job_id`` has a ``job.json``. Only a confirmed missing
    object is ``batch_unknown_job``; a lookup that failed any other way keeps
    its credential code or gets :data:`BATCH_JOB_LOOKUP_FAILED_CODE`, and names
    the job so the caller can find it again (issue #10605)."""
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE, job_exists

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
        raise BatchError(
            f"no batch job {job_id!r} in the configured bucket under "
            f"prefix {config.jobs_prefix!r} (never submitted, wrong "
            "bucket/profile/region, or expired)",
            code=BATCH_UNKNOWN_JOB_CODE,
        )


def _hold_outstanding(
    corner_points: Sequence[Any],
    pre_completed: dict[str, dict[str, Any]],
    measurements_spec: list[dict[str, Any]],
    unreadable: Sequence[str],
) -> None:
    """Cover each unit still outstanding with a ``lost_shard`` report, so this
    resume launches nothing (issue #10605). The harvest could not read a
    finished job that may hold their results, and a dispatch would not find it
    again: it splits the remaining units anew, so its shards need not match the
    map. The map and the checkpoint keep the state for the next ``--resume``."""
    from .sim_remote import _lost_shard_corner

    reason = f"shard lost: --resume launched nothing: {'; '.join(unreadable)}"
    for point in corner_points:
        if point.corner_id not in pre_completed:
            pre_completed[point.corner_id] = _lost_shard_corner(
                point, measurements_spec, reason
            )
