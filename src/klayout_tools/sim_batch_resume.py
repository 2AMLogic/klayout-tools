"""Harvest retained batch shards before computing the ``--resume`` dispatch.

Terminal jobs are collected through attach and checkpointed (#3896, #5775)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

from . import sim_batch, sim_batch_resume_status, sim_batch_reuse, sim_batch_shard_map
from . import sim_batch_init_lines as init_lines
from . import sim_batch_legacy_fingerprint as legacy
from ._broken_pipe import print_diagnostic
from .sim_batch_corner_recovery import SUBMISSION_FIELD
from .sim_batch_failure import UNUSABLE_OUTPUT_CODES
from .sim_batch_launch_fields import set_shared_selection
from .sim_batch_launch_seen import (
    _AT_WORK_STATES,
    JobStillAtWork,
    _probe_state,
    publish_shard_map,
)
from .sim_batch_resume_map import (
    _entry_index,
    _mark_map_collected,
    held_corners,
    observe_resume_state,
    reused_unnamed_job,
)
from .sim_batch_resume_map import (
    merge_resume_environment as merge_resume_environment,
)
from .sim_batch_resume_status import (
    _reattach_notice,
    _skip_notice,
    expired_interruption,
    terminal_resume_status,
)
from .sim_batch_shards import load_resume_shard_map
from .sim_batch_submit_plan import verify_corner_location
from .sim_batch_worker_skips import WORKER_SKIP_CODES, reusable_reports

#: Diagnostic codes of a ``batch`` corner that never ran: a lost Spot shard, a
#: job that failed or was stopped, or a poll that gave up while it may still run.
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


#: Resume excludes losses and worker skips; only losses count as lost corners.
NEVER_RAN_CODES = UNRUN_BATCH_CODES | WORKER_SKIP_CODES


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
    """Count earlier results, excluding held units and carried-forward skips."""
    return sum(map(_corner_ran, pre_completed.values()))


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
    inits: dict[str, Any] | None = None,
) -> None:
    """Record a ``batch`` run's returned corner reports into the checkpoint.

    Issue #3367: `_run_batch` collects a shard's reports in one ``report.json``,
    so record the returned set after dispatch. A corner with a diagnostic in
    ``NEVER_RAN_CODES`` stays out; one that ran and errored is recorded as
    locally. A no-op without a checkpoint or off ``batch``.

    One `record_many` call (#9507): per-corner `record` writes are quadratic.

    ``remote_environment`` is the job blocks these corners came from, for each
    one's library hash (#10653) and observed init (#11663; ``inits`` replaces
    that). Without ``persist`` (a resume's final subset, #10546): memory only."""
    if checkpoint is None or backend != "batch":
        return
    if inits is None:
        inits = sim_batch_reuse.worker_ngspice_init_by_corner(remote_environment)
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
        inits,
        persist=persist,
    )


# A harvest's status probe re-reads an unreadable status this many times,
# pausing between attempts (zero in tests; #7115).
_STATUS_READ_ATTEMPTS = 3
_STATUS_READ_BACKOFF_S = 2.0


def _shard_status(config: sim_batch.BatchConfig, job_id: str) -> dict[str, Any] | None:
    """A shard job's remote ``status.json``, re-read a small fixed number of
    times when a read fails (issue #7115) -- ``None`` only when every
    attempt fails (an unreadable status is "unknown", never an error)."""
    for attempt in range(_STATUS_READ_ATTEMPTS):
        if attempt:
            time.sleep(_STATUS_READ_BACKOFF_S)
        try:
            status = sim_batch._read_status(config, job_id, sim_batch._run_subprocess)
        except Exception:
            status = None
        if status is not None:
            return status
    return None


def _collect_resume_entry(
    entry: dict[str, Any],
    config: sim_batch.BatchConfig,
    by_id: dict[str, Any],
    known: frozenset[str] | set[str],
    *,
    probed: dict[str, str | None],
    publish_map: Callable[[str], None],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    artifacts_dir: str,
    request: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    held: dict[str, dict[str, Any]],
    replacement_jobs: set[str],
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None, int] | None:
    """Probe outstanding shards and publish observed launches before collection.
    Harvest terminal jobs without waiting or launching. Record missing, reclaimed
    and unusable-output jobs for grouped replacement; hold the units of any other
    shard that could not be probed or collected. A shard that came back with no
    remote block is neither: it is left for the dispatch."""
    if entry.get("state") in {"pending", "submitted"}:
        # Never launched: nothing to read or harvest (a `pending` shard has not
        # even uploaded its job, #8441). Launching is the dispatch's decision
        # (`launch_if_unlaunched`): same partition, same submitted job id.
        return None
    unit_ids = sim_batch_shard_map.recorded_units(entry)
    if unit_ids is None or any(unit not in by_id for unit in unit_ids):
        _skip_notice(entry, "shard grouping not recoverable")
        return None
    if all(unit in known for unit in unit_ids):
        return None
    job_id = str(entry["job_id"])
    points = [by_id[unit] for unit in unit_ids]
    try:
        status = terminal_resume_status(
            config, entry, probed, publish_map, replacement_jobs, _shard_status
        )
        if status is None:
            return None
        result = sim_batch._run_batch_job(
            config=config,
            job_id=job_id,
            corner_points=points,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            request=request,
            measurements_spec=measurements_spec,
            explicit_points=points,
            request_dir=request_dir,
            attach=True,
            runner=sim_batch_resume_status.reusing_status(status, job_id),
            recorded_submission=entry.get(SUBMISSION_FIELD),
            attach_target=os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME),
        )
    except sim_batch.BatchError as exc:
        _reattach_notice(job_id, exc)
        state = probed.get(job_id)
        if not state:
            # Check what the job is doing now, including after a failed lookup.
            state = _probe_state(config, job_id)
            observe_resume_state(entry, state, probed, publish_map)
        expired = state == "interrupted" and expired_interruption(config, entry)
        # A job the fleet still lists is not gone, whatever its status says.
        at_work = state in _AT_WORK_STATES or isinstance(exc, JobStillAtWork)
        gone = exc.code == sim_batch.BATCH_UNKNOWN_JOB_CODE and (expired or not at_work)
        if gone or exc.code in UNUSABLE_OUTPUT_CODES:
            replacement_jobs.add(job_id)
        else:
            lost = [point for point in points if point.corner_id not in known]
            held.update(held_corners(lost, measurements_spec, exc))
        return None
    try:
        corners, engine_version, environment = sim_batch._require_shard_environment(
            result
        )
    except sim_batch.BatchError as exc:
        _reattach_notice(job_id, exc)
        return None
    return corners, engine_version, environment, _entry_index(entry)


def _report_harvest(
    corners_out: list[dict[str, Any]], harvested_indexes: list[int], path: str
) -> None:
    """One stderr line for a non-empty harvest. ``harvested_indexes`` names the
    entries whose corners ran, so it agrees with the unit count: a terminally
    failed shard's unrun corners are neither counted nor named."""
    if not corners_out:
        return
    ran = sum(1 for corner in corners_out if _corner_ran(corner))
    if ran:
        print_diagnostic(
            f"klt sim: --resume harvested {ran} already-completed "
            f"unit(s) from {len(harvested_indexes)} shard(s) of {path}"
        )


def harvest_resume_shards(
    *,
    artifacts_dir: str,
    config: sim_batch.BatchConfig | None = None,
    corner_points: list[sim_batch.CornerPoint],
    request: dict[str, Any],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    fingerprint: str,
    known: frozenset[str] | set[str],
    held: dict[str, dict[str, Any]] | None = None,
    run: Any = None,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """Collect terminal shards before dispatch (#5775).

    Probe each launched job, retrying unreadable status (#7115). Leave pending
    and submitted jobs for dispatch. Record probe results to keep running groups
    intact (#10613) and persist observed launches before collection (#10670).
    Attach to terminal jobs without waiting or launching. A failed lookup or
    collection adds loss reports to ``held`` for this invocation only.

    Return corners, engine version and fleet provenance in map order. Only
    shards with executed corners contribute provenance, possibly ``None``; a
    held shard keeps a ``None`` slot. Checkpointing filters out unrun corners.
    Nothing found returns ``([], None, None)``, but legacy adoption is
    reported even with no collected shards. A mismatched request raises
    ``batch_shard_manifest``, which ``run`` (a ``RunFingerprint``) only words.
    """
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    loaded = load_resume_shard_map(path, fingerprint, request, run=run)
    if loaded is None:
        return [], None, None
    document, entries, hosts = loaded
    adoption = legacy.recorded_adoption(document, path, fingerprint)
    config = config or sim_batch.resolve_batch_config(
        request,
        corner_count=len(corner_points),
        timeout_s=timeout_s,
        check_budget_ceiling=False,
    )
    verify_corner_location(path, document, request, config, "--resume")
    by_id = {point.corner_id: point for point in corner_points}
    probed: dict[str, str | None] = {}
    replacement_jobs: set[str] = set()
    held = {} if held is None else held
    publish_map = partial(publish_shard_map, path, document)
    recovered = sim_batch_shard_map.recover_legacy_units(entries, corner_points, hosts)
    corners_out: list[dict[str, Any]] = []
    engine_version: str | None = None
    harvested_indexes: list[int] = []
    fleet: list[dict[str, Any] | None] = []
    collected_indexes: list[int] = []
    for entry in sorted(entries, key=_entry_index):
        held_before = len(held)
        outcome = _collect_resume_entry(
            entry,
            config,
            by_id,
            init_lines.settled_units(adoption, known),
            probed=probed,
            publish_map=publish_map,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            request=request,
            measurements_spec=measurements_spec,
            request_dir=request_dir,
            held=held,
            replacement_jobs=replacement_jobs,
        )
        if outcome is None:
            if len(held) > held_before:
                fleet.append(None)  # a lost shard keeps its fleet[] slot
            continue
        corners, entry_engine_version, environment, index = outcome
        # Verify first: it would report a skip dropped below as unverified.
        corners = legacy.verified_entry(
            adoption, outcome[:3], entry, by_id, measurements_spec, replacement_jobs
        )
        corners = reusable_reports(
            corners, entry["job_id"], config, request, timeout_s, replacement_jobs
        )
        corners_out.extend(corners)
        if any(_corner_ran(corner) for corner in corners):
            harvested_indexes.append(index)
            fleet.append(
                sim_batch._mark_resumed(
                    (corners, entry_engine_version, environment), True
                )[2]
            )
        if entry_engine_version is not None:
            engine_version = entry_engine_version
        # Only a shard whose outputs were actually collected is marked
        # collected -- exactly the fleet's own `_mark_collected` rule -- so a
        # terminally failed job stays outstanding for the dispatch (its
        # corners come back unrun and are filtered by the caller).
        if environment is None or not environment.get("client_collected_at"):
            continue
        collected_indexes.append(index)
    if collected_indexes or recovered or probed:
        # What the probe read rides the same write for the dispatch (#10613).
        document[sim_batch_shard_map.PROBED_KEY] = probed
        document[sim_batch_shard_map.REPLACEMENT_JOBS_KEY] = sorted(replacement_jobs)
        _mark_map_collected(path, document, collected_indexes)
    _report_harvest(corners_out, harvested_indexes, path)
    # An adoption is reported however many shards this harvest collected.
    block = legacy.harvested_block(adoption)
    if not fleet:
        return corners_out, engine_version, block or None
    harvested = {"fleet": fleet, **block}
    set_shared_selection(harvested, fleet)
    return corners_out, engine_version, harvested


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
    there is neither. A failed lookup or collection holds a shard's units.

    Without ``--resume`` a sharded run persists no checkpoint, so this -- not
    ``checkpoint.json`` -- is what makes ``environment.remote.resumable:
    true`` satisfiable by ``--resume`` alone.
    """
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
    )
    pre_completed.update({**held, **pre_completed})  # holds no reused result
    init_lines.drop_set_aside(environment, corners, pre_completed, checkpoint)
    if not corners:
        return None, environment
    _record_batch_checkpoint(checkpoint, "batch", corners, engine_version, environment)
    # Not _corner_ran: a skip `reusable_reports` kept is still held by its limit,
    # so it stays out of this dispatch (and out of the checkpoint, above).
    pre_completed.update(
        {c["corner_id"]: c for c in corners if not _is_unrun_batch_corner(c)}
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
