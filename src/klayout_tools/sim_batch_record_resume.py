"""The completion-record step of a ``batch`` ``--resume``, split out of
:func:`sim_batch_complete.reuse_or_harvest` to keep that function within its
complexity budget (issue #11689).

A finished sweep's ``batch-complete.json`` supplies every corner offline, so
nothing is submitted. A record that ``--resume --retry-errored`` re-opened
(:mod:`sim_batch_errored_retry`) lacks those units' corners: the rest is reused
the same way, the re-opened ones stay outstanding, and the caller goes on to
harvest the retained shard map for them and to dispatch what it does not find.
The record's jobs stay listed in the merged ``fleet[]``.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from ._broken_pipe import print_diagnostic

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch_instance_refresh import Refresh
    from .sim_batch_netlist import BatchNetlist
    from .sim_checkpoint_file import _Checkpoint
    from .sim_corner_point import CornerPoint


class ReusedRecord(NamedTuple):
    """What a completion record supplied to a resume: its engine version,
    provenance and history, and how many units it leaves unsettled -- re-opened
    by a retry or a worker skip that no longer binds (``0`` for a record that
    settles the whole sweep)."""

    version: str | None
    remote: dict[str, Any] | None
    history: dict[str, Any] | None
    reopened: int


def prepare(
    *,
    retry_errored: bool,
    dry_run: bool,
    checkpoint: _Checkpoint | None,
    artifacts_dir: str,
    corner_points: list[CornerPoint],
    pre_completed: dict[str, dict[str, Any]],
    refresh: Refresh | None = None,
    **resume_kwargs: Any,
) -> tuple[str | None, dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    """Recover earlier results, select retries, and capture their report fields.
    With ``refresh`` (issue #12613) the run has to be a completed one's replay:
    anything else is refused before a recovery file is read or removed."""
    from .sim_batch_complete import reuse_or_harvest
    from .sim_batch_errored_retry import environment, record_error, reopen
    from .sim_batch_history import REDISPATCH
    from .sim_checkpoint_file import CheckpointWriteError

    if refresh is not None:
        refresh.require_replay(
            bool(resume_kwargs["resume"])
            and resume_kwargs["backend"] == "batch"
            and resume_kwargs["attach_job_id"] is None
            and checkpoint is not None
            and not (dry_run or resume_kwargs["submit_only"])
        )
    try:
        version, remote, record = reuse_or_harvest(
            retry_errored=retry_errored,
            dry_run=dry_run,
            checkpoint=checkpoint,
            artifacts_dir=artifacts_dir,
            corner_points=corner_points,
            pre_completed=pre_completed,
            refresh=refresh is not None,
            **resume_kwargs,
        )
        selected = reopen(
            retry_errored,
            dry_run,
            pre_completed,
            checkpoint,
            corner_points,
            harvested=remote,
        )
    except CheckpointWriteError as exc:
        if retry_errored:
            raise record_error(exc.filename, exc, "checkpoint") from exc
        raise
    offline = _note_offline_replay(record, selected, len(corner_points), artifacts_dir)
    history = record.history if record else None
    if record is not None and not offline:
        # Units are dispatched, so this is the run's next round (#10610).
        history = {**(history or {}), REDISPATCH: True}
    return version, remote, history, environment(retry_errored, selected, checkpoint)


def plan_record(
    path: str,
    has_map: bool,
    resume_subset: bool,
    request_sha256: str | None,
    corner_points: Sequence[CornerPoint],
    checkpoint: _Checkpoint | None,
) -> tuple[bool, bool]:
    """``(write, receipt_limits)`` for :func:`sim_batch_complete.finish`:
    whether to write the completion record at ``path``, and whether a corner
    stopped by an execution limit leaves it to the last job's receipt instead:
    this record ignores those limits, the receipt checks them.

    A record still there is the one this run replayed (a fresh run discards it
    first). It is rewritten only if it is an older one with skips now retried
    (#10610) or one ``--retry-errored`` re-opened (#11689). A retried sweep's
    record is written even for a timed-out retry: no second billing."""
    from .sim_batch_errored_retry import record_lacks_units, recorded_attempts
    from .sim_batch_legacy_skips import holds_skips

    reopened = record_lacks_units(path, {point.corner_id for point in corner_points})
    retried = bool(recorded_attempts(checkpoint))
    new = has_map or ((resume_subset or retried) and request_sha256 is not None)
    write = holds_skips(path) or reopened or (new and not os.path.isfile(path))
    return write, not (has_map or reopened or retried)


def reuse_record(
    artifacts_dir: str,
    checkpoint: _Checkpoint,
    corner_points: list[CornerPoint],
    netlist_sha: str | None,
    pre_completed: dict[str, dict[str, Any]],
    harvest_kwargs: dict[str, Any],
    *,
    retry_errored: bool,
) -> ReusedRecord | None:
    """Load the completion record under ``artifacts_dir`` into
    ``pre_completed`` and the checkpoint. ``None`` when there is none (an
    unsharded run's partial checkpoint is then prepared as before), or when a
    shard map newer than the record's worker skips has to be harvested first
    (:func:`sim_batch_legacy_skips.restore_record`, #10610). A record is
    admitted by :func:`sim_batch_complete.load`: every unit it covers, or
    re-opened by a retry, belongs to this sweep."""
    from . import sim_batch, sim_batch_complete, sim_batch_shards  # deferred
    from .sim_batch_legacy_skips import discard_checkpoint_skips, restore_record

    path = sim_batch_complete.record_path(artifacts_dir)
    discard_checkpoint_skips(pre_completed, checkpoint)
    loaded = sim_batch_complete.load(
        path,
        checkpoint.fingerprint,
        corner_points,
        netlist_sha,
        harvest_kwargs["request"],
    )
    if loaded is None:
        map_path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
        if not retry_errored and not os.path.isfile(map_path):
            sim_batch_shards.prepare_unsharded_checkpoint(
                pre_completed, checkpoint, corner_points
            )
        return None
    corners, engine_version, remote, history, libraries, inits, attempts = loaded
    # The record is rewritten before the checkpoint. If its flush failed,
    # an older checkpoint can still contain the superseded result.
    reopened_units = attempts.keys() - corners.keys()
    current = {
        unit
        for unit in reopened_units
        if unit in pre_completed
        and checkpoint.retried_units.get(unit) == attempts[unit]
    }
    for unit in reopened_units - current:
        pre_completed.pop(unit, None)
        checkpoint.completed.pop(unit, None)
    # A completed retry may be newer than the record. Keep its worker
    # evidence alongside the record's evidence for all the other corners.
    libraries = libraries | {
        unit: value
        for unit, value in checkpoint.worker_models_lib.items()
        if unit in current
    }
    inits = inits | {
        unit: value
        for unit, value in checkpoint.worker_ngspice_init.items()
        if unit in current
    }
    checkpoint.retried_units = attempts
    restored = restore_record(
        path,
        (corners, engine_version, remote, history, libraries, inits),
        pre_completed,
        checkpoint,
        corner_points,
        harvest_kwargs,
    )
    if restored is None:
        return None
    unsettled = len(corner_points) - len(corners.keys() & pre_completed.keys())
    if unsettled:
        print_diagnostic(
            f"klt sim: --resume reused {len(corner_points) - unsettled} of "
            f"{len(corner_points)} unit(s) of a completed run from {path}; "
            f"{unsettled} re-opened or skipped unit(s) stay outstanding"
        )
    return ReusedRecord(*restored, unsettled)


def _note_offline_replay(
    record: ReusedRecord | None, retried: list[str], count: int, artifacts_dir: str
) -> bool:
    """Report a full replay only after retry selection is complete."""
    if record is None or record.reopened or retried:
        return False
    from .sim_batch_complete import record_path

    print_diagnostic(
        f"klt sim: --resume reused all {count} unit(s) of a completed run "
        f"from {record_path(artifacts_dir)}; nothing submitted"
    )
    return True


def _harvest_receipt(
    artifacts_dir: str,
    checkpoint: _Checkpoint,
    pre_completed: dict[str, dict[str, Any]],
    **job_kwargs: Any,
) -> tuple[str | None, dict[str, Any] | None]:
    """Keep harvested receipt results before choosing new work or retiring the job."""
    from .sim_batch_resume import _corner_ran, _record_batch_checkpoint
    from .sim_batch_resume_receipt import collect_before_retry
    from .sim_batch_shards import stopped_by_limit

    # A checkpoint that already held every corner cannot say how its job ended.
    full = all(p.corner_id in pre_completed for p in job_kwargs["corner_points"])
    result = collect_before_retry(
        artifacts_dir=artifacts_dir, completed=pre_completed, **job_kwargs
    )
    if result is None:
        return None, None
    corners, version, remote = result
    ran = {corner["corner_id"]: corner for corner in corners if _corner_ran(corner)}
    # A previous plain resume could have included a limit-stopped corner in
    # this paid job. Use its newer result before considering that corner again.
    missing = ran.keys() - pre_completed.keys()
    new = {
        unit: corner
        for unit, corner in ran.items()
        if unit in missing or stopped_by_limit(pre_completed[unit])
    }
    remote = {**(remote or {}), "corner_ids": list(ran), "resumed": True}
    # A ceiling kill still affects the verdict when this invocation recovered
    # new corners from it, or replays a full checkpoint's job. Confirming part
    # of a partial checkpoint does not.
    if "recovered_corners" in remote and not full:
        remote["recovered_corners"] = len(missing)
    _record_batch_checkpoint(checkpoint, "batch", list(new.values()), version, remote)
    pre_completed.update(new)
    return version, {"fleet": [remote]}


def harvest_after_record(
    *,
    record: ReusedRecord | None,
    retry_errored: bool,
    batch_netlist: BatchNetlist | None,
    resume: bool | None,
    backend: str,
    checkpoint: _Checkpoint | None,
    dry_run: bool,
    submit_only: bool,
    attach_job_id: str | None,
    artifacts_dir: str,
    corner_points: list[CornerPoint],
    pre_completed: dict[str, dict[str, Any]],
    **job_kwargs: Any,
) -> tuple[str | None, dict[str, Any] | None, ReusedRecord | None]:
    """Harvest retained jobs before selecting which units still need dispatch."""
    from . import sim_batch_resume
    from .sim_batch_errored_retry import retryable

    contested: frozenset[str] = frozenset()
    if retry_errored and checkpoint is not None:
        contested = retryable(pre_completed, checkpoint.retried_units)
    version, environment = sim_batch_resume.maybe_harvest_resume_shards(
        resume=resume,
        backend=backend,
        checkpoint=checkpoint,
        dry_run=dry_run,
        submit_only=submit_only,
        attach_job_id=attach_job_id,
        artifacts_dir=artifacts_dir,
        corner_points=corner_points,
        pre_completed=pre_completed,
        contested=contested,
        **job_kwargs,
    )
    # A plain resume of a retried sweep keeps a full checkpoint
    # (`prepare_unsharded_checkpoint`), so its job is read here as well.
    retried_full = (
        resume
        and backend == "batch"
        and attach_job_id is None
        and checkpoint is not None
        and bool(checkpoint.retried_units)
        and all(point.corner_id in pre_completed for point in corner_points)
    )
    if (
        checkpoint is not None
        and not dry_run
        and (
            retried_full
            or retry_errored
            and (pre_completed or record is not None or checkpoint.retried_units)
        )
    ):
        receipt_version, receipt_env = _harvest_receipt(
            artifacts_dir,
            checkpoint,
            pre_completed,
            corner_points=corner_points,
            batch_netlist=batch_netlist,
            **job_kwargs,
        )
        version = receipt_version or version
        environment = sim_batch_resume.merge_resume_environment(
            environment, receipt_env
        )
    return carry(record, version, environment)


def carry(
    record: ReusedRecord | None,
    version: str | None,
    environment: dict[str, Any] | None,
) -> tuple[str | None, dict[str, Any] | None, ReusedRecord | None]:
    """What ``reuse_or_harvest`` returns once its harvest ran: ``(version,
    environment, history)`` unchanged without a re-opened record; otherwise
    the record's engine version when the harvest brought none, and its jobs
    ahead of the harvested and dispatched ones in one ``fleet[]``, as a live
    shard map's are. Its history is carried into the new round."""
    if record is None:
        return version, environment, None
    from .sim_batch_resume import merge_resume_environment  # deferred

    remote = record.remote
    if remote is not None and "fleet" not in remote and remote.get("job_id"):
        remote = {**remote, "fleet": [remote]}
    return (
        version or record.version,
        merge_resume_environment(remote, environment),
        record,
    )
