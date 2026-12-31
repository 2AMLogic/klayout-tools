"""How a resumed fleet dispatch groups and sizes its jobs, and whether it may
then replace a job it planned to keep (issues #10613 and #10605). Split out of
:mod:`sim_batch_resume_map` to keep that module under its file-size ceiling."""

from __future__ import annotations

import math
import threading
from typing import TYPE_CHECKING, Any

from .sim_batch_job_timeout import unit_cap_remedy

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig, _ShardManifest


def kept_groups(
    prior: dict[str, dict[str, Any]],
    probed: dict[str, Any],
    corner_points: list[Any],
    replacement_jobs: frozenset[str] = frozenset(),
) -> tuple[list[list[Any]], list[Any]]:
    """Keep groups whose existing jobs may still be running."""
    from . import sim_batch_shard_map as shard_map

    kept: list[list[Any]] = []
    taken: set[str] = set()
    by_id = {point.corner_id: point for point in corner_points}
    for key in sorted(prior, key=int):
        entry = prior[key]
        if entry["job_id"] in replacement_jobs or not shard_map.attached(entry, probed):
            continue
        points = shard_map._entry_points(entry, by_id, taken)
        if points:
            kept.append(points)
            taken.update(point.corner_id for point in points)
    return kept, [point for point in corner_points if point.corner_id not in taken]


def _replacement_groups(
    manifest: _ShardManifest, points: list[Any], max_units: int | None = None
) -> tuple[list[list[Any]], list[Any]]:
    """Fit a replaceable job's outstanding units into one replacement when possible."""
    from .sim_batch_shard_map import recorded_units

    groups: list[list[Any]] = []
    by_id = {point.corner_id: point for point in points}
    for key in sorted(manifest.prior, key=int):
        entry = manifest.prior[key]
        if entry["job_id"] not in manifest.replacement_jobs:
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


def _hosts_needed(
    per_job: int,
    shards: list[list[Any]],
    new: list[list[Any]],
    reserved: int,
) -> int | None:
    """The fewest ``remote.hosts`` that fit the fresh units, ``per_job`` to a
    job; ``None`` when not even one unit fits."""
    if not per_job:
        return None
    # A shard still running keeps one of the hosts, and the plan is assessed
    # over every outstanding unit.
    running = reserved + len(shards) - len(new)
    return max(
        running + math.ceil(sum(map(len, new)) / per_job),
        math.ceil(sum(map(len, shards)) / per_job),
    )


def _assess_resumed_jobs(
    config: BatchConfig,
    shards: list[list[Any]],
    new: list[list[Any]],
    timeout_s: float,
    job_ceiling: dict[str, Any] | None,
    reserved: int = 0,
) -> None:
    """Validate and report the largest fresh contract and actual dispatch size.
    ``reserved`` counts held jobs: not dispatched, but each still on a host."""
    from . import sim_batch

    if not new:
        return
    assessment = sim_batch.assess_job_ceiling(
        unit_count=max(map(len, new)), per_unit_timeout_s=timeout_s, config=config
    )
    # A stated ``batch.job_timeout_s`` bounds every job alike: already assessed.
    if "job_unit_count" not in assessment:
        return
    keys = ["job_bound_s", "exceeds_ceiling"]
    hosts = None
    if "warning" in assessment:
        hosts = _hosts_needed(assessment["max_units_per_job"], shards, new, reserved)
        assessment["recommended_hosts"] = hosts
        keys.append("recommended_hosts")
    if job_ceiling is not None and all(
        assessment[key] == job_ceiling.get(key) for key in keys
    ):
        return  # The caller already announced the same bound and policy result.
    if "warning" in assessment:
        remedy = "a single unit does not fit: lower options.timeout_s"
        if hosts:
            cap = unit_cap_remedy(
                assessment["max_units_per_job"], config.job_ceiling_check
            )
            remedy = (
                f"set remote.hosts to at least {hosts}, {cap}, or --resume again "
                "once the running shards finish"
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
    for key in (*keys, "job_unit_count", "warning"):
        if key in assessment:
            job_ceiling[key] = assessment[key]


def _running_jobs(
    manifest: _ShardManifest, corner_points: list[Any]
) -> tuple[frozenset[str], int]:
    """The ids of the recorded jobs that may still be running, and how many of
    them have no unit in this dispatch (the harvest holds those back)."""
    from . import sim_batch_shard_map as shard_map

    dispatched = {point.corner_id for point in corner_points}
    running: set[str] = set()
    held = 0
    for entry in manifest.prior.values():
        job_id = entry["job_id"]
        if job_id in manifest.replacement_jobs:
            continue
        if not shard_map.attached(entry, manifest.probed):
            continue
        running.add(job_id)
        units = shard_map.recorded_units(entry)
        if units and dispatched.isdisjoint(units):
            held += 1
    return frozenset(running), held


def resumed_shards(
    manifest: _ShardManifest,
    corner_points: list[Any],
    hosts: int,
    config: BatchConfig | None = None,
    timeout_s: float = 0.0,
    job_ceiling: dict[str, Any] | None = None,
) -> list[list[Any]]:
    """Reserve the running groups first, then plan fresh jobs in the free slots.
    A job the harvest holds back may be running too: its units are not in
    ``corner_points``, but it keeps its host. So it is counted against the
    manifest's ``host_budget``, not against a ``hosts`` already capped to the
    units outstanding (#6685), which would count it twice.

    Keep each missing shard together when the available slots and job limits
    allow it. Otherwise balance all fresh units, adding slots only for an
    opted-in split (or the one job needed alongside a fully occupied fleet)."""
    from . import sim_batch

    most, cut = (None, None)
    if config is not None:
        most, cut = _new_job_limits(config, len(corner_points), timeout_s)
    kept, fresh = kept_groups(
        manifest.prior, manifest.probed, corner_points, manifest.replacement_jobs
    )
    running, reserved = _running_jobs(manifest, corner_points)
    budget = manifest.late.host_budget or hosts
    free = max(1, budget - len(kept) - reserved)
    if cut:
        free = max(free, math.ceil(len(fresh) / cut))
    replacements, rest = _replacement_groups(manifest, fresh, most)
    needed = math.ceil(len(rest) / most) if most else int(bool(rest))
    if len(replacements) + needed > free:
        replacements, rest = [], fresh
    slots = free - len(replacements)
    split = sim_batch._shard_corner_points(rest, min(slots, len(rest))) if rest else []
    new = [*replacements, *split]
    shards = [*kept, *new]
    if config is not None:
        _assess_resumed_jobs(config, shards, new, timeout_s, job_ceiling, reserved)
        # An opted-in split runs more jobs than hosts by design.
        split_jobs = reserved + math.ceil(len(corner_points) / cut) if cut else 0
        manifest.late = LateReplacements(
            config,
            timeout_s,
            kept=running,
            over_hosts=len(shards) + reserved > max(budget, split_jobs),
            largest=max(map(len, new), default=0),
            job_ceiling=job_ceiling,
        )
    if job_ceiling is not None:
        job_ceiling.update(split=len(shards) > 1, effective_hosts=len(shards))
    manifest.hosts = len(shards)
    return shards


class LateReplacements:
    """Admits a fresh job in place of one the plan kept as possibly running.

    The plan counted that job but sized no contract for it, so its replacement
    is held to the plan's limits: the hosts, the unit cap and the whole-job
    ceiling. One that does not fit is left for the next ``--resume``, whose
    harvest sees the job gone or finished and plans it with the rest of the
    fleet. Shard threads call :meth:`admit` concurrently."""

    def __init__(
        self,
        config: BatchConfig | None = None,
        timeout_s: float = 0.0,
        *,
        kept: frozenset[str] = frozenset(),
        over_hosts: bool = False,
        largest: int = 0,
        job_ceiling: dict[str, Any] | None = None,
    ) -> None:
        #: ``remote.hosts`` before a resume capped it, for the plan to read.
        self.host_budget: int | None = None
        self._config = config
        self._timeout_s = timeout_s
        self._kept = kept
        self._over_hosts = over_hosts
        #: Units of the largest fresh contract ``job_ceiling`` describes.
        self._largest = largest
        self._job_ceiling = job_ceiling
        self._lock = threading.Lock()

    def admit(self, job_id: str, unit_count: int) -> None:
        """Raise unless ``job_id`` may be replaced now, and report the contract
        admitted. A job the plan did not keep was sized with the fresh ones."""
        from . import sim_batch

        config = self._config
        if config is None or job_id not in self._kept:
            return
        assessment = sim_batch.assess_job_ceiling(
            unit_count=unit_count, per_unit_timeout_s=self._timeout_s, config=config
        )
        cap = config.max_units_per_job
        # A stated ``batch.job_timeout_s`` bounds every job alike, and one unit
        # cannot be split: under ``warn`` a later plan would do no better.
        splittable = "job_unit_count" in assessment and unit_count > 1
        strict = config.job_ceiling_check in ("enforce", "split")
        if cap is not None and unit_count > cap:
            reason = f"its {unit_count} units exceed max_units_per_job ({cap})"
        elif assessment["exceeds_ceiling"] and (strict or splittable):
            reason = (
                f"its {assessment['job_bound_s']:g}s bound exceeds the "
                "whole-job ceiling"
            )
        elif self._over_hosts:
            reason = "the jobs kept from the earlier run exceed remote.hosts"
        else:
            self._report(unit_count, assessment)
            return
        raise sim_batch.BatchError(
            f"cannot replace shard job {job_id} after planning: {reason}; "
            "rerun with --resume to plan replacements under the current limits"
        )

    def _report(self, unit_count: int, assessment: dict[str, Any]) -> None:
        from . import sim_batch

        with self._lock:
            report = self._job_ceiling
            if (
                report is None
                or "job_unit_count" not in assessment
                or unit_count <= self._largest
            ):
                return
            self._largest = unit_count
            if "warning" in assessment:
                # Regrouping cannot help here, so no host count is suggested.
                assessment["warning"] = (
                    f"--resume is replacing a job with one of {unit_count} units "
                    f"bounded at {assessment['job_bound_s']:g}s, over the fleet's "
                    f"whole-job ceiling of {assessment['max_job_seconds']:g}s"
                )
            sim_batch._enforce_job_ceiling(assessment)
            report.pop("warning", None)
            for key in ("job_unit_count", "job_bound_s", "exceeds_ceiling", "warning"):
                if key in assessment:
                    report[key] = assessment[key]
