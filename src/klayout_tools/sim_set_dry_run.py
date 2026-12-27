"""Per-member plans in a successful batch-set dry run."""

from __future__ import annotations

from typing import Any

from .sim_batch import BatchConfig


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
    job_ceiling: dict[str, Any],
) -> dict[str, Any]:
    """Count the deck slices submission plans, with their ceiling advisories.

    ``config`` is resolved with the CLI cap, and ``job_ceiling`` is the
    preflight's assessment of the largest slice."""
    from .sim_batch_plan import deck_unit_over_bound_warning
    from .sim_decks_batch import balanced_slices

    warnings = [job_ceiling.get("warning"), deck_unit_over_bound_warning(units, config)]
    return {
        "unit_count": len(units),
        "shard_count": len(balanced_slices(config, units)),
        "warnings": [warning for warning in warnings if warning],
    }
