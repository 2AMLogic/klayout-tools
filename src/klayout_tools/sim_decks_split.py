"""Splitting one deck list into several batch jobs (issue #5378).

A ``decks`` request on the batch backend normally runs as one job, so a long
list can hit the fleet's whole-job ceiling and lose every completed unit.
With ``batch.max_units_per_job`` / ``--max-units-per-job`` the list is cut
into balanced contiguous slices (the corner path's own
:func:`~klayout_tools.sim_remote._shard_corner_points` arithmetic), one job
per slice, at most ``batch.max_concurrent_jobs`` in flight. The slices are
recorded in the corner path's shard map (``batch-shards.json``, one
``units_sha256`` per shard), the per-slice reports are merged back into the
single deck-report shape in request order, and
``--attach <shard map> [--collect-partial]`` collects them later
(:mod:`sim_decks_split_attach`), and ``--submit-only`` submits the same
shards without waiting (:mod:`sim_decks_split_submit`, issue #9904): a
shard a full profile leaves unlaunched keeps its job id in the map for a
re-run of that command.

Imports :mod:`sim_decks` and :mod:`sim_decks_collect` at load time;
:mod:`sim_decks` imports this module lazily, inside the functions that use
it. Each slice is collected by :func:`sim_decks_collect.collect` under the
submitter's PDK policy, so every shard is graded against its own worker and
the merged report keeps each shard's stamp (issue #9399).
"""

from __future__ import annotations

import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, cast

from . import (
    _batch_common,
    sim_batch,
    sim_batch_plan,
    sim_decks,
    sim_decks_collect,
    sim_decks_pool,
    sim_decks_split_manifest,
    sim_remote,
)
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE, CANCELLED_STATE
from .sim_decks_split_failure import (
    RunnerVersionRefusal,
    failure_report,
    held_back_report,
)
from .sim_decks_split_launch import (
    ENDED_STATES,
    STATUS_UNKNOWN_CODE,
    UNLAUNCHED_REMEDY,
    LaunchSlots,
    SplitLaunchWatch,
    job_may_still_run,
    pin_staged_inputs,
    reported_fleet_state,
)
from .sim_errors import SimError


@dataclass(frozen=True)
class PreparedShard:
    index: int
    ids: list[str]
    config: sim_batch.BatchConfig
    spec: sim_batch.BatchJobSpec
    worker: dict[str, Any]
    ceiling: dict[str, Any]
    input_digest: str


def plan_slices(
    request: dict[str, Any], units: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    """Balanced contiguous slices of ``units`` under the request's
    ``max_units_per_job``; a single slice (no split) when it is unset or the
    list already fits."""
    config = _plan_config(request, units)
    cap = config.max_units_per_job
    if cap is None or len(units) <= cap:
        return [units]
    # The slicer is generic over list items; deck units are dicts, not CornerPoints.
    shards = sim_remote._shard_corner_points(
        cast("Any", units), math.ceil(len(units) / cap)
    )
    return cast("list[list[dict[str, Any]]]", shards)


def _plan_config(request: dict[str, Any], units: list[dict[str, Any]]) -> Any:
    return sim_batch.resolve_batch_config(
        request,
        corner_count=1,
        timeout_s=sim_batch_plan.deck_serial_worst_s(units),
        check_runner=False,
    )


def _slice_request(request: dict[str, Any], ids: list[str]) -> dict[str, Any]:
    wanted = set(ids)
    return {
        **request,
        sim_decks.DECKS_FIELD: [
            entry
            for entry in request[sim_decks.DECKS_FIELD]
            if entry.get("id") in wanted
        ],
    }


def _shard_summary(
    index: int, ids: list[str], job_id: str, state: str
) -> dict[str, Any]:
    return {"index": index, "job_id": job_id, "state": state, "unit_ids": ids}


def merge_reports(
    reports: list[dict[str, Any]],
    shards: list[dict[str, Any]],
    *,
    outdir: str,
    shard_map: str,
    extra_remote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One deck report from the per-slice reports: units in slice order (the
    request order), recounted, with ``environment.remote`` describing the
    shards -- each keeping its own worker's PDK stamp and comparison (issue
    #9399) -- and keeping the first slice's pool diagnostic and report-level
    ``diagnostics[]``, when any slice reported one."""
    sim_decks_collect.attach_shard_stamps(shards, reports)
    units = [unit for report in reports for unit in report["units"]]
    errored = sum(1 for u in units if u.get("status") == "error")
    timed_out = sum(1 for u in units if u.get("status") == "timeout")
    passed = sum(1 for u in units if u.get("status") == "pass")
    base = reports[0]
    # A shard's job failure is the run's even when no unit of it shows: one
    # killed after all of its decks verified (issue #9412).
    failed_job = any(shard["state"] == "failed" for shard in shards)
    diagnostics: list[dict[str, Any]] = next(
        (r["diagnostics"] for r in reports if r.get("diagnostics")), []
    )
    environment = dict(base.get("environment") or {})
    engine_version = next(
        (
            (r.get("environment") or {}).get("engine_version")
            for r in reports
            if (r.get("environment") or {}).get("engine_version")
        ),
        None,
    )
    environment["engine_version"] = engine_version
    environment["remote"] = {
        "provider": "aws-batch-fleet",
        "split": True,
        "shard_count": len(shards),
        "shard_map": shard_map,
        "shards": shards,
        **sim_decks_pool.split_pool_diagnostic(reports),
        **(extra_remote or {}),
    }
    return {
        **base,
        "status": "error" if (errored or timed_out or failed_job) else "pass",
        "unit_count": len(units),
        "passed": passed,
        "errored": errored,
        "timed_out": timed_out,
        "units": units,
        "outdir": os.path.abspath(outdir),
        "backend": "batch",
        "environment": environment,
        **({"diagnostics": diagnostics} if diagnostics else {}),
    }


def _prepare_slices(
    slices: list[list[dict[str, Any]]],
    pending_request: dict[str, Any],
    *,
    request_dir: str,
) -> list[PreparedShard]:
    """Stage and validate every slice before the first S3 write."""
    prepared: list[PreparedShard] = []
    digests: dict[str, str] = {}
    for index, chunk in enumerate(slices):
        ids = [unit["id"] for unit in chunk]
        sub = _slice_request(pending_request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        try:
            config, spec, ceiling = sim_decks._prepare_decks_batch(sub, files, worker)
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        spec, input_digest = pin_staged_inputs(spec, worker, digests)
        prepared.append(
            PreparedShard(index, ids, config, spec, worker, ceiling, input_digest)
        )
    return prepared


def _deferred_message(index: int, job_id: str, cap: int) -> str:
    return (
        f"shard {index} ({job_id}) was not started: an earlier shard's fleet status "
        f"could not be read, so its slot under max_concurrent_jobs={cap} may still "
        f"be in use; {UNLAUNCHED_REMEDY}"
    )


def run_split(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, Any]:
    """Submit one batch job per slice of ``pending_request`` and merge the
    reports. ``request`` is the whole (pre-resume) request: its digest is the
    shard map's identity, so ``--attach`` can be given the original file.

    Every slice is staged and validated before the first S3 write. A shard
    that fails (transport error, failed or timed-out job) is reported on its
    own units and in ``environment.remote.shards[]``; the other shards'
    units are kept. A shard waiting out a capacity refusal, and one the wait
    leaves unlaunched, is named on stderr (issue #9904)."""
    prepared = _prepare_slices(slices, pending_request, request_dir=request_dir)
    config0 = prepared[0].config
    manifest = sim_decks_split_manifest.publish_plan(request, prepared, outdir, {})
    print(
        f"klt sim: notice: splitting {len(pending_request[sim_decks.DECKS_FIELD])} "
        f"decks into {len(slices)} batch jobs of at most "
        f"{max(len(shard.ids) for shard in prepared)} decks each "
        f"(batch.max_units_per_job; shard map: {manifest.path})",
        file=sys.stderr,
    )

    refusal = RunnerVersionRefusal()
    watch = SplitLaunchWatch(len(prepared))
    cap = max(1, min((config0.max_concurrent_jobs or len(prepared)), len(prepared)))
    slots = LaunchSlots(cap)

    def run_one(shard: PreparedShard) -> tuple[dict[str, Any], dict[str, Any]]:
        index, ids = shard.index, shard.ids
        config, spec, worker = shard.config, shard.spec, shard.worker
        job_id = manifest.prior[str(index)]["job_id"]
        if (message := refusal.message) is not None:
            manifest.record(
                index,
                job_id,
                sim_batch._ids_digest(ids),
                state="failed",
                runner_version_refusal=message,
                **{sim_decks_split_manifest.INPUT_DIGEST_KEY: shard.input_digest},
            )
            watch.finished(index)
            return held_back_report(worker, message, outdir), _shard_summary(
                index, ids, job_id, "failed"
            )
        if not slots.enter():
            watch.finished(index)
            message = _deferred_message(index, job_id, cap)
            print(f"klt sim: notice: {message}", file=sys.stderr)
            report = failure_report(
                worker,
                code=sim_batch.BATCH_CONCURRENCY_CAP_CODE,
                message=message,
                outdir=outdir,
            )
            return report, _shard_summary(index, ids, job_id, "failed")
        phases: list[str] = []
        polled: list[str] = []

        def note_state(state: str) -> None:
            polled.append(state)
            if state in ENDED_STATES:
                manifest.mark(index, "launched", finished=True)

        keep_slot = False
        try:
            seen = watch.submit(config, job_id, spec, manifest=manifest, index=index)
            watch.launch(
                config,
                job_id,
                manifest=manifest,
                index=index,
                record_state=phases.append,
                known_state=seen,
            )
            report = sim_decks_collect.collect(
                config,
                job_id,
                worker,
                outdir=outdir,
                prelaunch=config.feature_diagnostic,
                policy=request,
                on_state=note_state,
            )
            refusal.observe(index, report)
            if reported_fleet_state(report) in sim_batch.BATCH_TERMINAL_STATES:
                manifest.mark(index, "collected")
            else:
                # The poll ran out on a job that did not end: it is still the
                # fleet's, so it keeps its slot and stays ``launched``.
                keep_slot = True
            state = "collected" if report.get("status") == "pass" else "failed"
        except sim_batch.BatchError as exc:
            if exc.code == BATCH_JOB_CANCELLED_CODE:
                manifest.mark(index, CANCELLED_STATE)
            else:
                # The fleet may still be running a job with an unknown
                # launch outcome or without a confirmed terminal state.
                keep_slot = exc.code == STATUS_UNKNOWN_CODE or job_may_still_run(
                    phases, polled
                )
            report = failure_report(
                worker,
                code=exc.code or "batch_error",
                message=str(exc),
                outdir=outdir,
            )
            state = "failed"
        finally:
            slots.leave(keep=keep_slot)
            watch.finished(index)
        return report, _shard_summary(index, ids, job_id, state)

    with ThreadPoolExecutor(max_workers=cap) as pool:
        results = list(pool.map(run_one, prepared))
    manifest.flush()
    watch.close(manifest)
    reports = [report for report, _s in results]
    return merge_reports(
        reports,
        [summary for _r, summary in results],
        outdir=outdir,
        shard_map=_batch_common.repo_relative_str(manifest.path),
        extra_remote=config0.launch_environment(),
    )


def run_if_split(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    pending: list[dict[str, Any]],
    *,
    request_dir: str,
    outdir: str,
) -> dict[str, Any] | None:
    """:func:`run_split` when the cap cuts ``pending`` into several slices,
    else ``None`` (the caller runs the one-job path)."""
    slices = plan_slices(pending_request, pending)
    if len(slices) < 2:
        return None
    return run_split(
        request, pending_request, slices, request_dir=request_dir, outdir=outdir
    )
