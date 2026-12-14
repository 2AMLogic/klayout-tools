"""``--submit-only`` for a deck list (issues #3958, #9904).

For a list the unit cap splits, the submit half of
:func:`sim_decks_split.run_split`: one batch job per slice is uploaded and
launched, nothing is polled or collected, and the caller gets the sharded
submission payload the corner path's ``--submit-only`` returns --
per-shard job identities and the ``batch-shards.json`` path a later
``--attach <map>`` collects. A list that fits stays the one job it always
was.

A re-run with the same request and ``-o`` reuses that map (the corner
path's rule, issue #4686): a shard that already has a job id keeps it. One
recorded ``pending`` is uploaded, one ``submitted`` but never launched is
launched, and a shard that is launching, launched, collected or failed is
left alone. So a profile too full to launch every shard costs a re-run of
the same command, never a second set of uploads: that re-run exits ``0``
once every shard has launched, and a run that could not launch them all
fails, naming each shard that still needs launch.
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_plan,
    sim_batch_shards,
    sim_decks,
    sim_decks_split,
)
from .sim_decks_split_launch import SplitLaunchWatch
from .sim_errors import SimError


def submit_only(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    request_dir: str,
    artifacts_dir: str | None,
) -> dict[str, Any]:
    """``--submit-only`` for a deck list: the sharded payload when the unit
    cap cuts ``units`` into several slices (issue #9904), else the one job's
    receipt (:func:`sim_decks._submit_decks_batch_only`, issue #3958)."""
    slices = sim_decks_split.plan_slices(request, units)
    if len(slices) < 2:
        files, worker_request = sim_decks.stage_deck_job(
            request, request_dir=request_dir
        )
        return sim_decks._submit_decks_batch_only(
            request, files, worker_request, artifacts_dir=artifacts_dir
        )
    return _submit_split(
        request, slices, request_dir=request_dir, artifacts_dir=artifacts_dir
    )


def _submit_split(
    request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
    artifacts_dir: str | None,
) -> dict[str, Any]:
    """Submit and launch one job per slice of ``request`` without waiting,
    and return the sharded submission payload. Every slice is staged and
    validated before the first S3 write. The shard map goes under
    ``artifacts_dir`` (the deck outdir when none is given), where the
    blocking run writes it too."""
    prepared = sim_decks_split._prepare_slices(slices, request, request_dir=request_dir)
    outdir = sim_decks.resolve_deck_outdir(artifacts_dir, request_dir)
    manifest = sim_decks_split._open_manifest(
        request, prepared, outdir=outdir, resume=True, submit_only=True
    )
    plan = [_plan_shard(manifest, item) for item in prepared]
    watch = SplitLaunchWatch(len(prepared))
    config0 = prepared[0][2]
    cap = config0.max_concurrent_jobs or len(prepared)
    with ThreadPoolExecutor(max_workers=max(1, min(cap, len(prepared)))) as pool:
        failures = [
            failure
            for failure in pool.map(
                lambda shard: _submit_shard(shard, manifest, watch), plan
            )
            if failure is not None
        ]
    manifest.flush()
    if failures:
        watch.watch.summary()
        raise _not_launched(failures, len(prepared), manifest.path)
    watch.close(manifest)
    return _payload(request, prepared, plan, manifest)


def _plan_shard(manifest: Any, item: tuple[Any, ...]) -> dict[str, Any]:
    """What this run does with one shard: the map's job id and state where it
    has an entry for this slice, else a job id minted now (state ``new``)."""
    index, ids, config, spec, _worker, ceiling = item
    prior = manifest.prior.get(str(index))
    digest = sim_decks_split.units_digest(ids)
    if prior is None or prior["units_sha256"] != digest:
        job_id, state = sim_batch.new_job_id(), "new"
        manifest.record(index, job_id, digest)
    else:
        job_id, state = str(prior["job_id"]), str(prior.get("state") or "launched")
    return {
        "index": index,
        "config": config,
        "spec": spec,
        "job_id": job_id,
        "state": state,
        "unit_count": len(ids),
        "ceiling": ceiling,
    }


def _submit_shard(
    shard: dict[str, Any], manifest: Any, watch: SplitLaunchWatch
) -> dict[str, Any] | None:
    """Advance one shard as far as its recorded state allows; returns the
    failure of a shard that could not be submitted or launched, else
    ``None``. ``shard["state"]`` ends as the state the map records. A shard
    still ``pending`` in the map is checked for an upload an earlier run
    finished without recording it."""
    index, job_id, config = shard["index"], shard["job_id"], shard["config"]
    try:
        state = shard["state"]
        if state == "pending" and sim_batch.job_exists(config, job_id):
            manifest.mark(index, "submitted")
            state = "submitted"
        if state == "new":
            watch.submit(config, job_id, shard["spec"], manifest=manifest, index=index)
            state = "submitted"
        if state == "submitted":
            watch.launch(config, job_id, manifest=manifest, index=index)
            state = "launched"
        elif state == "launching":
            print(
                f"klt sim: notice: shard {index} (job {job_id}) was being "
                "launched when an earlier submit stopped; not launching it "
                "again -- --attach will report it if it never started",
                file=sys.stderr,
            )
        shard["state"] = state
        return None
    except sim_batch.BatchError as exc:
        return {"index": index, "job_id": job_id, "code": exc.code, "message": str(exc)}
    finally:
        watch.finished(index, collected=False)


def _not_launched(failures: list[dict[str, Any]], total: int, path: str) -> SimError:
    """The error of a run that left shards unlaunched: every one named with
    its job, why its submit or launch ended, and the way to resume under
    the same job ids."""
    named = "; ".join(
        f"shard {f['index']} ({f['job_id']}): {f['message']}" for f in failures
    )
    return SimError(
        f"batch backend failed: {named}. {len(failures)} of {total} deck "
        f"shard(s) not launched (shard map: {path}); re-run the same "
        "--submit-only command with the same -o to submit or launch what is "
        "missing under the same job ids, or --attach the shard map with "
        "--collect-partial to collect the launched shards meanwhile",
        code=failures[0]["code"] or "batch_error",
    )


def _payload(
    request: dict[str, Any],
    prepared: list[tuple[Any, ...]],
    plan: list[dict[str, Any]],
    manifest: Any,
) -> dict[str, Any]:
    """The sharded submission payload; ``job_ceiling`` is the assessment of
    the largest shard, as for a sharded corner submit."""
    config0 = prepared[0][2]
    shards: list[dict[str, Any]] = []
    unit_start = 0
    for shard, item in zip(plan, prepared, strict=True):
        index, ids, config, *_rest = item
        shards.append(
            {
                "index": index,
                "job_id": shard["job_id"],
                "job_uri": sim_batch.job_uri(config, shard["job_id"]),
                "unit_start": unit_start,
                "unit_count": len(ids),
                "state": shard["state"],
            }
        )
        unit_start += len(ids)
    largest = max(prepared, key=lambda item: len(item[1]))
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
        "job_ceiling": largest[5],
    } | sim_batch_plan.prelaunch_diagnostics_field(config0)
