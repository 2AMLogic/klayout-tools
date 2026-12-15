"""Persisted deck slices and their batch job identities."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_receipt, sim_batch_shard_map, sim_batch_shards
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_decks_split import PreparedShard

SLICES_KEY = "deck_slices"
INPUT_DIGEST_KEY = "staged_inputs_sha256"
LOCATION_CHANGED_CODE = "batch_location_changed"
#: The job location a map records; the bucket is left out (issue #4079).
_LOCATION_KEYS = ("jobs_prefix", "region", "profile")
#: States of a shard whose job was uploaded to the campaign bucket.
_UPLOADED = ("submitted", "launching", "launched", "collected")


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
    this run resolves must be the one the map recorded. The map leaves out the
    bucket, so one job the map says is already uploaded must also be found
    under the current bucket and prefix. Every retry makes this check, so the
    jobs of a map share one location and a single probe is enough.
    """
    for key, recorded in location.items():
        current = getattr(config, key)
        if current != recorded:
            raise _location_error(
                path,
                f"the map records {key} {recorded!r}, this run resolves {current!r}",
            )
    # Prefer an uncollected job, which is less likely to have expired.
    uploaded = min(
        (entry for entry in prior.values() if entry.get("state") in _UPLOADED),
        key=lambda entry: (entry["state"] == "collected", int(entry["index"])),
        default=None,
    )
    if uploaded is None:
        return
    try:
        found = sim_batch.job_exists(config, str(uploaded["job_id"]))
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if not found:
        raise _location_error(
            path,
            f"job {uploaded['job_id']} ({uploaded['state']}) is not in the bucket "
            "and jobs_prefix this run resolves",
        )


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
            "jobs_prefix": config.jobs_prefix,
            "region": config.region,
            "profile": config.profile,
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": "decks",
            SLICES_KEY: [shard.ids for shard in prepared],
        },
        write=_required_writer(),
    )
    manifest.flush()
    return manifest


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
