"""What a ``batch`` ``--resume`` keeps from an earlier run, and how the
harvest's corners reach the checkpoint.

Even a run without ``--resume`` keeps ``<artifacts_dir>/batch-shards.json``
(#3896). Before the resumed dispatch is planned, the harvest
(:mod:`sim_batch_harvest`, re-exported here) collects the terminal jobs
through the attach path and this module records their corners in the
checkpoint (#5775). Dispatch then covers only the outstanding units.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import Any

from . import sim_batch, sim_batch_reuse
from .sim_batch_harvest import HARVEST_MAX_CONCURRENT as HARVEST_MAX_CONCURRENT
from .sim_batch_harvest import harvest_resume_shards as harvest_resume_shards
from .sim_batch_resume_map import (
    merge_resume_environment as merge_resume_environment,
)
from .sim_batch_resume_map import reused_unnamed_job

#: Diagnostic codes of a ``batch`` corner that never ran: a lost Spot shard,
#: a job that failed or was stopped by the harness, or a poll that gave up
#: while the job may still be running (``sim_batch._unrun_corner_report``).
UNRUN_BATCH_CODES = frozenset(
    {
        "lost_shard",
        "batch_launch_credentials",
        "batch_job_failed",
        "batch_job_timeout",
        "batch_poll_timeout",
        "batch_job_interrupted",
    }
)


#: Every code that marks a unit that never started: the synthesized batch ones
#: above plus the budget, orphan and fail-fast-probe ones, i.e. the "Units that
#: never ran" block of ``sim.DIAGNOSTIC_CODES``. Resume excludes all these
#: codes. The lost-corner count uses only the synthesized batch codes above.
NEVER_RAN_CODES = UNRUN_BATCH_CODES | frozenset(
    {"budget_exceeded", "orphaned", "timeout_budget_unreachable"}
)

#: The never-ran codes a *worker* reports for a unit it skipped itself: the
#: sweep's wall-clock budget ran out, its launcher exited, or the fail-fast
#: probe aborted the grid. The client synthesizes the rest of
#: ``NEVER_RAN_CODES`` (``UNRUN_BATCH_CODES``) for a shard that never returned.
WORKER_SKIP_CODES = NEVER_RAN_CODES - UNRUN_BATCH_CODES


def _is_unrun_batch_corner(corner: dict[str, Any]) -> bool:
    """True when a corner report is a synthesized batch one (never ran)."""
    return any(diag["code"] in UNRUN_BATCH_CODES for diag in corner["diagnostics"])


def _split_unrun(corners: list[dict[str, Any]]) -> tuple[int, list[str]]:
    """``(lost, worker_skips)`` over ``corners``: the count the batch backend
    reported as unrun, and one code per corner the worker skipped itself
    (issue #10998); a corner with several takes the first alphabetically."""
    lost = 0
    worker_skips: list[str] = []
    for corner in corners:
        codes = {diag["code"] for diag in corner["diagnostics"]}
        lost += bool(codes & UNRUN_BATCH_CODES)
        skipped = codes & WORKER_SKIP_CODES
        if skipped:
            worker_skips.append(min(skipped))
    return lost, worker_skips


def reused_units(pre_completed: dict[str, dict[str, Any]]) -> int:
    """Count earlier results, excluding reports synthesized for held units."""
    return sum(not _is_unrun_batch_corner(corner) for corner in pre_completed.values())


def _corner_ran(corner: dict[str, Any]) -> bool:
    """Whether the worker ran this corner, including a run that errored."""
    return not any(diag["code"] in NEVER_RAN_CODES for diag in corner["diagnostics"])


def _record_batch_checkpoint(
    checkpoint: Any,
    backend: str,
    corners_new: list[dict[str, Any]],
    engine_version: Any,
    remote_environment: dict[str, Any] | None = None,
    *,
    persist: bool = True,
) -> None:
    """Record a ``batch`` run's returned corner reports into the checkpoint.

    Issue #3367: `_run_batch` collects a shard's reports in one ``report.json``,
    so record the returned set after dispatch. A corner with a diagnostic in
    ``NEVER_RAN_CODES`` stays out of the checkpoint. A corner that ran and
    errored is recorded as locally. A no-op without a checkpoint or off ``batch``.

    The ran corners go into the checkpoint through one `record_many` call
    (issue #9507): the whole set is in hand, and each per-corner `record`
    would rewrite every record so far, which made a large `--resume`
    campaign quadratic in its unit count. A harvest records each collected
    shard's corners as it is collected (issue #11772), one call per shard --
    never per corner -- and the whole set once more when it is done.

    ``remote_environment`` (issue #10653) is the job blocks these corners came
    from; the model-library hash each reports is kept beside its corners.
    Without ``persist`` (a resume's final subset, issue #10546) the file stays
    paired with the last receipt: all of this is noted in memory only."""
    if checkpoint is None or backend != "batch":
        return
    if reused_unnamed_job(checkpoint.directory, remote_environment):
        checkpoint.request_sha256 = None  # their request is unknown (#11034)
    checkpoint.record_many(
        [
            (corner["corner_id"], corner)
            for corner in corners_new
            if _corner_ran(corner)
        ],
        engine_version,
        sim_batch_reuse.worker_models_lib_by_corner(remote_environment),
        persist=persist,
    )


def _record_collected(
    checkpoint: Any,
    result: tuple[list[dict[str, Any]], str | None, dict[str, Any] | None, int],
    fleet_entry: dict[str, Any] | None,
) -> None:
    """The harvest's ``on_collected``: one shard's corners as soon as its
    outputs are collected (issue #11772), so a session stopped part-way
    through the harvest does not download that shard again. Its own job
    block, as the ``fleet[]`` slot it keeps, says which library ran them."""
    corners, engine_version, _environment, _index = result
    _record_batch_checkpoint(
        checkpoint,
        "batch",
        corners,
        engine_version,
        {"fleet": [fleet_entry]} if fleet_entry is not None else None,
    )


def harvest_resume_shard_map(
    *,
    artifacts_dir: str,
    corner_points: list[sim_batch.CornerPoint],
    request: dict[str, Any],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    checkpoint: Any,
    pre_completed: dict[str, dict[str, Any]],
) -> tuple[str | None, dict[str, Any] | None]:
    """Harvest the retained shard map into the live checkpoint (so an
    interrupted resumed run keeps the corners) and ``pre_completed`` (so
    ``dispatch_points`` shrinks and ``resume: reused N`` counts them). Return
    the harvested engine version and remote environment, ``(None, None)`` when
    there is neither. Only a failed lookup holds a shard's units for later.

    Without ``--resume`` a sharded run persists no checkpoint, so this -- not
    ``checkpoint.json`` -- is what makes ``environment.remote.resumable:
    true`` satisfiable by ``--resume`` alone.

    Each shard is recorded into the checkpoint as the harvest collects it
    (issue #11772), then the whole set once more with the engine version the
    map order settles on."""
    held: dict[str, dict[str, Any]] = {}
    corners, engine_version, environment = harvest_resume_shards(
        artifacts_dir=artifacts_dir,
        corner_points=corner_points,
        request=request,
        netlist_path=netlist_path,
        timeout_s=timeout_s,
        keep_artifacts=keep_artifacts,
        want_waveforms=want_waveforms,
        measurements_spec=measurements_spec,
        request_dir=request_dir,
        fingerprint=checkpoint.fingerprint,
        known=frozenset(pre_completed),
        held=held,
        run=getattr(checkpoint, "keyed_by", None),
        on_collected=partial(_record_collected, checkpoint),
    )
    pre_completed.update(held)
    if not corners:
        return None, environment
    _record_batch_checkpoint(checkpoint, "batch", corners, engine_version, environment)
    pre_completed.update(
        {corner["corner_id"]: corner for corner in corners if _corner_ran(corner)}
    )
    return engine_version, environment


def maybe_harvest_resume_shards(
    *,
    resume: bool | None,
    backend: str,
    checkpoint: Any,
    dry_run: bool,
    submit_only: bool,
    attach_job_id: str | None,
    **harvest_kwargs: Any,
) -> tuple[str | None, dict[str, Any] | None]:
    """``_run_sim_corners``'s whole resume-harvest step (issue #5775): with
    ``--resume`` on the batch backend -- never for ``--attach`` (the
    explicit re-attach form), ``--submit-only`` (refused with ``--resume``
    before any S3 write) or ``--dry-run`` (which must not touch S3 at all)
    -- harvest the retained shard map into the checkpoint and return the
    harvested engine version and remote environment; otherwise ``(None, None)``."""
    if not (
        resume
        and backend == "batch"
        and checkpoint is not None
        and not dry_run
        and not submit_only
        and attach_job_id is None
    ):
        return None, None
    return harvest_resume_shard_map(checkpoint=checkpoint, **harvest_kwargs)


def resume_hosts(
    hosts: int, corner_points: Sequence[Any], dispatch_points: Sequence[Any]
) -> int:
    """Cap hosts when reuse shrinks the dispatch (#6685). Preserve validation
    against the full request on a fresh run. An empty dispatch needs no cap."""
    if 0 < len(dispatch_points) < len(corner_points):
        return min(hosts, len(dispatch_points))
    return hosts


def reassemble_corners(
    resume: bool,
    points: Sequence[Any],
    fresh: list[dict[str, Any]],
    completed: dict[str, dict[str, Any]],
    remote_environment: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """On resume, merge fresh and checkpointed reports in request order.

    Lost batch shards supply a synthesized report per point. Every requested
    point is therefore covered. A fresh run uses the backend's original order,
    including remote reports that this process does not reconcile locally.
    """
    if not resume:
        return fresh
    by_id = {**completed, **{corner["corner_id"]: corner for corner in fresh}}
    # With a complete report under distinct older worker IDs there are no
    # checkpoint rows to merge. Keep the worker's labels and reported order.
    remote = remote_environment or {}
    if (
        remote.get("provider") == "aws-batch-fleet"
        and remote.get("job_id")
        and remote.get("state") == "done"
        and not completed
        and len(by_id) == len(fresh) == len(points)
        and by_id.keys().isdisjoint(point.corner_id for point in points)
    ):
        return fresh
    return [by_id[point.corner_id] for point in points]
