"""Detached submission and retry of split deck lists.

The output-directory lock covers map selection, validation and launch. The
map records the whole plan before the first upload. A fresh client can run
the same submit to launch the remaining jobs, or attach to collect them.
"""

from __future__ import annotations

import os
import tempfile
import threading
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_launch_process,
    sim_batch_owner,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_batch_submit_record,
    sim_batch_transport,
    sim_decks,
    sim_decks_batch,
    sim_decks_inputs,
    sim_decks_jobs,
    sim_decks_shard_map,
    sim_decks_split,
    sim_decks_split_outputs,
    sim_outdir,
)
from .output_lock import hold_output_dir, owns_run
from .sim_batch_prelaunch import reconcile_engine_minimum
from .sim_batch_refusal import (
    BatchLaunchUnknown,
    SplitSubmitUnconfirmed,
    unfinished_shard_cause,
)
from .sim_decks_jobs import REPORT_OUT_COLLISION_CODE as REPORT_OUT_COLLISION_CODE
from .sim_errors import SimError
from .sim_report_destination import enable_error_report

#: ``error.code`` of a submit whose effective concurrency cap is below its
#: shard count.
CONCURRENCY_CAP_CODE = sim_batch_shards.SUBMIT_ONLY_CONCURRENCY_CAP_CODE
#: ``error.code`` of an output directory that already holds a shard map.
SHARD_MAP_EXISTS_CODE = "batch_shard_manifest_exists"
#: ``error.code`` of a shard map that could not be written.
SHARD_MAP_UNWRITABLE_CODE = sim_decks_shard_map.SHARD_MAP_UNWRITABLE_CODE


@dataclass(frozen=True)
class _Slice:
    index: int
    ids: list[str]
    config: sim_batch.BatchConfig
    spec: sim_batch.BatchJobSpec
    ceiling: dict[str, Any]


@owns_run
def submit(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    request_dir: str,
    *,
    outdir: str,
    artifacts_dir: str | None,
    report_out: str | None = None,
    capacity_wait_flag: float | None = None,
    submit_token: str | None = None,
    _ownership: ExitStack,
) -> dict[str, Any]:
    """``--submit-only`` for the deck list ``request``: the one job's
    receipt, or the recorded shards when the list is split or ``outdir`` holds
    a shard map, both of which refuse ``submit_token`` (issue #10745).
    ``outdir`` is the resolved deck output directory a split writes its map
    under; ``artifacts_dir`` is ``-o`` as given, which the CLI reuses for the
    implicit attach report. ``capacity_wait_flag`` is ``--wait-for-capacity``
    as the CLI gave it, so a shard's recorded ``capacity_wait.source`` says
    ``flag`` (issue #10200), as a blocking split run's does."""
    map_path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    digest = sim_batch_shards.request_sha256(request)
    hint = sim_outdir.deck_submit_hint(artifacts_dir, map_path, digest)
    _ownership.enter_context(hold_output_dir(outdir, hint=hint))
    _ownership.enter_context(sim_batch_owner.session())
    sim_decks_split_outputs.refuse_report_out(report_out, map_path)
    document = None
    if os.path.lexists(map_path):
        document = _resume_document(request, map_path, digest)
        slice_ids = document[sim_decks_split.SLICES_KEY]
    else:
        slices = sim_decks_split.plan_slices(request, units)
        if len(slices) == 1:
            # No map of its own, but --resume reads that name as one.
            sim_decks_jobs.refuse_record_collisions(outdir, units, report_out)
            files, worker = sim_decks.stage_deck_job(request, request_dir=request_dir)
            return sim_decks_batch._submit_decks_batch_only(
                request, files, worker, outdir=outdir, submit_token=submit_token
            )
        slice_ids = [[unit["id"] for unit in chunk] for chunk in slices]
    sim_batch_submit_record.refuse_sharded_token(
        submit_token, len(slice_ids), saved_map=document is not None
    )
    prepared = _prepare(
        request,
        slice_ids,
        request_dir=request_dir,
        capacity_wait_flag=capacity_wait_flag,
    )
    _refuse_capped_concurrency(prepared)
    sim_decks_split_outputs.check_collection_dirs(
        slice_ids, outdir, map_path, report_out, artifacts_dir
    )
    sim_decks_jobs.refuse_record_collisions(outdir, units, report_out)
    with tempfile.TemporaryDirectory(prefix="klt-deck-shards-") as staging:
        manifest, uploads = _record(request, prepared, map_path, document, staging)
        enable_error_report()
        _launch(manifest, prepared, uploads)
    return _receipt(request, prepared, manifest)


def _resume_document(request: dict[str, Any], path: str, digest: str) -> dict[str, Any]:
    """Accept only a complete deck plan for this request, including its overrides."""
    if os.path.islink(path) or not os.path.isfile(path):
        raise SimError(
            f"--submit-only: '{path}' is not a regular shard map. "
            "Use a different -o directory",
            code=SHARD_MAP_EXISTS_CODE,
        )
    doc = sim_decks_shard_map.load(request, path, action="--submit-only")
    if doc.get(sim_decks_shard_map.BLOCKING_RUN_KEY) is True:
        raise _mismatch(
            path, "the map records a blocking run. Recover it with --resume"
        )
    if doc.get("mode") != sim_decks.DECK_MODE:
        raise _mismatch(path, "the map does not record a deck-list submission")
    if doc.get("request_sha256") != digest or doc["fingerprint"] != digest:
        raise sim_batch_shards.mismatch_error(path, doc, digest, submit_only=True)
    ids = [i for chunk in doc[sim_decks_split.SLICES_KEY] for i in chunk]
    if ids != [d["id"] for d in request[sim_decks.DECKS_FIELD]]:
        raise _mismatch(
            path, "the recorded slices do not cover the decks in request order"
        )
    jobs: set[str] = set()
    for entry in doc["shards"]:
        job = entry.get("job_id")
        if (
            not (isinstance(job, str) and sim_batch_async._JOB_ID_RE.fullmatch(job))
            or job in jobs
        ):
            raise _mismatch(path, "invalid or duplicate recorded job ID")
        jobs.add(job)
        if entry.get("state") not in (
            "pending",
            *sim_batch._ShardManifest._STATE_FIELDS,
        ):
            raise _mismatch(
                path,
                f"shard {entry['index']} has unsupported state {entry.get('state')!r}",
            )
    return doc


def _mismatch(path: str, reason: str) -> SimError:
    return SimError(
        f"--submit-only cannot resume '{path}': {reason}. "
        "Use the original run settings or a distinct -o directory",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def _prepare(
    request: dict[str, Any],
    slices: list[list[str]],
    *,
    request_dir: str,
    capacity_wait_flag: float | None = None,
) -> list[_Slice]:
    """Stage, validate and assess every slice -- the blocking run's own
    preflight -- so a bad one refuses before the map is written."""
    prepared: list[_Slice] = []
    for index, ids in enumerate(slices):
        sub = sim_decks_split._slice_request(request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        try:
            config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
                sub, files, worker, capacity_wait_flag=capacity_wait_flag
            )
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        prepared.append(_Slice(index, ids, config, spec, ceiling))
    configs = reconcile_engine_minimum(request, [item.config for item in prepared])
    return [replace(item, config=c) for item, c in zip(prepared, configs, strict=True)]


def _refuse_capped_concurrency(prepared: list[_Slice]) -> None:
    """A submit cannot honor ``batch.max_concurrent_jobs`` below the shard
    count; the same preflight applies to a retry."""
    sim_batch_shards.refuse_capped_submit(
        len(prepared), prepared[0].config.max_concurrent_jobs, "a deck list"
    )


def _verify_location(
    request: dict[str, Any],
    document: dict[str, Any],
    config: sim_batch.BatchConfig,
    path: str,
) -> None:
    if reason := sim_decks_shard_map.location_mismatch(document, config, request):
        raise _mismatch(path, reason)


def _verify_inputs(
    prepared: list[_Slice],
    manifest: sim_decks_shard_map.DeckShardManifest,
    staging: str,
) -> dict[int, str]:
    """Check every shard before looking up jobs. The request digest covers
    file paths, so even a collected job can belong to an earlier edit."""
    roots = {}
    for item in prepared:
        expected = manifest.prior[str(item.index)].get("inputs_sha256")
        if not expected:
            raise _mismatch(
                manifest.path,
                f"cannot verify the staged inputs for shard {item.index} "
                "(missing inputs_sha256)",
            )
        roots[item.index], digest = sim_decks_shard_map.stage_inputs(
            item.spec, item.index, staging
        )
        if digest != expected:
            raise _mismatch(
                manifest.path, f"staged inputs for shard {item.index} have changed"
            )
    return roots


def _record(
    request: dict[str, Any],
    prepared: list[_Slice],
    path: str,
    document: dict[str, Any] | None,
    staging: str,
) -> tuple[sim_decks_shard_map.DeckShardManifest, dict[int, str]]:
    """Record a new plan or verify the entire recorded plan before dispatch."""
    try:
        location = sim_decks_shard_map.job_location(prepared[0].config)
        if any(
            sim_decks_shard_map.job_location(item.config) != location
            for item in prepared
        ):
            raise _mismatch(path, "shards resolved to different batch locations")
        if document is None:
            return _new_plan(request, prepared, path, location, staging)
        manifest = sim_decks_shard_map.DeckShardManifest.from_document(path, document)
        roots = _verify_inputs(prepared, manifest, staging)
        _verify_location(request, document, prepared[0].config, path)
        manifest._location.update(
            sim_decks_shard_map.admit(
                path, request, document, prepared[0].config, "--submit-only"
            )
        )
        uploads = {}
        for item in prepared:
            entry = manifest.prior[str(item.index)]
            if entry["state"] == "pending" and not sim_batch.job_exists(
                item.config, entry["job_id"]
            ):
                uploads[item.index] = roots[item.index]
        if any(e["state"] in ("pending", "submitted") for e in manifest.prior.values()):
            manifest.flush()
        return manifest, uploads
    except sim_batch.BatchError as exc:
        raise SimError(
            f"--submit-only: cannot verify jobs in '{path}': {exc}", code=exc.code
        ) from exc
    except OSError as exc:
        raise _mismatch(path, f"cannot read staged inputs: {exc}") from exc


def _new_plan(
    request: dict[str, Any],
    prepared: list[_Slice],
    path: str,
    location: dict[str, Any],
    staging: str,
) -> tuple[sim_decks_shard_map.DeckShardManifest, dict[int, str]]:
    """Record the whole plan -- every slice's inputs digest and job id --
    before the first launch. Each shard's entry records its own ceiling
    assessment (issue #10200): the receipt reports only the largest slice's,
    and a later ``--attach`` has no other source for the others."""
    prior = {}
    uploads = {}
    for item in prepared:
        uploads[item.index], digest = sim_decks_shard_map.stage_inputs(
            item.spec, item.index, staging
        )
        prior[str(item.index)] = sim_batch_shard_map.pending_entry(
            item.index,
            sim_batch.new_job_id(),
            sim_decks_split.units_digest(item.ids),
            inputs_sha256=digest,
            job_ceiling=item.ceiling,
            deck_inputs=sim_decks_inputs.staged_digests(uploads[item.index]),
            location=location,
        )
    manifest = sim_decks_shard_map.DeckShardManifest(
        path,
        sim_batch_shards.request_sha256(request),
        len(prepared),
        prior=prior,
        location={
            **location,
            **sim_decks_shard_map.admit(path, request, {}, prepared[0].config, "run"),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": sim_decks.DECK_MODE,
            sim_decks_split.SLICES_KEY: [item.ids for item in prepared],
        },
    )
    manifest.flush()
    return manifest, uploads


def _launch(
    manifest: sim_batch._ShardManifest,
    prepared: list[_Slice],
    uploads: dict[int, str],
) -> None:
    eligible = [
        item
        for item in prepared
        if manifest.prior[str(item.index)]["state"] in ("pending", "submitted")
    ]
    errors = {}
    if eligible:
        watch = sim_batch._CapacityWatch(len(prepared))
        indices = [item.index for item in eligible]
        watch.start_retry_pass(indices)
        # The event is never set: a handled signal's stop latch ends the wait.
        watch.sleep = sim_batch._abortable_sleep(threading.Event())
        results, _ = sim_batch_launch_process.stoppable_map(
            partial(_launch_shard, manifest, watch, uploads), eligible, len(eligible)
        )
        errors = dict(zip(indices, results, strict=True))
    # All workers settled. Report every unfinished job in stable shard order.
    failures = []
    causes = []
    unconfirmed = []
    for entry in manifest._merged_entries():
        error = errors.get(entry["index"])
        state = entry["state"]
        if state in ("launched", "collected") and error is None:
            continue
        error = unfinished_shard_cause(error, state, entry["job_id"], manifest.path)
        if state == "launching":
            unconfirmed.append(entry["job_id"])
        reason = "launch outcome unknown" if state == "launching" else state
        failures.append(
            f"shard {entry['index']} (job {entry['job_id']}): {reason}"
            + (f" ({error})" if error else "")
        )
        if error is not None:
            causes.append(error)
    if failures:
        # An unknown launch may still start, so it outranks a settled failure:
        # callers branch on the code and need that job's id.
        cause = min(causes, key=lambda e: not isinstance(e, BatchLaunchUnknown))
        code = cause.code or "batch_error"
        listed = "\n".join(failures)
        failure = f"--submit-only: {listed}\nShard map '{manifest.path}' retained."
        if unconfirmed:
            raise SplitSubmitUnconfirmed(
                failure, unconfirmed, manifest.path, code=code
            ) from cause
        raise SimError(
            f"{failure} Re-run the same --submit-only to retry eligible shards, "
            "or use --attach with --collect-partial.",
            code=code,
            carried=(manifest.path,),
        ) from cause


def _launch_shard(
    manifest: sim_batch._ShardManifest,
    watch: sim_batch._CapacityWatch,
    uploads: dict[int, str],
    item: _Slice,
) -> sim_batch.BatchError | SimError | None:
    index = item.index
    job_id = manifest.prior[str(index)]["job_id"]
    try:
        sim_batch_launch_process.refuse_if_stopped(job_id)
        with sim_batch_transport.scope_sharded_metadata_env():
            if index in uploads:
                sim_batch.submit_job(
                    item.config,
                    job_id,
                    item.spec,
                    staged_inputs_root=uploads[index],
                    unit_count=len(item.ids),
                    shard=(index, manifest.hosts),
                )
            manifest.mark(index, "submitted")
            _, observed = watch.launch(
                item.config, job_id, index, on_phase=partial(manifest.mark, index)
            )
        manifest.mark(index, "launched")
        # The wait this launch observed is the shard's provenance (issue
        # #10200): a fresh client's --attach launched nothing, so the map
        # is the only place it can read it from.
        sim_decks_shard_map.annotate(
            manifest, index, **sim_batch.capacity_wait_field(item.config, observed)
        )
    except (sim_batch.BatchError, SimError) as exc:
        return exc
    finally:
        watch.finished(index)
    return None


def _receipt(
    request: dict[str, Any],
    prepared: list[_Slice],
    manifest: sim_batch._ShardManifest,
) -> dict[str, Any]:
    """The corner path's sharded receipt for the deck slices: each shard's
    slice of the request's deck order, the map, and the assessment of the
    shard with the greatest time bound."""
    shards = []
    unit_start = 0
    for item in prepared:
        job_id = manifest.prior[str(item.index)]["job_id"]
        shards.append(
            {
                "index": item.index,
                "job_id": job_id,
                "job_uri": sim_batch.job_uri(item.config, job_id),
                "unit_start": unit_start,
                "unit_count": len(item.ids),
            }
        )
        unit_start += len(item.ids)
    config0 = prepared[0].config
    largest = max(prepared, key=lambda item: item.ceiling["job_bound_s"])
    return {
        "schema_version": sim_batch_async.ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        "sharded": True,
        "shards": shards,
        "manifest_path": manifest.path,
        "bucket": config0.bucket,
        "region": config0.region,
        "jobs_prefix": config0.jobs_prefix,
        "launched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_sha256": sim_batch_shards.request_sha256(request),
        "unit_count": unit_start,
        "job_ceiling": largest.ceiling,
    } | sim_decks_batch.prelaunch_diagnostics_field(request, config0)
