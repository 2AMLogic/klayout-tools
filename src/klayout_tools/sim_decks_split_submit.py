"""Detached submission and retry of split deck lists.

The output-directory lock covers map selection, validation and launch. The
map records the whole plan before the first upload. A fresh client can run
the same submit to launch the remaining jobs, or attach to collect them.
"""

from __future__ import annotations

import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_batch_transport,
    sim_decks,
    sim_decks_batch,
    sim_decks_shard_map,
    sim_decks_split,
)
from ._digest import sha256_file_required
from .output_lock import hold_output_dir
from .sim_batch_refusal import BatchLaunchUnknown, unfinished_shard_cause
from .sim_errors import SimError

#: ``error.code`` of a submit whose effective concurrency cap is below its
#: shard count.
CONCURRENCY_CAP_CODE = "submit_only_concurrency_cap"
#: ``error.code`` when the receipt or implicit attach report would replace the map.
REPORT_OUT_COLLISION_CODE = "batch_shard_manifest_report_out"
#: A submit output would occupy a directory needed to collect a deck.
DECK_DIRECTORY_COLLISION_CODE = "batch_deck_directory_collision"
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


def submit(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    request_dir: str,
    *,
    outdir: str,
    artifacts_dir: str | None,
    report_out: str | None = None,
    capacity_wait_flag: float | None = None,
) -> dict[str, Any]:
    """``--submit-only`` for the deck list ``request``: the one job's
    receipt, or the recorded shards when the list is split.
    ``outdir`` is the resolved deck output directory a split writes its map
    under; ``artifacts_dir`` is ``-o`` as given, which the CLI reuses for the
    implicit attach report. ``capacity_wait_flag`` is ``--wait-for-capacity``
    as the CLI gave it, so a shard's recorded ``capacity_wait.source`` says
    ``flag`` (issue #10200), as a blocking split run's does."""
    map_path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    with hold_output_dir(outdir):
        document = None
        if os.path.lexists(map_path):
            document = _resume_document(request, map_path)
            slice_ids = document[sim_decks_split.SLICES_KEY]
        else:
            slices = sim_decks_split.plan_slices(request, units)
            if len(slices) == 1:
                files, worker = sim_decks.stage_deck_job(
                    request, request_dir=request_dir
                )
                return sim_decks_batch._submit_decks_batch_only(
                    request,
                    files,
                    worker,
                    artifacts_dir=outdir if artifacts_dir is not None else None,
                )
            slice_ids = [[unit["id"] for unit in chunk] for chunk in slices]
        _refuse_report_out(report_out, map_path)
        prepared = _prepare(
            request,
            slice_ids,
            request_dir=request_dir,
            capacity_wait_flag=capacity_wait_flag,
        )
        _refuse_capped_concurrency(prepared)
        _check_collection_dirs(prepared, outdir, map_path, report_out, artifacts_dir)
        with tempfile.TemporaryDirectory(prefix="klt-deck-shards-") as staging:
            manifest, uploads = _record(request, prepared, map_path, document, staging)
            _launch(manifest, prepared, uploads)
        return _receipt(request, prepared, manifest)


def _resume_document(request: dict[str, Any], path: str) -> dict[str, Any]:
    """Accept only a complete deck plan for this request, including its overrides."""
    if os.path.islink(path) or not os.path.isfile(path):
        raise SimError(
            f"--submit-only: '{path}' is not a regular shard map. "
            "Use a different -o directory",
            code=SHARD_MAP_EXISTS_CODE,
        )
    doc = sim_decks_shard_map.load(request, path, action="--submit-only")
    digest = sim_batch_shards.request_sha256(request)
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


def _refuse_report_out(report_out: str | None, map_path: str) -> None:
    """Check the caller's receipt destination against the actual split map."""
    if report_out and os.path.realpath(report_out) == os.path.realpath(map_path):
        raise SimError(
            f"--report-out '{report_out}' is the shard map this --submit-only "
            f"writes ('{map_path}'): the submitted receipt would replace the only "
            "map --attach can read. Pass another --report-out path",
            code=REPORT_OUT_COLLISION_CODE,
        )


def _check_collection_dirs(
    prepared: list[_Slice],
    outdir: str,
    map_path: str,
    report_out: str | None,
    artifacts_dir: str | None,
) -> None:
    """Reserve the files written at submit, on each worker, and at attach."""
    resolved_map = os.path.realpath(map_path)
    outputs = {resolved_map: f"the shard map '{map_path}'"}
    if artifacts_dir:
        report = os.path.join(artifacts_dir, sim_batch.BATCH_REPORT_FILENAME)
        resolved_report = os.path.realpath(report)
        if resolved_report == resolved_map:
            raise SimError(
                f"The implicit attach report '{report}' resolves to the shard map "
                f"'{map_path}' and would replace it during collection. "
                "Move the report path or choose a different -o directory",
                code=REPORT_OUT_COLLISION_CODE,
            )
        outputs[resolved_report] = f"the attach report '{report}'"
    if report_out:
        outputs[os.path.realpath(report_out)] = f"--report-out '{report_out}'"
    for shard in prepared:
        for deck_id in shard.ids:
            directory = os.path.join(outdir, deck_id)
            output = outputs.get(os.path.realpath(directory))
            if deck_id == sim_batch.BATCH_REPORT_FILENAME:
                output = f"the worker report '{deck_id}'"
            if output is not None:
                raise SimError(
                    f"Deck '{deck_id}' needs the directory '{directory}', "
                    f"which conflicts with {output}",
                    code=DECK_DIRECTORY_COLLISION_CODE,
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
    prepared = []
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
    return prepared


def _refuse_capped_concurrency(prepared: list[_Slice]) -> None:
    """A submit cannot honor ``batch.max_concurrent_jobs`` below the shard
    count: the blocking run starts a queued slice as an earlier one is
    *collected*, and a submit-only client collects nothing, so the queued
    slices would never launch. The same preflight applies to a retry."""
    cap = prepared[0].config.max_concurrent_jobs
    if cap is not None and cap < len(prepared):
        raise SimError(
            f"--submit-only cannot submit a deck list split into {len(prepared)} "
            f"batch jobs under batch.max_concurrent_jobs = {cap}: a submit-only "
            "client launches every job before it exits, so it cannot start the "
            f"other {len(prepared) - cap} later. Raise the cap to at least "
            f"{len(prepared)}, unset it, or run without --submit-only",
            code=CONCURRENCY_CAP_CODE,
        )


def _stage_inputs(item: _Slice, staging: str) -> tuple[str, str]:
    """Hash the private upload tree, including request.json, before dispatch."""
    root = sim_batch_transport.stage_job_inputs(
        item.spec, os.path.join(staging, str(item.index))
    )
    hashes = {
        inp.name: sha256_file_required(os.path.join(root, inp.name))
        for inp in item.spec.inputs
    }
    return root, sim_batch_shards._canonical_sha256(hashes)


def _location(config: sim_batch.BatchConfig) -> dict[str, Any]:
    # The bucket name can contain the account number. Keep it out of the map.
    return {
        "jobs_prefix": config.jobs_prefix,
        "region": config.region,
        "profile": config.profile,
        "bucket_sha256": sim_batch_shards._canonical_sha256(config.bucket),
    }


def _verify_location(
    request: dict[str, Any],
    document: dict[str, Any],
    config: sim_batch.BatchConfig,
    path: str,
) -> None:
    location = _location(config)
    if "bucket_sha256" not in document:
        # Older submit-only maps omitted the bucket. An explicit request pins
        # it. Otherwise confirm an original job at the resolved location.
        del location["bucket_sha256"]
        if not request.get("batch", {}).get("bucket") and not any(
            sim_batch.job_exists(config, e["job_id"]) for e in document["shards"]
        ):
            raise _mismatch(path, "cannot verify the bucket of this older map")
    if any(k not in document or document[k] != v for k, v in location.items()):
        raise _mismatch(path, "the resolved batch job location differs from the map")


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
        roots[item.index], digest = _stage_inputs(item, staging)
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
        location = _location(prepared[0].config)
        if any(_location(item.config) != location for item in prepared):
            raise _mismatch(path, "shards resolved to different batch locations")
        if document is None:
            return _new_plan(request, prepared, path, location, staging)
        manifest = sim_decks_shard_map.DeckShardManifest.from_document(path, document)
        roots = _verify_inputs(prepared, manifest, staging)
        _verify_location(request, document, prepared[0].config, path)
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
        uploads[item.index], digest = _stage_inputs(item, staging)
        prior[str(item.index)] = sim_batch_shard_map.pending_entry(
            item.index,
            sim_batch.new_job_id(),
            sim_decks_split.units_digest(item.ids),
            inputs_sha256=digest,
            job_ceiling=item.ceiling,
        )
    manifest = sim_decks_shard_map.DeckShardManifest(
        path,
        sim_batch_shards.request_sha256(request),
        len(prepared),
        prior=prior,
        location={
            **location,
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
        with ThreadPoolExecutor(max_workers=len(eligible)) as pool:
            results = pool.map(
                partial(_launch_shard, manifest, watch, uploads), eligible
            )
            errors = dict(zip(indices, results, strict=True))
    # All workers settled. Report every unfinished job in stable shard order.
    failures = []
    causes = []
    for entry in manifest._merged_entries():
        error = errors.get(entry["index"])
        state = entry["state"]
        if state in ("launched", "collected") and error is None:
            continue
        error = unfinished_shard_cause(error, state, entry["job_id"], manifest.path)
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
        raise SimError(
            "--submit-only: "
            + "\n".join(failures)
            + f"\nShard map '{manifest.path}' retained. Re-run the same --submit-only "
            "to retry eligible shards, or use --attach with --collect-partial.",
            code=cause.code or "batch_error",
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
        with sim_batch_transport.scope_sharded_metadata_env():
            if index in uploads:
                sim_batch.submit_job(
                    item.config, job_id, item.spec, staged_inputs_root=uploads[index]
                )
            manifest.mark(index, "submitted")
            observed = watch.launch(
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
        "launched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_sha256": sim_batch_shards.request_sha256(request),
        "unit_count": unit_start,
        "job_ceiling": largest.ceiling,
    } | sim_decks_batch.prelaunch_diagnostics_field(request, config0)
