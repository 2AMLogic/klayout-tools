"""What a fleet run and ``--resume`` record on, and read back from, the retained
shard map (``batch-shards.json``, issues #3896 and #10613), and how a resumed
dispatch groups and sizes its jobs. Split out of :mod:`sim_batch`,
:mod:`sim_batch_resume` and :mod:`sim_batch_shard_map`, which import these under
the same names, to keep those modules under their file-size ceilings."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from . import sim_batch_pdk
from .sim_batch_launch_fields import set_shared_selection
from .sim_batch_launch_seen import publish_shard_map
from .sim_errors import SimError
from .sim_remote import _lost_shard_corner

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig, BatchError, _ShardManifest
    from .sim_batch_shards import ShardFingerprint

_ShardResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


def observe_resume_state(
    entry: dict[str, Any],
    state: str,
    probed: dict[str, str | None],
    publish_map: Callable[[str], None],
) -> None:
    from .sim_batch_shard_map import advance_entry

    job_id = str(entry["job_id"])
    probed[job_id] = state or None
    if state and (launched := advance_entry(entry, "launched")):
        # A lookup, collection or later shard probe may abort.
        entry.update(launched)
        publish_map(job_id)


def _entry_index(entry: dict[str, Any]) -> int:
    """A shard map entry's index (``0`` when absent or malformed)."""
    return int(entry.get("index") or 0)


def _mark_collected(
    manifest: _ShardManifest | None, index: int, result: _ShardResult
) -> None:
    """Record a shard whose outputs were actually collected (issue #3896);
    a failed or timed-out job returns unrun corners and stays ``launched``."""
    environment = result[2]
    if manifest is not None and environment and environment.get("client_collected_at"):
        manifest.mark(index, "collected")


def _mark_map_collected(
    path: str, document: dict[str, Any], indexes: list[int]
) -> None:
    """Stamp ``collected`` on the harvested map entries, exactly as the
    fleet's own collect path would (issue #5775), so the map a resumed run
    leaves behind does not list as outstanding a shard whose outputs this
    run already took."""
    wanted = set(indexes)
    for entry in document.get("shards") or ():
        if _entry_index(entry) not in wanted:
            continue
        if entry.get("state") == "collected":
            continue
        entry["state"] = "collected"
        if not entry.get("collected_at"):
            entry["collected_at"] = datetime.now(timezone.utc).isoformat()
    publish_shard_map(path, document)


def _mark_unstarted_waited(
    manifest: _ShardManifest | None,
    index: int,
    prior: dict[str, Any] | None,
    result: _ShardResult,
) -> None:
    """Record a resumed re-attach that waited a ``launching`` shard out
    without one ``status.json`` to show (issue #10613): nothing was collected
    and no state was ever observed. A job that showed a state -- running, then
    a poll that gave up -- is never stamped, and neither is a shard in any
    other map state: a ``launched`` job was paid for, so one still queued, or
    whose status reads fail, is polled again by every later ``--resume``."""
    environment = result[2]
    if manifest is None or prior is None or environment is None:
        return
    if prior.get("state") != "launching":
        return
    if not environment.get("client_collected_at") and environment.get("state") is None:
        manifest.mark_unstarted_waited(index)


def _mark_resumed(result: _ShardResult, resumed: bool) -> _ShardResult:
    """Stamp the additive ``resumed`` flag on a shard's ``fleet[]`` entry."""
    corners, engine_version, environment = result
    if environment is not None:
        environment = {**environment, "resumed": resumed}
    return corners, engine_version, environment


def reattach_entry(
    manifest: _ShardManifest | None, index: int, points: list[Any]
) -> dict[str, Any] | None:
    """The matching prior job, unless the harvest already confirmed it missing."""
    from .sim_batch import _units_digest

    if manifest is None:
        return None
    entry = manifest.prior.get(str(index))
    if entry is None or entry["job_id"] in manifest.missing_jobs:
        return None
    return entry if entry["units_sha256"] == _units_digest(points) else None


def kept_groups(
    prior: dict[str, dict[str, Any]],
    probed: dict[str, Any],
    corner_points: list[Any],
    missing_jobs: frozenset[str] = frozenset(),
) -> tuple[list[list[Any]], list[Any]]:
    """Keep groups whose existing jobs may still be running."""
    from . import sim_batch_shard_map as shard_map

    kept: list[list[Any]] = []
    taken: set[str] = set()
    by_id = {point.corner_id: point for point in corner_points}
    for key in sorted(prior, key=int):
        entry = prior[key]
        if entry["job_id"] in missing_jobs or not shard_map.attached(entry, probed):
            continue
        points = shard_map._entry_points(entry, by_id, taken)
        if points:
            kept.append(points)
            taken.update(point.corner_id for point in points)
    return kept, [point for point in corner_points if point.corner_id not in taken]


def _missing_groups(
    manifest: _ShardManifest, points: list[Any], max_units: int | None = None
) -> tuple[list[list[Any]], list[Any]]:
    """Fit a missing job's outstanding units into one replacement when possible."""
    from .sim_batch_shard_map import recorded_units

    groups: list[list[Any]] = []
    by_id = {point.corner_id: point for point in points}
    for key in sorted(manifest.prior, key=int):
        entry = manifest.prior[key]
        if entry["job_id"] not in manifest.missing_jobs:
            continue
        units = dict.fromkeys(
            unit for unit in recorded_units(entry) or () if unit in by_id
        )
        if units and (max_units is None or len(units) <= max_units):
            groups.append([by_id.pop(unit) for unit in units])
    return groups, list(by_id.values())


def _new_job_limits(
    config: BatchConfig, unit_count: int, timeout_s: float
) -> tuple[int | None, int | None]:
    """The most units one new job may hold within both the whole-job ceiling
    and ``max_units_per_job``, and the size an opted-in split cuts to (as
    ``sim_batch._plan_job_split`` does). ``None`` where nothing bounds it."""
    from . import sim_batch

    per_job = sim_batch.assess_job_ceiling(
        unit_count=unit_count, per_unit_timeout_s=timeout_s, config=config
    )["max_units_per_job"]
    cap = config.max_units_per_job
    most = min((n for n in (cap, per_job) if n), default=None)
    split = cap is not None or config.job_ceiling_check == "split"
    return most, (cap or per_job or None) if split else None


def _assess_resumed_jobs(
    config: BatchConfig,
    shards: list[list[Any]],
    new: list[list[Any]],
    timeout_s: float,
    job_ceiling: dict[str, Any] | None,
) -> None:
    """Validate and report the largest fresh contract and actual dispatch size."""
    from . import sim_batch

    if not new:
        return
    assessment = sim_batch.assess_job_ceiling(
        unit_count=max(map(len, new)), per_unit_timeout_s=timeout_s, config=config
    )
    # A stated ``batch.job_timeout_s`` bounds every job alike: already assessed.
    if "job_unit_count" not in assessment:
        return
    if job_ceiling is not None and (
        assessment["job_bound_s"] == job_ceiling["job_bound_s"]
    ):
        return  # The caller already announced the same bound and policy result.
    if "warning" in assessment:
        per_job = assessment["max_units_per_job"]
        remedy = "a single unit does not fit: lower options.timeout_s"
        if per_job:
            # A shard still running keeps one of the hosts, and the plan is
            # assessed over every outstanding unit.
            hosts = max(
                len(shards) - len(new) + math.ceil(sum(map(len, new)) / per_job),
                math.ceil(sum(map(len, shards)) / per_job),
            )
            remedy = (
                f"set remote.hosts to at least {hosts}, or --resume again once "
                "the running shards finish"
            )
        assessment["warning"] = (
            f"--resume would submit a job of {assessment['job_unit_count']} units "
            f"bounded at {assessment['job_bound_s']:g}s, over the fleet's whole-job "
            f"ceiling of {assessment['max_job_seconds']:g}s (max_job_seconds from "
            f"{config.max_job_seconds_source}); {remedy}"
        )
        sim_batch._enforce_job_ceiling(assessment)
    if job_ceiling is None:
        return
    job_ceiling.pop("warning", None)
    for key in ("job_unit_count", "job_bound_s", "exceeds_ceiling", "warning"):
        if key in assessment:
            job_ceiling[key] = assessment[key]


def resumed_shards(
    manifest: _ShardManifest,
    corner_points: list[Any],
    hosts: int,
    config: BatchConfig | None = None,
    timeout_s: float = 0.0,
    job_ceiling: dict[str, Any] | None = None,
) -> list[list[Any]]:
    """Reserve the running groups first, then plan fresh jobs in the free slots.

    Keep each missing shard together when the available slots and job limits
    allow it. Otherwise balance all fresh units, adding slots only for an
    opted-in split (or the one job needed alongside a fully occupied fleet)."""
    from . import sim_batch

    most, cut = (None, None)
    if config is not None:
        most, cut = _new_job_limits(config, len(corner_points), timeout_s)
    kept, fresh = kept_groups(
        manifest.prior, manifest.probed, corner_points, manifest.missing_jobs
    )
    free = max(1, hosts - len(kept))
    if cut:
        free = max(free, math.ceil(len(fresh) / cut))
    replacements, rest = _missing_groups(manifest, fresh, most)
    needed = math.ceil(len(rest) / most) if most else int(bool(rest))
    if len(replacements) + needed > free:
        replacements, rest = [], fresh
    slots = free - len(replacements)
    split = sim_batch._shard_corner_points(rest, min(slots, len(rest))) if rest else []
    new = [*replacements, *split]
    shards = [*kept, *new]
    if config is not None:
        _assess_resumed_jobs(config, shards, new, timeout_s, job_ceiling)
    if job_ceiling is not None:
        job_ceiling.update(split=len(shards) > 1, effective_hosts=len(shards))
    manifest.hosts = len(shards)
    return shards


def fleet_launch_environment(
    config: BatchConfig,
    environment: dict[str, Any] | None,
    *,
    shard_count: int,
    resume: bool,
    attach_only: bool,
    interrupted: bool,
) -> dict[str, Any] | None:
    if environment is None and resume and not attach_only:
        environment = {"fleet": [None] * shard_count}
    if interrupted:
        environment = {**(environment or {}), "interrupted": True}
    if environment is None and config.max_launch_attempts is None:
        return None
    report = environment or {}
    return {
        **report,
        **config.launch_environment(
            include_concurrency=True, shards=report.get("fleet", []) if resume else None
        ),
    }


def check_late_replacement(
    config: BatchConfig, job_id: str, unit_count: int, timeout_s: float
) -> None:
    """Keep a job that becomes unrecoverable after planning within today's limits."""
    from . import sim_batch

    cap = config.max_units_per_job
    if cap is not None:
        if unit_count <= cap:
            return
        reason = f"its {unit_count} units exceed max_units_per_job ({cap})"
    elif config.job_ceiling_check in ("enforce", "split"):
        assessment = sim_batch.assess_job_ceiling(
            unit_count=unit_count, per_unit_timeout_s=timeout_s, config=config
        )
        if not assessment["exceeds_ceiling"]:
            return
        reason = (
            f"its {assessment['job_bound_s']:g}s bound exceeds the whole-job ceiling"
        )
    else:
        return
    raise sim_batch.BatchError(
        f"cannot replace shard job {job_id} after planning: {reason}; "
        "rerun with --resume to plan replacements under the current limits"
    )


def held_corners(
    points: list[Any], measurements_spec: list[dict[str, Any]], exc: BatchError
) -> dict[str, dict[str, Any]]:
    """The reports of units a failed job lookup holds back, by corner id, under
    the code dispatch gives the same failure: ``batch_launch_credentials``
    for missing or expired credentials, else ``lost_shard``."""
    from . import sim_batch

    if exc.code == sim_batch.BATCH_LAUNCH_CREDENTIALS_CODE:
        reports = sim_batch._credential_corners(points, measurements_spec, str(exc))
    else:
        reports = [
            _lost_shard_corner(point, measurements_spec, f"shard lost: {exc}")
            for point in points
        ]
    return {
        point.corner_id: report for point, report in zip(points, reports, strict=True)
    }


def resumes_a_recorded_shard(
    artifacts_dir: str,
    shard_fingerprint: ShardFingerprint | None,
    checkpoint: Any,
    corner_points: list[Any],
) -> bool:
    """Use fleet dispatch for a recorded group even when one host suffices.
    This preserves running jobs and replaces a missing shard as a group.
    An unsharded run needs no shard fingerprint."""
    from . import sim_batch
    from .sim_batch_shards import resolve_fingerprint

    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    if checkpoint is None or not os.path.isfile(path):
        return False
    fingerprint = resolve_fingerprint(shard_fingerprint) or checkpoint.fingerprint
    manifest = sim_batch._ShardManifest.open(artifacts_dir, fingerprint, 1, resume=True)
    kept, rest = kept_groups(
        manifest.prior, manifest.probed, corner_points, manifest.missing_jobs
    )
    return bool(kept or _missing_groups(manifest, rest)[0])


def read_shard_map(
    path: str,
    fingerprint: str,
    *,
    attach: bool,
    submit_only: bool,
    request: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The retained map at ``path`` and its entries by shard index, admitted
    for the run keyed by ``fingerprint``. An unreadable map, or one written for
    a different request, raises :class:`SimError` -- never a silent restart
    that would re-bill every shard (the shard count is not compared, issue
    #4821: resume re-splits under the new count). A repeated submit verifies
    the stored request before reusing jobs. Attach refusals keep the map
    (issue #10900)."""
    # Deferred: both modules import sim_batch, which imports this one.
    from . import sim_batch_shard_fingerprint, sim_batch_shard_map
    from .sim_batch import BATCH_SHARD_MANIFEST_CODE

    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        stored_hosts = int(data["hosts"])
        shards = {
            str(entry["index"]): entry
            for entry in sim_batch_shard_map.active_entries(data, stored_hosts)
        }
        sim_batch_shard_map.missing_job_ids(data)  # refuse a malformed list
        stored_fingerprint = data["fingerprint"]
        if data.get("schema_version") != 1:
            raise ValueError("unsupported schema_version")
        for entry in shards.values():
            str(entry["job_id"])
            str(entry["units_sha256"])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise SimError(
            sim_batch_shard_fingerprint.unreadable_message(path, exc, attach=attach),
            code=BATCH_SHARD_MANIFEST_CODE,
        ) from exc
    # Issue #4821: ``hosts`` is not identity; resume re-splits remaining units.
    if stored_fingerprint != fingerprint:
        raise sim_batch_shard_fingerprint.mismatch_error(
            path, data, fingerprint, submit_only, attach=attach
        )
    if submit_only and request is not None:
        sim_batch_shard_fingerprint.check_submit_request(path, data, request)
    return data, shards


def open_shard_manifest(
    artifacts_dir: str,
    shard_fingerprint: ShardFingerprint | None,
    hosts: int,
    *,
    resume: bool,
    config: BatchConfig,
    request: dict[str, Any] | None = None,
    request_identity: dict[str, Any] | None = None,
    submit_only: bool = False,
    attach: bool = False,
) -> _ShardManifest | None:
    """Open the run's shard map, recording where the jobs live (issue #3896)
    and -- given the ``request`` of a gated, unpinned run that submits them --
    the PDK requirement its fingerprint was keyed with (issue #10900);
    ``None`` when the run has no fingerprint to key it by. ``request_identity``
    is recorded by a sharded ``--submit-only`` only (issue #4620), which is
    refused a map another request's identity is recorded on. ``attach`` words
    a refusal for ``--attach <shard map>``."""
    # Deferred: both modules import sim_batch, which imports this one.
    from .sim_batch import _ShardManifest
    from .sim_batch_shard_fingerprint import RunFingerprint
    from .sim_batch_shards import resolve_fingerprint

    fingerprint = resolve_fingerprint(shard_fingerprint)
    if fingerprint is None:
        return None
    location = {
        "jobs_prefix": getattr(config, "jobs_prefix", None),
        "region": getattr(config, "region", None),
        "profile": getattr(config, "profile", None),
        **(request_identity or {}),
    }
    from_host = sim_batch_pdk.requirement_read_from_host(request)
    if from_host and isinstance(shard_fingerprint, RunFingerprint):
        location["pdk_requirement"] = shard_fingerprint.requirement
    manifest = _ShardManifest.open(
        artifacts_dir,
        fingerprint,
        hosts,
        resume=resume,
        submit_only=submit_only,
        attach=attach,
        location=location,
        request=request,
    )
    manifest.pinned_launches = request is not None and not from_host
    return manifest


def merge_resume_environment(
    harvested: dict[str, Any] | None,
    dispatched: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Combine provenance for harvested and dispatched shards (issue #6423).

    Keep harvested map order, then dispatch order, preserving unknown shard
    entries and dispatch-level signals. A job observed in both phases uses
    the newer dispatch observation once. Single-job dispatch metadata belongs
    inside ``fleet[]``, never at the fleet level. Neither input is mutated.
    """
    if harvested is None:
        return dispatched
    if dispatched is None:
        return harvested
    if isinstance(dispatched.get("fleet"), list):
        result = dict(dispatched)
        dispatched_fleet = dispatched["fleet"]
    else:
        result = {}
        dispatched_fleet = [dispatched]
    dispatched_jobs = {
        entry["job_id"]
        for entry in dispatched_fleet
        if isinstance(entry, dict) and entry.get("job_id") is not None
    }
    result["fleet"] = [
        entry
        for entry in harvested["fleet"]
        if not (isinstance(entry, dict) and entry.get("job_id") in dispatched_jobs)
    ] + dispatched_fleet
    set_shared_selection(result, result["fleet"])
    return result
