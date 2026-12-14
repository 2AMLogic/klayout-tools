"""``--submit-only`` for a deck list (issues #3958, #9904).

For a list the unit cap splits, the submit half of
:func:`sim_decks_split.run_split`: one batch job per slice is uploaded and
launched without polling for completion or collecting results. The caller
gets the sharded submission payload the corner path's ``--submit-only`` returns:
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

A concurrency cap can defer shards until a later run. A status read may
free a slot, but this client never waits for a running job to finish.
"""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import partial
from typing import Any

from . import (
    output_lock,
    sim_batch,
    sim_batch_async,
    sim_batch_plan,
    sim_batch_shards,
    sim_decks,
    sim_decks_split,
)
from .sim_decks_split_launch import SplitLaunchWatch
from .sim_errors import SimError

_AWAITING_LAUNCH = {"new", "pending", "submitted"}
_POSSIBLY_ACTIVE = {"launching", "launched"}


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
    outdir = sim_decks.resolve_deck_outdir(artifacts_dir, request_dir)
    with output_lock.hold_output_dir(outdir):
        return _submit_split(request, slices, request_dir=request_dir, outdir=outdir)


def _submit_split(
    request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, Any]:
    """Submit and launch one job per slice of ``request`` without waiting,
    and return the sharded submission payload. Every slice is staged and
    validated before the first S3 write. The shard map goes under the same
    deck outdir as in a blocking run."""
    prepared = sim_decks_split._prepare_slices(slices, request, request_dir=request_dir)
    manifest = sim_decks_split._open_manifest(
        request, prepared, outdir=outdir, resume=True, submit_only=True
    )
    plan = [_plan_shard(manifest, item) for item in prepared]
    watch = SplitLaunchWatch(len(prepared))
    cap = min(prepared[0][2].max_concurrent_jobs or len(plan), len(plan))
    failures = _launch_available(plan, manifest, watch, cap)
    manifest.flush()
    if failures:
        watch.watch.summary()
        raise _not_launched(failures, len(prepared), manifest.path)
    watch.close(manifest)
    return _payload(request, prepared, plan, manifest)


def _launch_available(
    plan: list[dict[str, Any]],
    manifest: sim_batch._ShardManifest,
    watch: SplitLaunchWatch,
    cap: int,
) -> list[dict[str, Any]]:
    """Admit work as slots open. A status read can free slots between launches.

    If every slot is still in use, return the rest for a later invocation
    without waiting for a job to finish. Missing status consumes a slot:
    the job could still be starting or its launch outcome could be unknown.
    """
    pending = [shard for shard in plan if shard["state"] in _AWAITING_LAUNCH]
    active = [shard for shard in plan if shard["state"] in _POSSIBLY_ACTIVE]
    for shard in plan:
        watch.watch.seed(shard["index"], shard["state"])
        if shard["state"] == "launching":
            print(
                f"klt sim: notice: shard {shard['index']} (job {shard['job_id']}) "
                "was being launched when an earlier submit stopped; not launching "
                "it again -- --attach will report it if it never started",
                file=sys.stderr,
            )
    watch.watch.start_retry_pass([shard["index"] for shard in pending])
    failures: list[dict[str, Any]] = []
    advance = partial(_submit_shard, manifest=manifest, watch=watch)
    with ThreadPoolExecutor(max_workers=cap) as pool:
        while pending:
            if len(active) + len(pending) > cap:
                still_active = pool.map(_is_active, active)
                active = [
                    shard
                    for shard, busy in zip(active, still_active, strict=True)
                    if busy
                ]
            slots = cap - len(active)
            if slots <= 0:
                failures.extend(
                    _failure(
                        shard,
                        sim_batch.BATCH_CONCURRENCY_CAP_CODE,
                        f"max_concurrent_jobs={cap} has no free launch slots",
                    )
                    for shard in pending
                )
                break
            wave, pending = pending[:slots], pending[slots:]
            failures.extend(error for error in pool.map(advance, wave) if error)
            active.extend(shard for shard in wave if shard["state"] in _POSSIBLY_ACTIVE)
    return failures


def _is_active(shard: dict[str, Any]) -> bool:
    status = sim_batch._read_status(
        shard["config"], shard["job_id"], sim_batch._run_subprocess
    )
    return (status or {}).get("state") not in sim_batch.BATCH_TERMINAL_STATES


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

    def record_state(state: str) -> None:
        shard["state"] = "submitted" if state == "launch_refused" else state

    try:
        state = shard["state"]
        if state != "submitted":
            if state == "pending" and sim_batch.job_exists(config, job_id):
                manifest.mark(index, "submitted")
            else:
                watch.submit(
                    config, job_id, shard["spec"], manifest=manifest, index=index
                )
            record_state("submitted")
        watch.launch(
            config, job_id, manifest=manifest, index=index, record_state=record_state
        )
        return None
    except sim_batch.BatchError as exc:
        return _failure(shard, exc.code, str(exc))
    finally:
        watch.finished(index, collected=False)


def _failure(shard: dict[str, Any], code: str | None, message: str) -> dict[str, Any]:
    return {
        "index": shard["index"],
        "job_id": shard["job_id"],
        "code": code,
        "message": message,
    }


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
