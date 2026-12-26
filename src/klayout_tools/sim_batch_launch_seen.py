"""What the client does once it has read a state of a shard's job (issue
#10670). Such a job was launched and is paid for: a map entry left
``launching`` is later waited out as never started and its units submitted
again, and so is a job replaced because re-attaching to it failed. The
``--resume`` harvest, the dispatch's poll, the partial-attach probe and the
lost-shard probe all apply the rules here."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from .sim_batch_contract import BATCH_WAITING_STATES, BatchError
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig, _ShardManifest

#: Waits before each retry of a failed map write that records a launch.
_PUBLISH_BACKOFF_S = (0.1, 0.5)
#: ``SimError.code`` when that write keeps failing.
BATCH_LAUNCH_RECORD_CODE = "batch_launch_record_failed"
#: States of a job still at work: a re-attach that fails beside one keeps it.
_AT_WORK_STATES = (*BATCH_WAITING_STATES, "pending")


class JobStillAtWork(BatchError):
    """A lost shard whose job was last seen at work: it is never replaced."""


def observed_state(status: dict[str, Any] | None) -> str:
    """The state a ``status.json`` read supplied, ``""`` when it supplied
    none -- normalised as the poll does, so every reader agrees on it."""
    return str((status or {}).get("state") or "")


def publish_launch(path: str, document: dict[str, Any], job_id: str) -> None:
    """Write the map that first records ``job_id`` as launched. A write that
    keeps failing is an error, not a warning: the old map would let a later
    ``--resume`` pay for the same units again."""
    from . import sim_batch_shard_map  # deferred: it imports sim_batch

    for delay in (*_PUBLISH_BACKOFF_S, None):
        try:
            sim_batch_shard_map._publish_batch_json(path, document)
            return
        except OSError as exc:
            if delay is None:
                raise SimError(
                    f"batch job {job_id} was observed, so it is paid for and "
                    f"may still be running, but {path} could not record it as "
                    f"launched: {exc}. Before any further --resume, make the "
                    'file writable and, in this job\'s entry, set "state" to '
                    f'"launched" and "{sim_batch_shard_map.UNSTARTED_WAITED_FIELD}"'
                    " to null; an unedited map can submit its units again",
                    code=BATCH_LAUNCH_RECORD_CODE,
                ) from exc
            time.sleep(delay)


def record_observed_launch(manifest: _ShardManifest, index: int) -> None:
    """Move shard ``index`` to ``launched`` and make sure the map on disk says
    so. The transition is kept in memory only once it has been written."""
    from . import sim_batch_shard_map  # deferred: it imports sim_batch

    key = str(index)
    with manifest._lock:
        entry = manifest._entries.get(key, manifest.prior.get(key))
        if entry is None:
            return
        advanced = sim_batch_shard_map.advance_entry(entry, "launched")
        if advanced is None and not manifest.unsaved:
            return  # already launched, and no write of the map has failed
        entries = {**manifest._entries, key: advanced or entry}
        document = sim_batch_shard_map.map_document(manifest, entries)
        publish_launch(manifest.path, document, str(entry["job_id"]))
        manifest._entries, manifest.unsaved = entries, False


def _probe_state(config: BatchConfig, job_id: str) -> str:
    """One best-effort read of the job's state, ``""`` when it supplies none."""
    from .sim_batch import _read_status, _run_subprocess  # it imports this

    try:
        status = _read_status(config, job_id, _run_subprocess)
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


def lost_shard_error(
    exc: BatchError,
    config: BatchConfig,
    job_id: str,
    manifest: _ShardManifest | None,
    index: int | None,
) -> BatchError:
    """The error a lost shard raises. ``manifest`` is the shard map of a
    re-attach, ``None`` for a fresh submit. On a re-attach the state the probe
    reads is recorded like any other, and a job that probe -- or, when it
    reads nothing, the harvest -- saw at work makes the error
    :class:`JobStillAtWork`."""
    state = seen = _probe_state(config, job_id)
    if manifest is not None and index is not None:
        if state:
            record_observed_launch(manifest, index)
        if state == "interrupted":
            manifest.mark_interrupted(index)
        seen = state or str(manifest.probed.get(job_id) or "")
    kind = JobStillAtWork if seen in _AT_WORK_STATES else BatchError
    return kind(
        f"shard {index}: {exc.detail}{_remote_state_note(config, job_id, state)}",
        code=exc.code,
        recovery_hint=exc.recovery_hint,
    )
