"""Decide which worker skips a sharded resume can carry into its report."""

from __future__ import annotations

import json
from typing import Any

from . import sim_batch
from ._jsonnum import is_finite_number
from .sim_batch_fleet_rollups import job_records
from .sim_corners import _corner_points_from_wire
from .sim_errors import SimError

WORKER_SKIP_CODES = frozenset(
    {"budget_exceeded", "orphaned", "timeout_budget_unreachable"}
)


def _submitted_request(config: sim_batch.BatchConfig, job_id: str) -> dict[str, Any]:
    """Compare against the request this job actually received, even on legacy maps."""
    uri = (
        f"{sim_batch.job_uri(config, job_id)}/inputs/{sim_batch.BATCH_REQUEST_FILENAME}"
    )
    try:
        result = sim_batch._run_checked(
            sim_batch._run_subprocess,
            sim_batch._aws_argv(config, "s3", "cp", uri, "-"),
            sim_batch._BATCH_AWS_TIMEOUT_S,
            "read skipped shard's submitted request",
            redact=config.bucket,
            aws_transfer=True,
        )
        submitted = json.loads(result.stdout)
        options = submitted["options"]
        if not isinstance(options, dict) or not is_finite_number(
            options.get("timeout_s")
        ):
            raise ValueError("invalid worker timeout")
        budget = options.get("wall_clock_budget_s")
        if budget is not None and not is_finite_number(budget):
            raise ValueError("invalid worker budget")
        return submitted
    except (ValueError, TypeError, KeyError, sim_batch.BatchError) as exc:
        raise SimError(
            f"--resume: cannot read the limits for skipped shard {job_id}: {exc}",
            code=getattr(exc, "code", None),
        ) from exc


def _binding_limits(
    submitted: dict[str, Any], request: dict[str, Any], timeout_s: float
) -> set[str]:
    """Diagnostics whose triggering limit is still in effect on resume."""
    options = request.get("options") or {}
    held = set()
    if timeout_s <= submitted["timeout_s"] and not (
        submitted.get("fail_fast_probe") and not options.get("fail_fast_probe")
    ):
        held.add("timeout_budget_unreachable")
    budget = options.get("wall_clock_budget_s")
    old_budget = submitted.get("wall_clock_budget_s")
    if budget is not None and old_budget is not None and budget <= old_budget:
        held.add("budget_exceeded")
    return held


def _skip_codes(corner: dict[str, Any]) -> set[str]:
    codes = {d["code"] for d in corner["diagnostics"]} & WORKER_SKIP_CODES
    # Losing the launcher permits a retry even if a limit was also reported.
    return {"orphaned"} if "orphaned" in codes else codes


def reusable_reports(
    corners: list[dict[str, Any]],
    job_id: str,
    config: sim_batch.BatchConfig,
    request: dict[str, Any],
    timeout_s: float,
    replacement_jobs: set[str],
) -> list[dict[str, Any]]:
    """Keep whole-shard limit skips only while the same limit still binds."""
    skips = [_skip_codes(corner) for corner in corners]
    if not any(skips):
        return corners
    if not all(skips):
        return [c for c, skip in zip(corners, skips, strict=True) if not skip]
    if all("orphaned" not in skip for skip in skips):
        submitted = _submitted_request(config, job_id)
        held_codes = _binding_limits(submitted["options"], request, timeout_s)
        if all(skip & held_codes for skip in skips):
            return corners
    replacement_jobs.add(job_id)
    return []


def _submitted_corner_ids(job: dict[str, Any], submitted: dict[str, Any]) -> list[str]:
    context = f"--resume: cannot identify corners for skipped job {job['job_id']}"
    if "_explicit_points" in submitted:
        try:
            points = _corner_points_from_wire(submitted["_explicit_points"])
            return [point.corner_id for point in points]
        except SimError as exc:
            raise SimError(f"{context}: {exc}", code=exc.code) from exc
    # A single job can receive the grid axes. Its collected report names the
    # corners it returned even when its input has no explicit shard points.
    ids = job.get("corner_ids")
    if isinstance(ids, list) and ids and all(isinstance(unit, str) for unit in ids):
        return ids
    raise SimError(
        f"{context}: submitted request lacks _explicit_points and the "
        "completion record has no usable corner_ids"
    )


def _attempts_newest_first(
    remote: dict[str, Any] | None, history: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """The jobs a completion record names, latest attempt first: the fleet block
    in reverse, then the earlier rounds only its run history still lists."""
    listed = [job for job in job_records(remote) if job and job.get("job_id")]
    seen = {job["job_id"] for job in listed}
    earlier = [
        job
        for job in (history or {}).get("jobs") or ()
        if isinstance(job, dict)
        and isinstance(job.get("job_id"), str)
        and job.get("launched") is True
        and job["job_id"] not in seen
    ]
    return listed[::-1] + earlier[::-1]


def legacy_probe_skips(
    corners: dict[str, dict[str, Any]],
    remote: dict[str, Any] | None,
    history: dict[str, Any] | None,
    request: dict[str, Any],
    timeout_s: float,
    record: str,
) -> dict[str, dict[str, Any]]:
    """The skips of an older completion record whose limit still binds.

    Each skipped unit is judged by the limits submitted to the latest job that
    ran it, even after a repartition. A unit no recorded job can be shown to
    have run raises :class:`SimError`, before anything is launched.
    """
    pending = {u for u, c in corners.items() if _skip_codes(c) - {"orphaned"}}
    if not pending:
        return {}
    config = sim_batch.resolve_batch_config(
        request,
        corner_count=len(corners),
        timeout_s=timeout_s,
        check_budget_ceiling=False,
    )
    held = {}
    for job in _attempts_newest_first(remote, history):
        ids = job.get("corner_ids")
        # A job recorded as running none of these cannot block their retry.
        if not pending or (ids and pending.isdisjoint(ids)):
            continue
        submitted = _submitted_request(config, job["job_id"])
        ran = pending.intersection(_submitted_corner_ids(job, submitted))
        codes = _binding_limits(submitted["options"], request, timeout_s)
        held.update({u: corners[u] for u in ran if _skip_codes(corners[u]) & codes})
        pending -= ran
    if pending:
        units = sorted(pending)
        more = f" and {len(units) - 5} more" if len(units) > 5 else ""
        raise SimError(
            f"--resume: completion record {record} does not show which job "
            f"skipped {', '.join(units[:5])}{more}: neither its environment.remote "
            "nor its run history names one, so their limits cannot be checked. "
            "Nothing was submitted; delete the record and rerun with --resume to "
            "run the skipped units again",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    return held
