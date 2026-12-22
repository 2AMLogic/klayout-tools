"""Per-member plans in a successful batch-set dry run."""

from __future__ import annotations

from typing import Any

from .sim_batch import BatchConfig, assess_job_ceiling
from .sim_errors import SimError


def dry_run_report(
    request_paths: list[str],
    max_in_flight: int,
    plans: dict[int, dict[str, Any]],
    schema_version: int,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "status": "pass",
        "dry_run": True,
        "request_count": len(request_paths),
        "max_in_flight": min(max_in_flight, len(request_paths)),
        "submitted": 0,
        "refused": 0,
        "refused_codes": [],
        "requests": [
            {
                "index": i,
                "request": path,
                "status": "dry_run",
                "exit_code": 0,
                "job_id": None,
                "job_ids": [],
                "report": None,
                "error": None,
                **({"plan": plans[i]} if plans.get(i) else {}),
            }
            for i, path in enumerate(request_paths)
        ],
    }


def deck_plan(
    units: list[dict[str, Any]],
    config: BatchConfig,
    max_units_per_job: int | None,
) -> dict[str, Any]:
    """Size the same deck slices as submission, including the CLI cap."""
    from .sim_batch_job_timeout import _resolve_max_units_per_job
    from .sim_batch_plan import deck_serial_worst_s, deck_unit_over_bound_warning
    from .sim_decks_split import slices_for_cap

    cap = config.max_units_per_job
    if max_units_per_job is not None:
        try:
            cap = _resolve_max_units_per_job(
                {"max_units_per_job": max_units_per_job}, config.job_ceiling_check
            )
        except SimError:
            # A deck override has never been part of set preflight. Preserve
            # its verdict when the override would prevent a launch.
            return {}
    slices = slices_for_cap(units, cap)
    ceiling = assess_job_ceiling(
        unit_count=1,
        per_unit_timeout_s=max(deck_serial_worst_s(shard) for shard in slices),
        config=config,
    )
    warnings = [ceiling.get("warning"), deck_unit_over_bound_warning(units, config)]
    return {
        "unit_count": len(units),
        "shard_count": len(slices),
        "warnings": [warning for warning in warnings if warning],
    }
