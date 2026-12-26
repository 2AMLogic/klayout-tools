"""Recover a corner submit-only plan and locate its jobs in the original request.

A retry reuses a recorded job only for the request and batch job location it was
submitted to; the location check is shared with the split deck-list retry."""

from __future__ import annotations

import json
import os
from typing import Any

from . import remote_transport, sim_batch, sim_batch_shard_map
from .sim_batch_shards import (
    SUBMIT_ONLY_UNSUPPORTED_CODE,
    ShardFingerprint,
    _canonical_sha256,
    corner_request_sha256,
    refuse_capped_submit,
    resolve_fingerprint,
    shard_map_request_fields,
)
from .sim_corner_point import CornerPoint
from .sim_errors import SimError

#: Shard map field a blocking run records for the jobs it dispatched itself.
#: Only a submit-only retry reads it. A ``--resume`` or ``--attach`` rewrite
#: drops it: the map may then list jobs from more than one dispatch.
DISPATCH_DIGEST_FIELD = "dispatch_request_sha256"


def record_dispatch_identity(
    manifest: sim_batch._ShardManifest | None, request: dict[str, Any]
) -> None:
    """Let a later submit-only retry verify a map whose jobs are all new."""
    if manifest is not None and not manifest.prior:
        manifest._location[DISPATCH_DIGEST_FIELD] = corner_request_sha256(request)


def job_location(config: sim_batch.BatchConfig) -> dict[str, Any]:
    """Where a request's batch jobs live, as a shard map records it."""
    # The bucket name can contain the account number. Keep it out of the map.
    return {
        "jobs_prefix": config.jobs_prefix,
        "region": config.region,
        "profile": config.profile,
        "bucket_sha256": _canonical_sha256(config.bucket),
    }


def location_mismatch(
    request: dict[str, Any],
    document: dict[str, Any],
    config: sim_batch.BatchConfig,
    *,
    runner: remote_transport.CommandRunner | None = None,
) -> str | None:
    """Why the jobs ``document`` (a shard map) records cannot be reused at the
    location ``config`` resolves to, or ``None`` when they can."""
    location = job_location(config)
    if "bucket_sha256" not in document:
        # Older submit-only maps omitted the bucket. An explicit request pins
        # it. Otherwise confirm an original job at the resolved location.
        del location["bucket_sha256"]
        if not (request.get("batch") or {}).get("bucket") and not any(
            sim_batch.job_exists(config, entry["job_id"], runner=runner)
            for entry in document["shards"]
        ):
            return "cannot verify the bucket of this older map"
    if any(k not in document or document[k] != v for k, v in location.items()):
        return "the resolved batch job location differs from the map"
    return None


def _verify_recorded_map(
    path: str,
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Refuse a retry whose recorded jobs cannot be shown to be this request's,
    at this location. Reads only; the map stays as it was for attach or resume."""
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    # The fingerprint omits some execution settings (options.ngspice_init), so a
    # map is adopted only when a request digest shows they are unchanged. A
    # submit's own request_sha256 was already compared when the map was opened.
    if "request_sha256" not in document and document.get(
        DISPATCH_DIGEST_FIELD
    ) != corner_request_sha256(request):
        raise SimError(
            f"--submit-only: cannot verify that the jobs in shard map {path} were "
            "submitted with this request's settings (it records no matching "
            "request digest); collect it with --attach or finish it with "
            "--resume using the request it was run with, or use a distinct -o "
            "directory for this request",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    try:
        reason = location_mismatch(request, document, config, runner=runner)
    except sim_batch.BatchError as exc:
        raise SimError(
            f"--submit-only: cannot verify jobs in {path}: {exc}", code=exc.code
        ) from exc
    if reason is not None:
        raise SimError(
            f"--submit-only: shard map {path}: {reason}; restore the location "
            "it records, or use a distinct -o directory for this request",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )


def open_submit_manifest(
    artifacts_dir: str | None,
    shard_fingerprint: ShardFingerprint | None,
    config: sim_batch.BatchConfig,
    request: dict[str, Any],
    *,
    hosts: int | None = None,
    runner: remote_transport.CommandRunner | None = None,
) -> sim_batch._ShardManifest | None:
    """Read a retry's plan before dispatch, or prepare a fresh map for ``hosts``."""
    recorded = artifacts_dir is not None and os.path.isfile(
        os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    )
    if hosts is None and not recorded:
        return None
    fingerprint = resolve_fingerprint(shard_fingerprint)
    if artifacts_dir is None or fingerprint is None:
        raise SimError(
            "--submit-only on a sharded request needs an artifacts dir and a "
            "request fingerprint to write the shard map",
            code=SUBMIT_ONLY_UNSUPPORTED_CODE,
        )
    manifest = sim_batch._open_shard_manifest(
        artifacts_dir,
        fingerprint,
        hosts or 1,
        resume=True,
        config=config,
        submit_request=request,
    )
    assert manifest is not None
    if recorded:
        _verify_recorded_map(manifest.path, request, config, runner)
    if "request_sha256" not in manifest._location:  # a verified blocking map
        manifest._location.update(shard_map_request_fields(request))
    manifest._location["bucket_sha256"] = job_location(config)["bucket_sha256"]
    return manifest


def recorded_submit_shards(
    manifest: sim_batch._ShardManifest,
    corner_points: list[CornerPoint],
    cap: int | None,
) -> list[list[CornerPoint]]:
    """Recover the stored dispatch slots. An attach's leftover group has no job."""
    hosts = manifest.hosts
    refuse_capped_submit(hosts, cap, "a request")
    sim_batch.refuse_hosts_over_units(hosts, len(corner_points))
    recorded = sim_batch_shard_map.recorded_shards(manifest.prior, corner_points, hosts)
    if len(recorded) == hosts and all(recorded):
        return recorded
    if len(manifest.prior) < hosts:
        # Older writers published individual rows of the balanced partition.
        # Fill missing slots only if every recorded job agrees at its own index.
        balanced = sim_batch._shard_corner_points(corner_points, hosts)
        if all(recorded[int(i)] == balanced[int(i)] for i in manifest.prior):
            return balanced
    raise SimError(
        f"--submit-only: cannot recover the {hosts} recorded shards from "
        f"{manifest.path}; use --resume to recover the outstanding units",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def receipt_unit_starts(
    corner_points: list[CornerPoint], shards: list[list[CornerPoint]]
) -> list[int]:
    """Resolve every receipt range before a job is staged or the map is written."""
    positions = {point.corner_id: i for i, point in enumerate(corner_points)}
    starts = []
    for index, points in enumerate(shards):
        start = positions[points[0].corner_id]
        if corner_points[start : start + len(points)] != points:
            raise SimError(
                f"--submit-only: recorded shard {index} is not a contiguous slice "
                "of the original request; use --attach on the shard map or --resume",
                code=SUBMIT_ONLY_UNSUPPORTED_CODE,
            )
        starts.append(start)
    return starts
