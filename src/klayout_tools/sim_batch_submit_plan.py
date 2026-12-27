"""Recover a corner submit-only plan and locate its jobs in the original request.

A retry reuses a recorded job only for the request and batch job location it was
submitted to; the location check is shared with the split deck-list retry."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable, Collection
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
    refuse_capped_submit,
    resolve_fingerprint,
    shard_map_mismatch,
)
from .sim_batch_stale import _read_job_spec, _submitted_timeout_s
from .sim_batch_verified_input import VerifiedBatchInput
from .sim_corner_point import CornerPoint
from .sim_decks_shard_map import job_location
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


def uploaded_unlaunched(
    entries: dict[str, dict[str, Any]],
    config: sim_batch.BatchConfig,
    *,
    runner: remote_transport.CommandRunner | None = None,
) -> dict[str, str]:
    """The recorded jobs a retry would launch from an earlier upload, as shard
    key to job ID: ``submitted`` rows, and ``pending`` rows whose ``job.json``
    a probe finds."""
    return {
        key: str(entry["job_id"])
        for key, entry in entries.items()
        if entry.get("state") == "submitted"
        or (
            entry.get("state") == "pending"
            and sim_batch.job_exists(config, entry["job_id"], runner=runner)
        )
    }


def verify_uploaded_bounds(
    path: str,
    uploaded: dict[str, str],
    config: sim_batch.BatchConfig,
    job_bound_s: float,
    *,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Refuse to launch an uploaded job that this retry's assessment does not
    cover. The fleet enforces the ``timeout_seconds`` in the job's ``job.json``,
    which a retry's timeout or ceiling settings cannot change."""
    allowed = math.ceil(job_bound_s)
    run = runner if runner is not None else sim_batch._run_subprocess
    for key, job_id in uploaded.items():
        bound = _submitted_timeout_s(_read_job_spec(config, job_id, run))
        shard = f"--submit-only: shard map {path}: shard {key} (job {job_id})"
        if bound is None:
            raise SimError(
                f"{shard}: cannot verify the uploaded job bound from its "
                "job.json; retry once it can be read, or use a distinct -o "
                "directory",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        if bound > allowed:
            raise SimError(
                f"{shard} was uploaded with a {bound:g}s job bound, but this "
                f"request admits at most {allowed}s and a retry cannot change an "
                "uploaded job; restore the timeout and ceiling settings it was "
                "submitted with, or use a distinct -o directory",
                code=sim_batch.BATCH_JOB_CEILING_CODE,
            )


def prepare_model_uploads(
    path: str,
    reusable: dict[str, dict[str, Any]],
    pending: dict[str, dict[str, Any]],
    prepare: Callable[[int, str], BatchJobSpec],
    never_uploaded: Collection[str] = (),
) -> dict[int, BatchJobSpec]:
    """Seal new shards and verify every reused job before publishing the plan.

    A ``never_uploaded`` row has no job whose inputs could differ, so it is
    sealed like a new one. Each pending spec verifies its actual upload copies
    against this check.
    """
    uploads = {}
    for key, entry in {**reusable, **pending}.items():
        index = int(key)
        spec, digest = seal_shard_inputs(prepare(index, entry["job_id"]))
        has_job = key in reusable and key not in never_uploaded
        if has_job and entry.get("inputs_sha256") != digest:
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


def verify_recorded_jobs(
    manifest: sim_batch._ShardManifest,
    request: dict[str, Any],
    config: sim_batch.BatchConfig,
    identity: dict[str, Any],
    *,
    submit_only: bool,
    attach: bool,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Verify the identity accompanying a resumed map's loaded rows before any
    of its jobs is reused, then record where they were found."""
    operation = "--submit-only" if submit_only else "--attach" if attach else "--resume"
    stored = manifest._location
    mismatch = shard_map_mismatch(stored, request, require_digest=submit_only)
    # The map's reader already refused a submit whose recorded digest differs in
    # more than batch settings (issue #10900); an attach or resume has no such
    # allowance, and a submit needs some digest to compare.
    if mismatch is not None and (
        not submit_only or stored.get("request_sha256") is None
    ):
        raise SimError(
            f"{operation}: shard map {manifest.path}: {mismatch}. "
            "Use the original request to collect with --attach or finish with "
            "--resume, or use a distinct -o directory for this request",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )
    if submit_only:
        refuse_capped_submit(manifest.hosts, config.max_concurrent_jobs, "a request")
    verify_corner_location(
        manifest.path,
        {**stored, "shards": manifest.prior.values()},
        request,
        config,
        operation,
        runner,
    )
    stored.update(job_location(config))
    dispatch_digest = sim_batch_shard_map.DISPATCH_DIGEST_FIELD
    if submit_only and (mismatch is not None or stored.get("request_sha256") is None):
        # A batch-only change, or jobs verified by the blocking dispatch digest.
        stored.update(identity)
    elif (
        operation == "--resume"
        and stored.get(dispatch_digest) != identity[dispatch_digest]
    ):
        # A replacement can use different settings from jobs the resume kept.
        stored.pop(dispatch_digest, None)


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
    if artifacts_dir is None or resolve_fingerprint(shard_fingerprint) is None:
        raise SimError(
            "--submit-only on a sharded request needs an artifacts dir and a "
            "request fingerprint to write the shard map",
            code=SUBMIT_ONLY_UNSUPPORTED_CODE,
        )
    return sim_batch.open_shard_manifest(
        artifacts_dir,
        shard_fingerprint,
        hosts or 1,
        resume=True,
        config=config,
        request=request,
        submit_only=True,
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
    job_bound_s: float,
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
    uploaded: dict[str, str] = {}

    def admit(
        reusable: sim_batch._ShardEntries, pending: sim_batch._ShardEntries
    ) -> None:
        uploaded.update(uploaded_unlaunched(reusable, config, runner=runner))
        verify_uploaded_bounds(
            manifest.path, uploaded, config, job_bound_s, runner=runner
        )
        if sim_staging.stage_model_inputs_requested(request):
            never_uploaded = {
                key
                for key, entry in reusable.items()
                if entry.get("state") == "pending" and key not in uploaded
            }
            model_uploads.update(
                prepare_model_uploads(
                    manifest.path, reusable, pending, prepare, never_uploaded
                )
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
                if state == "pending" and str(index) in uploaded:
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
