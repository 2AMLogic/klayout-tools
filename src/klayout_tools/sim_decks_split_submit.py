"""``--submit-only`` for a deck list (issues #3958, #9904).

For a list the unit cap splits, the submit half of
:func:`sim_decks_split.run_split`: one batch job per slice is uploaded and
launched without polling for completion or collecting results. The caller
gets the sharded submission payload the corner path's ``--submit-only`` returns:
per-shard job identities and the ``batch-shards.json`` path a later
``--attach <map>`` collects. A list that fits stays the one job it always
was.

A re-run with the same request and ``-o`` uses the map's slices and job IDs.
A pending shard uploads only when its staged input digest matches the
recorded digest. A submitted shard can launch under its original ID, as can
one whose launch command could not be spawned. Shards already launched and
shards held after a runner mismatch are left alone. A retry checks worker
status before dispatching an existing job, including jobs the fleet picked
up while their map entries still awaited launch. A run
with a definitive pre-launch failure or a still-unknown launch outcome names
the affected shards and reports an incomplete submission.

A concurrency cap can defer shards until a later run. A status read may
free a slot, but this client never waits for a running job to finish.
"""

from __future__ import annotations

import os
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
    sim_decks_split_manifest,
)
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE, CANCELLED_STATE
from .sim_decks_split_launch import (
    INPUT_CHANGED_CODE,
    LAUNCH_UNKNOWN_CODE,
    STATUS_UNKNOWN_CODE,
    UNKNOWN_STATE,
    WORKER_STATES,
    SplitLaunchWatch,
    read_shard_state,
    status_unknown_error,
)
from .sim_errors import SimError

_AWAITING_LAUNCH = {"new", "pending", "submitted"}
_POSSIBLY_ACTIVE = {"launching", "launched", UNKNOWN_STATE}
#: Shards an earlier read left without an answer, and the failures it raised.
_UNSETTLED = {"launching", UNKNOWN_STATE}
_UNSETTLED_CODES = {STATUS_UNKNOWN_CODE, LAUNCH_UNKNOWN_CODE}
#: Failures that a re-run of the same command does not resolve.
_NOT_RETRYABLE = {
    BATCH_JOB_CANCELLED_CODE,
    sim_batch.BATCH_RUNNER_MISMATCH_CODE,
    INPUT_CHANGED_CODE,
    LAUNCH_UNKNOWN_CODE,
}


def submit_only(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    request_dir: str,
    artifacts_dir: str | None,
    resume: bool,
) -> dict[str, Any]:
    """``--submit-only`` for a deck list: the sharded payload when the unit
    cap cuts ``units`` into several slices (issue #9904), else the one job's
    receipt (:func:`sim_decks._submit_decks_batch_only`, issue #3958)."""
    outdir = sim_decks.resolve_deck_outdir(artifacts_dir, request_dir)
    with output_lock.hold_output_dir(outdir):
        recorded = sim_decks_split_manifest.read_plan(
            os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME), request, units
        )
        if recorded is None:
            if resume:
                raise SimError(
                    "--submit-only with --resume/options.resume requires an existing "
                    "split deck shard map in the output directory",
                    code=sim_batch_async.SUBMIT_ONLY_UNSUPPORTED_CODE,
                )
            slices = sim_decks_split.plan_slices(request, units)
            if len(slices) == 1:
                files, worker_request = sim_decks.stage_deck_job(
                    request, request_dir=request_dir
                )
                return sim_decks._submit_decks_batch_only(
                    request, files, worker_request, artifacts_dir=artifacts_dir
                )
            recorded = slices, {}, {}
        return _submit_split(request, *recorded, request_dir=request_dir, outdir=outdir)


def _submit_split(
    request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    prior: dict[str, dict[str, Any]],
    location: dict[str, Any],
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, Any]:
    """Submit and launch one job per slice of ``request`` without waiting,
    and return the sharded submission payload. Every slice is staged and
    validated, and a recorded job location is checked, before the first S3
    write or map rewrite. The shard map goes under the same deck outdir as in
    a blocking run."""
    prepared = sim_decks_split._prepare_slices(slices, request, request_dir=request_dir)
    sim_decks_split_manifest.check_location(
        prepared[0].config,
        os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME),
        location,
        prior,
    )
    manifest = sim_decks_split_manifest.publish_plan(request, prepared, outdir, prior)
    plan = [
        _plan_shard(item, manifest.prior[str(item.index)], str(item.index) not in prior)
        for item in prepared
    ]
    watch = SplitLaunchWatch(len(prepared))
    cap = min(prepared[0].config.max_concurrent_jobs or len(plan), len(plan))
    failures = _launch_available(plan, manifest, watch, cap)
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
    without waiting for a job to finish. An inconclusive status read reserves
    a slot, since the job could already be running.
    """
    advance = partial(_submit_shard, manifest=manifest, watch=watch)
    with ThreadPoolExecutor(max_workers=cap) as pool:
        failures = _reconcile_launches(plan, manifest, pool)
        pending = [shard for shard in plan if shard["state"] in _AWAITING_LAUNCH]
        active = [shard for shard in plan if shard["state"] in _POSSIBLY_ACTIVE]
        for shard in plan:
            watch.watch.seed(shard["index"], shard["state"])
            if shard["state"] == "failed" and not shard["entry"].get("launched_at"):
                failures.append(_held_shard_failure(shard))
        watch.watch.start_retry_pass([shard["index"] for shard in pending])
        while pending:
            if len(active) + len(pending) > cap:
                active = _refresh_active(active, manifest, pool, failures)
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


def _refresh_active(
    active: list[dict[str, Any]],
    manifest: sim_batch._ShardManifest,
    pool: ThreadPoolExecutor,
    failures: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Read the status of every shard that may hold a slot; return the ones
    whose job has not finished.

    Record cancellations and evidence that an unsettled job started in the
    shard map. This supersedes any earlier inconclusive read, even if the
    status object is gone by the next retry.
    """
    unread = [shard for shard in active if not shard.get("observed_terminal")]
    states = {
        shard["index"]: state
        for shard, state in zip(unread, pool.map(_remote_state, unread), strict=True)
    }
    busy = []
    for shard in unread:
        state = states[shard["index"]]
        if state == CANCELLED_STATE or (
            shard["state"] in _UNSETTLED and state in WORKER_STATES
        ):
            failures[:] = [
                failure
                for failure in failures
                if failure["index"] != shard["index"]
                or failure["code"] not in _UNSETTLED_CODES
            ]
            if failure := _observe_job(shard, state, manifest):
                failures.append(failure)
        if state not in sim_batch.BATCH_TERMINAL_STATES:
            busy.append(shard)
    return busy


def _remote_state(shard: dict[str, Any]) -> str:
    return read_shard_state(shard["config"], shard["job_id"])


def _reconcile_launches(
    plan: list[dict[str, Any]],
    manifest: sim_batch._ShardManifest,
    pool: ThreadPoolExecutor,
) -> list[dict[str, Any]]:
    """Check all recorded jobs that might otherwise launch or consume a slot."""
    recorded = [
        shard
        for shard in plan
        if shard["state"] in ("pending", "submitted", "launching", CANCELLED_STATE)
    ]
    failures = []
    for shard, state in zip(recorded, pool.map(_remote_state, recorded), strict=True):
        if failure := _observe_job(shard, state, manifest):
            failures.append(failure)
    return failures


def _observe_job(
    shard: dict[str, Any], state: str, manifest: sim_batch._ShardManifest
) -> dict[str, Any] | None:
    if state in WORKER_STATES:
        shard["observed_terminal"] = state in sim_batch.BATCH_TERMINAL_STATES
        manifest.mark(shard["index"], "launched")
        shard["state"] = "launched"
    elif state == CANCELLED_STATE or shard["state"] == CANCELLED_STATE:
        failure = _failure(
            shard, BATCH_JOB_CANCELLED_CODE, "the fleet cancelled this job"
        )
        failure["after_launch"] = shard["state"] == "launched" or bool(
            shard["entry"].get("launched_at")
        )
        manifest.mark(shard["index"], CANCELLED_STATE)
        shard["state"] = CANCELLED_STATE
        return failure
    elif shard["state"] == "launching":
        return _unknown_launch_failure(shard)
    elif state == UNKNOWN_STATE:
        shard["state"] = UNKNOWN_STATE
        exc = status_unknown_error(shard["job_id"])
        return _failure(shard, exc.code, str(exc))
    return None


def _plan_shard(
    item: sim_decks_split.PreparedShard, entry: dict[str, Any], new: bool
) -> dict[str, Any]:
    """Use the persisted job ID and state, with fresh entries ready to upload."""
    return {
        "index": item.index,
        "config": item.config,
        "spec": item.spec,
        "job_id": str(entry["job_id"]),
        "state": "new" if new else str(entry.get("state") or "launched"),
        "entry": entry,
        "input_digest": item.input_digest,
    }


def _held_shard_failure(shard: dict[str, Any]) -> dict[str, Any]:
    refusal = shard["entry"].get("runner_version_refusal")
    return _failure(
        shard,
        sim_batch.BATCH_RUNNER_MISMATCH_CODE if refusal else "batch_error",
        refusal or "the shard map records a failure before launch",
    )


def _unknown_launch_failure(shard: dict[str, Any]) -> dict[str, Any]:
    """A shard whose launch started and never recorded how it ended. It might be
    running, so it is not launched again; the submission stays incomplete."""
    return _failure(
        shard,
        LAUNCH_UNKNOWN_CODE,
        "an earlier submit started its launch and did not record the outcome; "
        "not launching it again, which could start a second instance -- "
        "--attach reports whether it ever started",
    )


def _check_upload_identity(shard: dict[str, Any]) -> None:
    expected = shard["entry"].get(sim_decks_split_manifest.INPUT_DIGEST_KEY)
    if expected == shard["input_digest"]:
        return
    message = (
        "staged inputs changed; restore the original inputs before retrying"
        if expected is not None
        else "the earlier shard map lacks staged input digests; "
        "use a distinct -o directory for a new submission"
    )
    raise sim_batch.BatchError(message, code=INPUT_CHANGED_CODE)


def _submit_shard(
    shard: dict[str, Any], manifest: Any, watch: SplitLaunchWatch
) -> dict[str, Any] | None:
    """Advance one shard as far as its recorded state allows; returns the
    failure of a shard that could not be submitted or launched, else
    ``None``. An unknown status reserves a slot without overwriting the map. A shard
    still ``pending`` in the map is checked for an upload an earlier run
    finished without recording it."""
    index, job_id, config = shard["index"], shard["job_id"], shard["config"]

    def record_state(state: str) -> None:
        reverted = state in ("launch_refused", "launch_not_started")
        shard["state"] = "submitted" if reverted else state

    try:
        state = shard["state"]
        seen = None
        if state != "submitted":
            if state == "pending" and sim_batch.job_exists(config, job_id):
                manifest.mark(index, "submitted")
            else:
                _check_upload_identity(shard)
                seen = watch.submit(
                    config, job_id, shard["spec"], manifest=manifest, index=index
                )
            record_state("submitted")
        observed = watch.launch(
            config,
            job_id,
            manifest=manifest,
            index=index,
            record_state=record_state,
            known_state=seen,
        )
        shard["observed_terminal"] = observed in sim_batch.BATCH_TERMINAL_STATES
        return None
    except sim_batch.BatchError as exc:
        if exc.code == STATUS_UNKNOWN_CODE:
            shard["state"] = UNKNOWN_STATE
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
    retry = (
        " re-run the same --submit-only command with the same -o to submit "
        "or launch what is missing under the same job ids, or"
        if any(f["code"] not in _NOT_RETRYABLE for f in failures)
        else ""
    )
    outcome = "not launched"
    if any(f.get("after_launch") for f in failures):
        outcome = "incomplete"
    elif any(f["code"] == STATUS_UNKNOWN_CODE for f in failures):
        outcome = "without a confirmed launch"
    return SimError(
        f"batch backend failed: {named}. {len(failures)} of {total} deck "
        f"shard(s) {outcome} (shard map: {path});{retry} --attach the shard map "
        "with --collect-partial to collect the launched shards",
        code=failures[0]["code"] or "batch_error",
    )


def _payload(
    request: dict[str, Any],
    prepared: list[sim_decks_split.PreparedShard],
    plan: list[dict[str, Any]],
    manifest: Any,
) -> dict[str, Any]:
    """Report the greatest assessed job time bound across the recorded slices."""
    config0 = prepared[0].config
    shards: list[dict[str, Any]] = []
    unit_start = 0
    for shard, item in zip(plan, prepared, strict=True):
        shards.append(
            {
                "index": item.index,
                "job_id": shard["job_id"],
                "job_uri": sim_batch.job_uri(item.config, shard["job_id"]),
                "unit_start": unit_start,
                "unit_count": len(item.ids),
                "state": shard["state"],
            }
        )
        unit_start += len(item.ids)
    ceiling = max((item.ceiling for item in prepared), key=lambda c: c["job_bound_s"])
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
        "job_ceiling": ceiling,
    } | sim_batch_plan.prelaunch_diagnostics_field(config0)
