"""Collect model evidence from batch worker reports and identify omissions."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from .sim_corner_point import CornerPoint
from .sim_model_closure import runner_closure

# Per-job collection detail lifted into the finished report's diagnostics.
UNREPORTED_SECTION_FIELDS = "unreported_section_fields"


def _missing_section_fields(
    points: Sequence[CornerPoint], corners: Iterable[dict[str, Any]]
) -> list[str]:
    """Which runner fields are missing from at least one executed bundle corner."""
    # The resume module uses the batch collector itself.
    from .sim_batch_resume import _corner_ran

    bundle_names = {p.process for p in points if p.process_sections is not None}
    if not bundle_names:
        return []
    # Standalone jobs can return a legacy corner ID. Use the process label
    # for those rows, keeping an exact requested corner ID authoritative.
    by_id = {p.corner_id: p.process_sections is not None for p in points}
    bundles = [
        corner
        for corner in corners
        if by_id.get(corner["corner_id"], corner.get("process") in bundle_names)
        and _corner_ran(corner)
    ]
    return [
        field
        for field in ("process_sections", "process_section_lib_sha256")
        if any(corner.get(field) is None for corner in bundles)
    ]


def collected_model_evidence(
    report: dict[str, Any],
    points: Sequence[CornerPoint],
    runner_corners: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Read closure from the aggregate and section evidence from the runner's rows."""
    closure = runner_closure(report)
    status = "observed" if closure is not None else "unconfirmed"
    environment = report.get("environment")
    if not isinstance(environment, dict) or "model_library_closure" not in environment:
        status = "unreported"
    fields: dict[str, Any] = {
        "runner_model_library_closure": closure,
        "runner_model_library_closure_status": status,
    }
    if missing := _missing_section_fields(points, runner_corners):
        fields[UNREPORTED_SECTION_FIELDS] = missing
    return fields


def pop_section_diagnostic(blocks: Iterable[Any]) -> dict[str, Any] | None:
    """Lift all affected jobs into one warning, retaining each runner version."""
    jobs = [
        {
            "job_id": job.get("job_id"),
            "runner_klt_version": job.get("runner_klt_version"),
            "missing_fields": fields,
        }
        for job in blocks
        if isinstance(job, dict)
        and (fields := job.pop(UNREPORTED_SECTION_FIELDS, None))
    ]
    if not jobs:
        return None
    missing = sorted({field for job in jobs for field in job["missing_fields"]})
    return {
        "code": "batch_process_sections_unconfirmed",
        "severity": "warning",
        "message": f"Batch runner reports omitted {', '.join(missing)} for requested "
        "process bundles. Those corners' section evidence is incomplete.",
        "jobs": jobs,
    }
