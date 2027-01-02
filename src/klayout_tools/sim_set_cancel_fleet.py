"""Check where a stopped set sent each job before cancelling any of them.

A v1 set manifest lists job IDs but no fleet. Each member could have used a
different store and region. A job.json probe can establish the store, but
cannot establish the region where the instance runs. A provisioner seeing
no instance in the chosen region can mark a job cancelled while it runs
elsewhere.
"""

from __future__ import annotations

import os
from typing import Any

from . import sim_batch
from .sim_batch_cancel_checks import read_set_json
from .sim_batch_destination import provision_script_path, resolve_batch_destination
from .sim_batch_shards import _canonical_sha256
from .sim_decks_jobs import EARLIER_JOBS_FILENAME, LOCATION_KEY
from .sim_decks_shard_map import job_location

#: The files of a member directory that record where its jobs were sent.
_DESTINATION_RECORDS = (
    sim_batch.BATCH_RECEIPT_FILENAME,
    sim_batch.BATCH_SHARDS_FILENAME,
    EARLIER_JOBS_FILENAME,
)

#: The ``batch`` fields of a request that choose where its jobs are sent.
_DECLARED_FIELDS = (
    "jobs_prefix",
    "region",
    "profile",
    "bucket",
    "provision_script_path",
)

_STORE_FIELDS = {"bucket_sha256", "jobs_prefix"}


def check_fleet(document: dict[str, Any], config: sim_batch.BatchConfig) -> None:
    """Check all local evidence first, then probe each unverified job once."""
    if config.region is None:
        raise ValueError(
            "needs one region for all its cancels. Set request.batch.region, "
            "KLT_BATCH_REGION or a literal BATCH_REGION in batch-fleet.env to "
            "the region the set was launched in"
        )
    for job_id, index in _unverified_jobs(document, job_location(config)).items():
        _verify_store(config, index, job_id)


def _unverified_jobs(
    document: dict[str, Any], resolved: dict[str, Any]
) -> dict[str, int]:
    """Require a matching region per member and collect jobs needing a store probe."""
    unplaced = []
    default_region_of = set()
    probes: dict[str, int] = {}
    for member in document["requests"]:
        if not member["job_ids"]:
            continue
        recorded = _check_records(member, resolved)
        has_region = any("region" in fields for fields in recorded.values())
        declared = _check_request(member, resolved, has_region)
        needed = _STORE_FIELDS.difference(declared or {})
        for job_id, fields in recorded.items():
            if not needed.issubset(fields):
                probes.setdefault(job_id, member["index"])
        # Only a readable request can show that the environment supplied
        # the recorded region for other members using the same script.
        if declared is not None and "region" not in declared:
            script = declared.get("provision_script_path")
            if has_region:
                default_region_of.add(script)
            else:
                unplaced.append((member, script))
    for member, script in unplaced:
        if script not in default_region_of:
            raise ValueError(
                "does not establish which fleet its jobs were sent to: member "
                f"{member['index']} has no {' or '.join(_DESTINATION_RECORDS)} "
                "that records the region of its jobs (a launch refused for "
                "capacity leaves none), its request declares no batch.region, "
                "and no other member recorded the region such a request was "
                "sent to. Cancel each job with --cancel JOB_ID and the region "
                "the set was launched in"
            )
    return probes


def _verify_store(config: sim_batch.BatchConfig, index: int, job_id: str) -> None:
    """A v1 job without a known bucket and prefix must exist in this store."""
    reason = f"cannot verify member {index} job {job_id} in the resolved job store"
    try:
        if not sim_batch.job_exists(config, job_id):
            raise ValueError(f"{reason}: job.json was not found")
    except sim_batch.BatchError as exc:
        raise ValueError(f"{reason}: {exc}") from exc


def _refuse_difference(member: dict[str, Any], source: str, differ: list[str]) -> None:
    if differ:
        raise ValueError(
            f"is for another fleet: for member {member['index']}, {source} a "
            f"different batch {', '.join(sorted(differ))} from the one this "
            "command resolves to. Pass a request file the set was submitted "
            "with, or restore its KLT_BATCH_* settings. Members sent to "
            "different fleets need --cancel JOB_ID for each job"
        )


def _check_request(
    member: dict[str, Any], resolved: dict[str, Any], has_region: bool
) -> dict[str, str] | None:
    """Compare the effective destination, but return only fields the request pins.
    Today's environment can reveal a conflict without proving which defaults
    applied when the set ran.
    """
    declared = _declared(member, has_region)
    if declared is None:
        return None
    script = provision_script_path(declared)
    fleet = sim_batch._read_fleet_config(script) if script else {}
    effective = resolve_batch_destination(declared, fleet)
    # Match job_location's keys without exposing a bucket name in an error.
    for fields in (effective, declared):
        if "bucket" in fields:
            fields["bucket_sha256"] = _canonical_sha256(fields.pop("bucket"))
    _refuse_difference(
        member,
        f"its request {member['request']} selects",
        [key for key in effective if effective[key] != resolved[key]],
    )
    return declared


def _declared(member: dict[str, Any], has_region: bool) -> dict[str, str] | None:
    """Only the destination fields explicitly set in a member's request."""
    path = member["request"]
    try:
        request = read_set_json(path)
    except (OSError, ValueError, RecursionError) as exc:
        if has_region and isinstance(exc, OSError):
            return None  # the job's own record or a store probe must place it
        raise ValueError(
            f"does not establish which fleet its jobs were sent to: for member "
            f"{member['index']}, its request {path} "
            f"cannot be read ({exc}). Run this command from the directory the "
            "set was run from, or cancel each job with --cancel JOB_ID"
        ) from exc
    batch = request.get("batch", {}) if isinstance(request, dict) else None
    if not isinstance(batch, dict) or any(
        batch.get(key) and not isinstance(batch[key], str) for key in _DECLARED_FIELDS
    ):
        raise ValueError(
            f"member {member['index']}: its request {path} cannot be read "
            "(invalid batch destination settings)"
        )
    return {key: batch[key] for key in _DECLARED_FIELDS if batch.get(key)}


def _check_records(
    member: dict[str, Any], resolved: dict[str, Any]
) -> dict[str, set[str]]:
    """Collect evidence by job. An earlier run's restored receipt names none
    of these jobs, and a retry's last receipt cannot establish an older ID's
    store."""
    recorded: dict[str, set[str]] = {job: set() for job in member["job_ids"]}
    directory = member.get("dir")
    for name in _DESTINATION_RECORDS if directory else ():
        record = os.path.join(str(directory), name)
        if not os.path.lexists(record):
            continue
        header, locations = _locations(record)
        for job, location in locations:
            if job is None or job not in recorded:
                continue
            # A reused directory can hold jobs from unrelated fleets. Check
            # each of this member's jobs against both sources independently.
            for part in (header, location):
                keys = resolved.keys() & part.keys()
                _refuse_difference(
                    member,
                    f"{record} records",
                    [key for key in keys if part[key] != resolved[key]],
                )
                recorded[job].update(keys)
    return recorded


def _entries(record: str, document: dict[str, Any]) -> list[dict[str, Any]]:
    """A receipt, the rows of a shard map, or jobs saved before replacing either."""
    if os.path.basename(record) == EARLIER_JOBS_FILENAME:
        rows = document["jobs"]
        if not isinstance(rows, list):
            raise ValueError("jobs is not a list")
        return [row["entry"] for row in rows]
    rows = document.get("shards", [])
    if not isinstance(rows, list):
        raise ValueError("shards is not a list")
    return [document, *rows]


def _locations(
    record: str,
) -> tuple[dict[str, Any], list[tuple[str | None, dict[str, Any]]]]:
    """The shared header and each job's location in a member record."""
    try:
        document = read_set_json(record)
        if not isinstance(document, dict):
            raise ValueError("not a JSON object")
        locations = []
        for entry in _entries(record, document):
            if not isinstance(entry, dict):
                raise ValueError("a job entry is not an object")
            location = entry.get(LOCATION_KEY, {})
            if not isinstance(location, dict):
                raise ValueError("a job location is not an object")
            job = entry.get("job_id")
            locations.append((job if isinstance(job, str) else None, location))
        return document, locations
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise ValueError(
            f"cannot be checked against {record}, which is unreadable ({exc})"
        ) from exc
