"""Fleet destination settings shared by batch submission and set recovery."""

from __future__ import annotations

import os
from typing import Any

from .sim_batch_contract import (
    BUCKET_ENV,
    DEFAULT_BATCH_JOBS_PREFIX,
    DEFAULT_BATCH_PROFILE,
    PROFILE_ENV,
    PROVISION_SCRIPT_ENV,
    REGION_ENV,
)


def provision_script_path(batch_spec: dict[str, Any]) -> str | None:
    """Where to look for fleet defaults, even if the script is no longer installed."""
    path = batch_spec.get("provision_script_path") or os.environ.get(
        PROVISION_SCRIPT_ENV
    )
    return os.path.abspath(os.path.expanduser(path)) if path else None


def resolve_batch_destination(
    batch_spec: dict[str, Any], fleet: dict[str, str]
) -> dict[str, str]:
    """Resolve the destination fields shared by submission and set recovery.

    Recovery can compare a partial destination with saved job locations even
    if the original bucket or region is no longer configured on this host.
    """
    destination = {
        "jobs_prefix": (
            batch_spec.get("jobs_prefix")
            or fleet.get("BATCH_JOBS_PREFIX")
            or DEFAULT_BATCH_JOBS_PREFIX
        ),
        "profile": (
            batch_spec.get("profile")
            or os.environ.get(PROFILE_ENV)
            or fleet.get("BATCH_SUBMIT_PROFILE")
            or DEFAULT_BATCH_PROFILE
        ),
    }
    bucket = (
        batch_spec.get("bucket")
        or os.environ.get(BUCKET_ENV)
        or fleet.get("BATCH_JOB_BUCKET")
    )
    region = (
        batch_spec.get("region")
        or os.environ.get(REGION_ENV)
        or fleet.get("BATCH_REGION")
    )
    if bucket:
        destination["bucket"] = bucket
    if region:
        destination["region"] = region
    return destination
