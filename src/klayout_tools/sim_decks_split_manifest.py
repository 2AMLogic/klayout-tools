"""Persisted deck slices and their batch job identities."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import (
    output_lock,
    sim_batch,
    sim_batch_receipt,
    sim_batch_shard_map,
    sim_batch_shards,
)
from .sim_batch_contract import CANCELLED_STATE
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_decks_split import PreparedShard

SLICES_KEY = "deck_slices"
INPUT_DIGEST_KEY = "staged_inputs_sha256"
LOCATION_CHANGED_CODE = "batch_location_changed"
#: The job location a map records; the bucket is left out (issue #4079).
_LOCATION_KEYS = ("jobs_prefix", "region", "profile", "bucket_sha256")
#: States of a shard whose job was uploaded to the campaign bucket.
_UPLOADED = ("submitted", "launching", "launched", "collected", "cancelled")
#: States of a shard the map does not yet show a worker or the fleet acting on.
UNSETTLED_STATES = ("pending", "submitted", "launching")
#: The document keys that are not job location or request identity.
_ENTRY_KEYS = ("schema_version", "fingerprint", "hosts", "shards")


def read_plan(
    path: str, request: dict[str, Any], units: list[dict[str, Any]]
) -> (
    tuple[list[list[dict[str, Any]]], dict[str, dict[str, Any]], dict[str, Any]] | None
):
    """Recover the split under the output lock, including a run's pending
    subset, with the job location the map records."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise _map_error(path, exc) from exc

    try:
        fingerprint = sim_batch_shards.request_sha256(request)
        if document["fingerprint"] != fingerprint:
            raise sim_batch_shards.mismatch_error(path, document, fingerprint, True)
        slices, prior = _recorded_plan(document)
        by_id = {unit["id"]: unit for unit in units}
        location = {key: document[key] for key in _LOCATION_KEYS if key in document}
        # An explicit bucket in the fingerprinted request also identifies a legacy plan.
        request_bucket = (request.get("batch") or {}).get("bucket")
        if request_bucket and "bucket_sha256" not in location:
            location["bucket_sha256"] = _bucket_sha256(request_bucket)
        return [[by_id[unit_id] for unit_id in ids] for ids in slices], prior, location
    except (ValueError, KeyError, TypeError) as exc:
        raise _map_error(path, exc) from exc


def check_location(
    config: sim_batch.BatchConfig,
    path: str,
    location: dict[str, Any],
    prior: dict[str, dict[str, Any]],
) -> None:
    """Refuse a retry that would put one campaign in two job locations.

    Before the map is rewritten or anything is uploaded, the fleet location
    this run resolves must match the original plan, even if all upload
    acknowledgements were lost. Older maps can establish the bucket by a
    recorded job ID that exists there.
    """
    if not prior:
        return
    current = _job_location(config)
    for key, recorded in location.items():
        if recorded != current[key]:
            label = "bucket" if key == "bucket_sha256" else key
            raise _location_error(
                path, f"the resolved {label} differs from the original plan"
            )
    # Prefer an uncollected job, which is less likely to have expired.
    uploaded = min(
        (entry for entry in prior.values() if entry.get("state") in _UPLOADED),
        key=lambda entry: (entry["state"] == "collected", int(entry["index"])),
        default=None,
    )
    try:
        if uploaded is not None:
            if not sim_batch.job_exists(config, str(uploaded["job_id"])):
                raise _location_error(
                    path,
                    f"job {uploaded['job_id']} ({uploaded['state']}) is not in the "
                    "bucket and jobs_prefix this run resolves",
                )
        elif "bucket_sha256" not in location and not any(
            sim_batch.job_exists(config, entry["job_id"]) for entry in prior.values()
        ):
            raise _location_error(
                path,
                "the older map has no bucket digest and none of its job IDs were found",
            )
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc


def _bucket_sha256(bucket: str) -> str:
    return hashlib.sha256(bucket.encode("utf-8")).hexdigest()


def _job_location(config: sim_batch.BatchConfig) -> dict[str, Any]:
    return {
        "bucket_sha256": _bucket_sha256(config.bucket),
        "jobs_prefix": config.jobs_prefix,
        "region": config.region,
        "profile": config.profile,
    }


def _location_error(path: str, reason: str) -> SimError:
    return SimError(
        f"--submit-only: shard map {path} was written for another job location "
        f"({reason}); restore the original bucket, jobs_prefix, region and profile, "
        "or use a distinct -o for a new submission",
        code=LOCATION_CHANGED_CODE,
    )


def _recorded_plan(
    document: dict[str, Any],
) -> tuple[list[list[str]], dict[str, dict[str, Any]]]:
    slices = document[SLICES_KEY]
    if (
        document.get("schema_version") != 1
        or not isinstance(slices, list)
        or len(slices) < 2
        or document["hosts"] != len(slices)
    ):
        raise ValueError("invalid deck shard plan")
    entries = sim_batch_shard_map.active_entries(document, len(slices))
    prior = {str(entry["index"]): entry for entry in entries}
    job_ids = {entry["job_id"] for entry in entries}
    if len(job_ids) != len(prior) or len(prior) != len(entries):
        raise ValueError("duplicate jobs or shard indices")
    seen: set[str] = set()
    for index, ids in enumerate(slices):
        if (
            not isinstance(ids, list)
            or not ids
            or len(seen.union(ids)) != len(seen) + len(ids)
        ):
            raise ValueError(f"invalid or repeated decks in shard {index}")
        entry = prior[str(index)]
        if entry["units_sha256"] != sim_batch._ids_digest(ids) or not entry["job_id"]:
            raise ValueError(f"invalid job identity or deck digest for shard {index}")
        seen.update(ids)
    return slices, prior


def _map_error(path: str, exc: Exception) -> SimError:
    return SimError(
        f"--submit-only: shard map {path} is unreadable ({exc})",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def publish_plan(
    request: dict[str, Any],
    prepared: list[PreparedShard],
    outdir: str,
    prior: dict[str, dict[str, Any]],
) -> sim_batch._ShardManifest:
    """Write the complete plan before any upload. Existing entries keep their IDs."""
    entries = dict(prior)
    for shard in prepared:
        key = str(shard.index)
        if key not in entries:
            entries[key] = sim_batch_shard_map.pending_entry(
                shard.index,
                sim_batch.new_job_id(),
                sim_batch._ids_digest(shard.ids),
                **{INPUT_DIGEST_KEY: shard.input_digest},
            )
    config = prepared[0].config
    manifest = sim_batch._ShardManifest(
        os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME),
        sim_batch_shards.request_sha256(request),
        len(prepared),
        prior=entries,
        location={
            **_job_location(config),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": "decks",
            SLICES_KEY: [shard.ids for shard in prepared],
        },
        write=_required_writer(),
    )
    manifest.flush()
    return manifest


def takes_evidence(current: Any, state: str) -> bool:
    """Accept evidence while launch is unsettled, and a cancellation or
    collection after launch. Both outcomes free the job's launch slot."""
    return current in UNSETTLED_STATES or (
        current == "launched" and state in (CANCELLED_STATE, "collected")
    )


def record_evidence(path: str, index: int, job_id: str, *states: str) -> None:
    """Save into the map what an ``--attach`` read of the job at shard ``index`` showed,
    in the order given: ``launched`` (a worker picked the job up or finished
    it), ``cancelled`` (the fleet cancelled it) or ``collected`` (its results
    were collected). The map is the only memory a later ``--submit-only`` has:
    a job that left its status object unreadable, or removed it, reads as
    pending again, and a map that still lists the shard ``submitted`` would
    launch it a second time, while one that lists a collected job ``launched``
    would hold its launch slot for good. Only the changes :func:`takes_evidence`
    allows are written, in the order ``mark`` enforces. The map's directory is
    owned for the read-modify-write. A replacement map can reuse an index
    for a different job, so check the recorded job ID under that lock.
    """
    with output_lock.hold_output_dir(os.path.dirname(os.path.abspath(path))):
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        hosts = int(document["hosts"])
        prior = {
            str(entry["index"]): entry
            for entry in sim_batch_shard_map.active_entries(document, hosts)
        }
        entry = prior.get(str(index))
        if entry is None or entry.get("job_id") != job_id:
            return
        manifest = sim_batch._ShardManifest(
            path,
            document["fingerprint"],
            hosts,
            prior=prior,
            location={k: v for k, v in document.items() if k not in _ENTRY_KEYS},
            write=_required_writer(),
        )
        recorded = entry.get("state")
        for state in states:
            if takes_evidence(recorded, state):
                manifest.mark(index, state)


def _required_writer() -> Callable[[str, dict[str, Any]], None]:
    """A sibling's write must never publish a phase that failed to persist."""
    error: SimError | None = None

    def write(path: str, document: dict[str, Any]) -> None:
        nonlocal error
        if error is not None:
            raise SimError(str(error), code=error.code)
        try:
            sim_batch_receipt.write_atomically(path, document)
        except OSError as exc:
            error = SimError(
                f"could not write batch shard map {path}: {exc}",
                code="batch_shard_map_write_failed",
            )
            raise error from exc

    return write
