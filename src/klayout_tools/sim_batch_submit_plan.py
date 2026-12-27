"""Recover a corner submit-only plan and locate its jobs in the original request.

A retry reuses a recorded job only for the request and batch job location it was
submitted to; the location check is shared with the split deck-list retry."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Any

from . import (
    remote_transport,
    sim_batch,
    sim_batch_shard_map,
    sim_batch_transport,
    sim_staging,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BATCH_REQUEST_FILENAME
from .sim_batch_contract_spec import BatchJobInput, BatchJobSpec
from .sim_batch_shards import (
    SUBMIT_ONLY_UNSUPPORTED_CODE,
    ShardFingerprint,
    _canonical_sha256,
    corner_request_sha256,
    refuse_capped_submit,
    resolve_fingerprint,
    shard_map_mismatch,
    shard_map_request_fields,
)
from .sim_batch_verified_input import VerifiedBatchInput
from .sim_corner_point import CornerPoint
from .sim_errors import SimError


def seal_shard_inputs(spec: BatchJobSpec) -> tuple[BatchJobSpec, str]:
    """Identify the worker's staged inputs and pin file-backed copies at upload."""
    hashes: dict[str, str] = {}
    inputs: list[BatchJobInput] = []
    for item in spec.inputs:
        if item.name == BATCH_REQUEST_FILENAME:
            assert item.content is not None
            digest = _canonical_sha256(json.loads(item.content))
        else:
            try:
                digest = sim_staging.staged_input_sha256(item.content, item.local_path)
            except OSError as exc:
                raise sim_batch.BatchError(
                    f"could not read the {item.label} staged input: {exc}"
                ) from exc
        if item.local_path is not None:
            item = VerifiedBatchInput(
                name=item.name,
                label=item.label,
                local_path=item.local_path,
                sha256=digest,
            )
        hashes[item.name] = digest
        inputs.append(item)
    return replace(spec, inputs=tuple(inputs)), _canonical_sha256(hashes)


def prepare_model_uploads(
    path: str,
    reusable: dict[str, dict[str, Any]],
    pending: dict[str, dict[str, Any]],
    prepare: Callable[[int, str], BatchJobSpec],
) -> dict[int, BatchJobSpec]:
    """Seal new shards and verify every reused shard before publishing the plan.

    Each pending spec verifies its actual upload copies against this check.
    """
    uploads = {}
    for key, entry in {**reusable, **pending}.items():
        index = int(key)
        spec, digest = seal_shard_inputs(prepare(index, entry["job_id"]))
        if key in reusable and entry.get("inputs_sha256") != digest:
            raise SimError(
                f"--submit-only: shard map {path}: cannot verify the staged inputs "
                f"for shard {index}; restore the original inputs, collect the "
                "recorded jobs with --attach, or use a distinct -o directory",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        if entry.get("state") == "pending":
            uploads[index] = spec
        entry["inputs_sha256"] = digest
    return uploads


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
        # Only the original request can pin a legacy map to an explicit bucket.
        del location["bucket_sha256"]
        pinned = (request.get("batch") or {}).get("bucket") and (
            shard_map_mismatch(document, request, require_digest=True) is None
        )
        if not pinned and not any(
            sim_batch.job_exists(config, entry["job_id"], runner=runner)
            for entry in document["shards"]
        ):
            return "cannot verify the bucket of this older map"
    if any(k not in document or document[k] != v for k, v in location.items()):
        return "the resolved batch job location differs from the map"
    return None


def verify_corner_location(
    path: str,
    document: dict[str, Any],
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
    operation: str,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Validate the resolved location before probing, replacing or returning jobs."""
    try:
        reason = location_mismatch(request, document, config, runner=runner)
    except sim_batch.BatchError as exc:
        raise SimError(
            f"{operation}: cannot verify jobs in {path}: {exc}", code=exc.code
        ) from exc
    if reason is not None:
        raise SimError(
            f"{operation}: shard map {path}: {reason}; restore the location "
            "it records, or use a distinct -o directory for this request",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )


def open_corner_manifest(
    artifacts_dir: str,
    fingerprint: str | None,
    hosts: int,
    config: sim_batch.BatchConfig,
    request: dict[str, Any],
    *,
    resume: bool,
    operation: str,
    runner: remote_transport.CommandRunner | None = None,
) -> sim_batch._ShardManifest | None:
    """Initialize a fresh map or verify the identity accompanying the loaded rows;
    ``None`` when the request has no fingerprint to key a map by."""
    if fingerprint is None:
        return None
    submit = operation == "--submit-only"
    location = job_location(config)
    dispatch_digest = sim_batch_shard_map.DISPATCH_DIGEST_FIELD
    identity = (
        shard_map_request_fields(request)
        if submit
        else {dispatch_digest: corner_request_sha256(request)}
    )
    manifest = sim_batch._ShardManifest.open(
        artifacts_dir,
        fingerprint,
        hosts,
        resume=resume,
        location={**location, **identity},
        submit_only=submit,
    )
    if not resume:
        return manifest
    stored = manifest._location
    mismatch = shard_map_mismatch(stored, request, require_digest=submit)
    if mismatch is not None:
        raise SimError(
            f"{operation}: shard map {manifest.path}: {mismatch}. "
            "Use the original request to collect with --attach or finish with "
            "--resume, or use a distinct -o directory for this request",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    if submit:
        refuse_capped_submit(manifest.hosts, config.max_concurrent_jobs, "a request")
    verify_corner_location(
        manifest.path,
        {**stored, "shards": manifest.prior.values()},
        request,
        config,
        operation,
        runner,
    )
    stored.update(location)
    if submit and stored.get("request_sha256") is None:
        stored.update(identity)  # verified via the blocking dispatch digest
    elif (
        operation == "--resume"
        and stored.get(dispatch_digest) != identity[dispatch_digest]
    ):
        # A replacement can use different settings from jobs the resume kept.
        stored.pop(dispatch_digest, None)
    return manifest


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
    return open_corner_manifest(
        artifacts_dir,
        fingerprint,
        hosts or 1,
        config,
        request,
        resume=True,
        operation="--submit-only",
        runner=runner,
    )


def recorded_submit_shards(
    manifest: sim_batch._ShardManifest,
    corner_points: list[CornerPoint],
) -> list[list[CornerPoint]]:
    """Recover the stored dispatch slots. An attach's leftover group has no job."""
    hosts = manifest.hosts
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


def submit_batch_shards(
    *,
    config: sim_batch.BatchConfig,
    request: dict[str, Any],
    shards: list[list[CornerPoint]],
    unit_starts: list[int],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    manifest: sim_batch._ShardManifest,
    staged: sim_staging.StagedNetlist,
    request_dir: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Submit and launch every shard of a split request without waiting
    (issue #4620): the submit half of :func:`sim_batch._run_batch_fleet`. Each shard is
    recorded in the ``batch-shards.json`` shard map (with the request digest)
    as it advances, so ``--attach <map>`` can wait for and merge them later.
    Returns the per-shard identities and the map's path. A failed submit or
    launch raises :class:`BatchError`; shards already launched stay recorded
    and keep running.
    """
    from .sim_batch_complete import discard_record

    def prepare(index: int, job_id: str) -> BatchJobSpec:
        points = shards[index]
        return sim_batch._prepare_batch_job_spec(
            request,
            netlist_path,
            config=config,
            job_id=job_id,
            corner_count=len(points),
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            captured_netlist=staged,
            explicit_points=points,
            request_dir=request_dir,
        )

    model_uploads: dict[int, BatchJobSpec] = {}

    def admit(
        reusable: sim_batch._ShardEntries, pending: sim_batch._ShardEntries
    ) -> None:
        if sim_staging.stage_model_inputs_requested(request):
            model_uploads.update(
                prepare_model_uploads(manifest.path, reusable, pending, prepare)
            )
        discard_record(os.path.dirname(manifest.path))

    sim_batch._prerecord_shards(manifest, shards, before_publish=admit)
    identities: list[dict[str, Any]] = []
    with sim_batch_transport.scope_sharded_metadata_env():
        for index, points in enumerate(shards):
            job_id = manifest.planned_job_id(index)
            if job_id is not None:
                state = "pending"
            else:
                prior = manifest.prior[str(index)]
                job_id = str(prior["job_id"])
                state = str(prior.get("state") or "launched")
                if state == "pending" and sim_batch.job_exists(
                    config, job_id, runner=runner
                ):
                    state = "submitted"
                    manifest.mark(index, "submitted")
            if state == "pending":
                spec = model_uploads.pop(index, None) or prepare(index, job_id)
                sim_batch.submit_job(config, job_id, spec, runner=runner)
                manifest.mark(index, "submitted")
                state = "submitted"
            if state == "submitted":
                sim_batch.launch_job(
                    config,
                    job_id,
                    runner=runner,
                    on_phase=partial(manifest.mark, index),
                )
                manifest.mark(index, "launched")
            elif state == "launching":
                print_diagnostic(
                    f"klt sim: notice: shard {index} (job {job_id}) was being "
                    "launched when an earlier submit stopped; not launching it "
                    "again -- --attach will report it if it never started"
                )
            identities.append(
                {
                    "index": index,
                    "job_id": job_id,
                    "job_uri": sim_batch.job_uri(config, job_id),
                    "unit_start": unit_starts[index],
                    "unit_count": len(points),
                }
            )
    return identities, manifest.path
