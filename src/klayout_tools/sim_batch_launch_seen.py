"""What the client does once it has read a state of a shard's job (issue
#10670). Such a job was launched and is paid for: a map entry left
``launching`` whose job was never seen is launched again under its own id
once its launch can no longer land, and so is a job replaced because
re-attaching to it failed. The ``--resume`` harvest, the dispatch's poll, the
partial-attach probe and the lost-shard probe all apply the rules here."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from . import sim_batch_spawn
from .sim_batch_contract import (
    BATCH_JOB_CANCELLED_CODE,
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    BatchError,
)
from .sim_batch_launch import is_refusal
from .sim_batch_oneshot import OPTIONAL_READ_TIMEOUT_S
from .sim_batch_refusal import UNLAUNCHED_LAUNCH_CODES
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig, _ShardManifest

#: Waits before each retry of a map write needed for safe dispatch.
_PUBLISH_BACKOFF_S = (0.1, 0.5)
#: ``SimError.code`` when that write keeps failing.
BATCH_LAUNCH_RECORD_CODE = "batch_launch_record_failed"
#: States of a job still at work: a re-attach that fails beside one keeps it.
_AT_WORK_STATES = (*BATCH_WAITING_STATES, "pending")


class JobStillAtWork(BatchError):
    """A lost shard whose job was last seen at work: it is never replaced."""


class CancelledUnlaunched(BatchError):
    """A shard job about to be launched reads ``cancelled`` and has no
    instance: nothing will run it, so its units may be submitted again."""

    def __init__(self, job_id: str) -> None:
        super().__init__(
            f"job {job_id} was cancelled (klt sim --cancel) before it was launched",
            code=BATCH_JOB_CANCELLED_CODE,
        )


def observed_state(status: dict[str, Any] | None) -> str:
    """The state a ``status.json`` read supplied, ``""`` when it supplied
    none -- normalised as the poll does, so every reader agrees on it."""
    return str((status or {}).get("state") or "")


def publish_shard_map(
    path: str, document: dict[str, Any], job_id: str | None = None
) -> None:
    """Publish a launch observation or the final harvest plan. Dispatch
    reopens this file, so continuing after a failed write can re-bill units."""
    from . import sim_batch_shard_map  # deferred: it imports sim_batch

    for delay in (*_PUBLISH_BACKOFF_S, None):
        try:
            sim_batch_shard_map._publish_batch_json(path, document)
            return
        except OSError as exc:
            if delay is not None:
                time.sleep(delay)
                continue
            if job_id is None:
                raise SimError(
                    f"--resume: could not save the harvest to {path}: {exc}. "
                    "Dispatch stopped. Make the map writable and retry --resume."
                ) from exc
            raise SimError(
                f"batch job {job_id} was observed, so it is paid for and "
                f"may still be running, but {path} could not record it as "
                f"launched: {exc}. Before any further --resume, make the "
                'file writable and, in this job\'s entry, set "state" to '
                '"launched"; an unedited map can launch its job again',
                code=BATCH_LAUNCH_RECORD_CODE,
            ) from exc


def record_observed_launch(
    manifest: _ShardManifest, index: int, job_id: str, state: str
) -> None:
    """Move shard ``index`` to ``launched`` and make sure the map on disk says
    so. The transition is kept in memory only once it has been written. A
    read-only manifest (a legacy attach, issue #11555) records nothing."""
    from . import sim_batch_shard_map  # deferred: it imports sim_batch

    if manifest.read_only:
        return
    key = str(index)
    with manifest._lock:
        entry = manifest._entries.get(key, manifest.prior.get(key))
        if entry is None or entry["job_id"] != job_id:
            return
        advanced = sim_batch_shard_map.observed_launch(entry, state)
        if advanced is None and not manifest.unsaved:
            return  # already launched, and no write of the map has failed
        entries = {**manifest._entries, key: advanced or entry}
        document = sim_batch_shard_map.map_document(manifest, entries)
        publish_shard_map(manifest.path, document, job_id)
        manifest._entries, manifest.unsaved = entries, False


def _probe_state(config: BatchConfig, job_id: str, limit_s: float | None = None) -> str:
    """One best-effort read of the job's state, ``""`` when it supplies none."""
    from .sim_batch import _read_status, _run_subprocess  # it imports this

    run: CommandRunner = _run_subprocess
    if limit_s is not None:
        end = time.monotonic() + limit_s
        run = sim_batch_spawn.bounded_runner(run, end, time.monotonic)
    try:
        status = _read_status(config, job_id, run)
    except Exception:  # - a diagnostic probe must never raise
        status = None
    return observed_state(status)


def _remote_state_note(
    config: BatchConfig, job_id: str, state: str | None = None
) -> str:
    """Issue #4721: where a lost shard's job is, appended to its reason: a
    terminal state (``finished`` / ``failed`` / ``timeout``: re-attaching can
    collect it), ``running``, or ``unknown`` (status unreadable). ``state`` is
    what a probe already read; without it the job is probed here."""
    if state is None:
        state = _probe_state(config, job_id)
    label = {"done": "finished"}.get(state, state) or "unknown"
    return f" [remote job {job_id}: {label}]"


def _keep_job(
    manifest: _ShardManifest, index: int, job_id: str, state: str, exc: BatchError
) -> bool:
    """Use the current job's record, including observations made before this
    probe. A failed launch can have already replaced the prior job at this
    index. A confirmed refusal leaves the new entry submitted."""
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE

    key = str(index)
    entry = manifest._entries.get(key, manifest.prior.get(key))
    if entry is None or entry["job_id"] != job_id:
        return False
    if state and entry.get("state") not in ("pending", "submitted"):
        record_observed_launch(manifest, index, job_id, state)
        if state == "interrupted":
            manifest.mark_interrupted(index)
    seen = state or manifest.probed.get(job_id)
    if seen in _AT_WORK_STATES:
        return True
    # A poll or an earlier resume may have recorded the launch even when
    # neither the harvest nor this diagnostic could read the status.
    return (
        exc.code != BATCH_UNKNOWN_JOB_CODE
        and seen not in BATCH_TERMINAL_STATES
        and entry.get("state") == "launched"
    )


def lost_shard_error(
    exc: BatchError,
    config: BatchConfig,
    job_id: str,
    manifest: _ShardManifest | None,
    index: int | None,
) -> BatchError:
    """Probe once for the diagnostic and the retry decision, including after
    a fresh launch whose command failed before reporting success.

    A confirmed refusal (nothing was launched), an unconfirmed reservation
    included, settles both without a read. Under a capacity wait any other
    failure gets only a short one: the wait and the recovery are bounded."""
    unlaunched = exc.code in UNLAUNCHED_LAUNCH_CODES or is_refusal(exc)
    limit_s = OPTIONAL_READ_TIMEOUT_S if config.capacity_wait_s > 0 else None
    state = "" if unlaunched else _probe_state(config, job_id, limit_s)
    keep = isinstance(exc, JobStillAtWork) or (
        manifest is not None
        and index is not None
        and _keep_job(manifest, index, job_id, state, exc)
    )
    kind = JobStillAtWork if keep else BatchError
    seen = "not launched" if unlaunched and not keep else state
    return kind(
        f"shard {index}: {exc.detail}{_remote_state_note(config, job_id, seen)}",
        code=exc.code,
        recovery_hint=exc.recovery_hint,
    )
