"""Decide which worker skips a sharded resume can carry into its report."""

from __future__ import annotations

import json
from typing import Any

from . import sim_batch
from ._jsonnum import is_finite_number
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


def reusable_reports(
    corners: list[dict[str, Any]],
    job_id: str,
    config: sim_batch.BatchConfig,
    request: dict[str, Any],
    timeout_s: float,
    retry_jobs: set[str] | None,
) -> list[dict[str, Any]]:
    """Keep whole-shard limit skips only while the same limit still binds."""
    skips = [
        {d["code"] for d in corner["diagnostics"]} & WORKER_SKIP_CODES
        for corner in corners
    ]
    if not any(skips):
        return corners
    if not all(skips):
        return [c for c, skip in zip(corners, skips, strict=True) if not skip]
    held_codes = set()
    if any(skip - {"orphaned"} for skip in skips):
        submitted = _submitted_request(config, job_id)
        held_codes = _binding_limits(submitted["options"], request, timeout_s)
    if all(skip & held_codes for skip in skips):
        return corners
    if retry_jobs is not None:
        retry_jobs.add(job_id)
    return []


def legacy_probe_skips(
    corners: dict[str, dict[str, Any]],
    remote: dict[str, Any] | None,
    request: dict[str, Any],
    timeout_s: float,
) -> dict[str, dict[str, Any]]:
    """Recover probe skips from an old completion record whose map was removed.

    Its fleet still names the jobs. Each job's submitted request identifies
    its units and the timeout they saw, even after a repartition.
    """
    config = sim_batch.resolve_batch_config(
        request, corner_count=len(corners), timeout_s=timeout_s
    )
    held = {}
    for job in (remote or {}).get("fleet", []):
        if not job or not job.get("job_id"):
            continue
        submitted = _submitted_request(config, job["job_id"])
        codes = _binding_limits(submitted["options"], request, timeout_s)
        for point in _corner_points_from_wire(submitted.get("_explicit_points")):
            corner = corners.get(point.corner_id)
            if corner and any(d["code"] in codes for d in corner["diagnostics"]):
                held[point.corner_id] = corner
    return held
