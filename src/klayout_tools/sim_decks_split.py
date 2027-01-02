"""Dispatch, retry and collect split batch deck runs in request order (#5378)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from threading import Event
from typing import Any

from . import (
    _batch_common,
    sim_batch,
    sim_batch_launch_fields,
    sim_batch_launch_process,
    sim_batch_observer,
    sim_batch_receipt,
    sim_batch_shards,
    sim_batch_transport,
    sim_deck_init_provenance,
    sim_decks,
    sim_decks_attach,
    sim_decks_batch,
    sim_decks_collect,
    sim_decks_pool,
    sim_decks_pool_width,
    sim_decks_reattach,
    sim_decks_split_plan,
)
from .output_lock import hold_output_dir
from .sim_batch_capacity_retry import CapacityRetryPasses
from .sim_batch_launch_record import RECEIPT_UNWRITABLE_CODE
from .sim_batch_refusal import RETRYABLE_LAUNCH_CODES
from .sim_batch_unconfirmed import unconfirmed_fields
from .sim_decks_shard_map import (
    SLICES_KEY,
    DeckShardManifest,
    annotate,
    launch_facts,
)
from .sim_decks_shard_map import load_attached as _load_shard_map
from .sim_decks_shard_map import slice_request as _slice_request
from .sim_decks_shard_map import units_digest as units_digest
from .sim_decks_split_failure import (
    RunnerVersionRefusal,
    failure_report,
    held_back_report,
    recheck_dispatch,
)
from .sim_decks_split_plan import DeckJob
from .sim_decks_split_plan import plan_slices as plan_slices
from .sim_errors import SimError
from .sim_report_destination import enable_error_report, protect_recovery_files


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
    order: Sequence[str],
    extra_remote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge units in request order and recount them. Each shard retains its
    worker's PDK comparison (#9399), capacity wait (#9944), launch configuration
    (#9908), thread pin, generated init and own ``environment.remote`` (#10200).
    The run's ``max_workers`` is the one width every shard observed, else
    ``None`` (#10710). Keep the first slice's pool diagnostic and first reported
    top-level diagnostics; append one warning (#10282) naming every on-demand
    shard that ran on Spot."""
    sim_decks_collect.attach_shard_stamps(shards, reports)
    # A resumed shard holds the decks its job was followed for, not a slice.
    position = {deck_id: n for n, deck_id in enumerate(order)}
    units = sorted(
        (unit for report in reports for unit in report["units"]),
        key=lambda unit: position.get(unit.get("id"), len(position)),
    )
    errored = sum(1 for u in units if u.get("status") == "error")
    timed_out = sum(1 for u in units if u.get("status") == "timeout")
    passed = sum(1 for u in units if u.get("status") == "pass")
    base = reports[0]
    # A shard's job failure is the run's even when no unit of it shows: one
    # killed after all of its decks verified (issue #9412).
    failed_job = any(shard["state"] == "failed" for shard in shards)
    diagnostics = sim_batch_launch_fields.merged_diagnostics(reports)
    environment = dict(base.get("environment") or {})
    for field in ("threads_per_worker", "ngspice_init"):
        environment.pop(field, None)
    versions = [(r.get("environment") or {}).get("engine_version") for r in reports]
    environment["engine_version"] = next((v for v in versions if v), None)
    environment["max_workers"] = sim_decks_pool_width.common_pool_width(shards)
    environment["remote"] = {
        "provider": "aws-batch-fleet",
        "split": True,
        "shard_count": len(shards),
        "shard_map": shard_map,
        "shards": shards,
        **sim_decks_pool.split_pool_diagnostic(reports),
        **sim_decks_collect.with_submitter(extra_remote),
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


def _order(request: dict[str, Any]) -> list[str]:
    return [deck["id"] for deck in request[sim_decks.DECKS_FIELD]]


def run_split(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
    outdir: str,
    capacity_wait_flag: float | None = None,
    recorded: sim_decks_split_plan.RecordedJobs | None = None,
    follow: Sequence[sim_decks_reattach.RecordedJob] = (),
    occupied: int = 0,
) -> dict[str, Any]:
    """Stage pending slices, collect followed jobs and merge in request order."""
    os.makedirs(outdir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="klt-deck-shards-") as staging:
        try:
            manifest, prepared = sim_decks_split_plan.prepare(
                request,
                pending_request,
                slices,
                request_dir,
                outdir,
                capacity_wait_flag,
                recorded,
                follow,
                staging,
            )
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        return _run_prepared(request, prepared, manifest, outdir, occupied)


ShardOutcome = tuple[dict[str, Any], dict[str, Any], bool]


def _mark_launch(manifest: DeckShardManifest, index: int, phase: str) -> None:
    """A blocking launch must leave a durable job ID before paying for it."""
    try:
        manifest.mark(index, phase)
    except SimError as exc:
        if phase != "launching":
            raise
        raise sim_batch.BatchError(str(exc), code=RECEIPT_UNWRITABLE_CODE) from exc


def _run_prepared(
    request: dict[str, Any],
    prepared: list[DeckJob],
    manifest: DeckShardManifest,
    outdir: str,
    occupied: int,
) -> dict[str, Any]:
    config0 = sim_decks_split_plan.launch_config(prepared)
    enable_error_report()
    refusal = RunnerVersionRefusal()
    interrupted = Event()
    watch = sim_batch._CapacityWatch(len(prepared))
    # A handled signal ends backoff/poll waits (#11158). Ctrl-C drains collectors.
    watch.sleep = sim_batch._abortable_sleep(Event())
    followed = sum(job.follow is not None for job in prepared)
    slots = sim_decks_reattach.JobSlots(config0.max_concurrent_jobs, followed, occupied)

    observer = sim_batch_observer.current_job_observer()
    # Batch-set members leave withdrawal and re-submission to the set scheduler.
    passes = CapacityRetryPasses(
        config0.capacity_retries if observer is None else 0,
        (job.index for job in prepared),
    )
    watch.passes = passes if observer is None else None

    @sim_batch_observer.observe_batch_jobs(observer)
    def run_one(job: DeckJob) -> ShardOutcome:
        if job.follow is None and not slots.acquire():
            watch.finished(job.index)
            report = sim_decks_reattach.cap_held_report(job.worker, config0, outdir)
            return (
                report,
                _shard_summary(job.index, job.ids, job.job_id, "pending"),
                False,
            )
        index, ids, config = job.index, job.ids, job.config
        job_id, worker, ceiling = job.job_id, job.worker, job.ceiling
        sim_batch_receipt.bind_allocation_record(
            config, job_id, manifest.path, (manifest, index)
        )
        timestamps = sim_decks_batch.ClientTimestamps(
            client_submitted_at=job.submitted_at
        )
        launching = settled = retryable = False
        error = None

        check_dispatch = partial(
            recheck_dispatch, refusal, interrupted, manifest, index, job_id
        )
        try:
            if job.follow is not None:
                report, state = sim_decks_reattach.follow_job(
                    config,
                    manifest,
                    job.follow,
                    worker,
                    outdir,
                    request,
                    sleep=watch.sleep,
                )
                settled = sim_decks_reattach.mark_settled(
                    manifest, index, report, state
                )
                return report, _shard_summary(index, ids, job_id, state), False
            if (message := refusal.message) is not None:
                if job.upload_root is not None:
                    manifest.record(
                        index,
                        job_id,
                        units_digest(ids),
                        state="failed",
                        runner_version_refusal=message,
                    )
                report = held_back_report(worker, message, outdir)
                return report, _shard_summary(index, ids, job_id, "failed"), False
            check_dispatch()
            with (
                sim_batch_transport.scope_sharded_metadata_env(),
                sim_batch_observer.guard_attached_launch(check_dispatch),
            ):
                attached = manifest if job.upload_root is None else None
                job.submit_if_needed(manifest, timestamps)
                launching = True
                timestamps.client_launched_at, observed = watch.launch(
                    config,
                    job_id,
                    index,
                    on_phase=partial(_mark_launch, manifest, index),
                    attached=attached,
                )
                launching = False
            manifest.mark(index, "launched")
            report = sim_decks_collect.collect(
                config,
                job_id,
                worker,
                outdir=outdir,
                prelaunch=config.feature_diagnostic,
                prelaunch_minimum=config.engine_minimum_diagnostic,
                prelaunch_init=sim_deck_init_provenance.from_config(request, config),
                policy=request,
                capacity_wait=observed,
                shard_map=manifest.path,
                timestamps=timestamps,
                sleep=watch.sleep,
            )
            report["environment"]["remote"]["job_ceiling"] = ceiling
            annotate(manifest, index, **sim_batch.capacity_wait_field(config, observed))
            refusal.observe(index, report)
            state = "collected" if report.get("status") == "pass" else "failed"
            settled = sim_decks_reattach.mark_settled(manifest, index, report, state)
        except sim_batch.BatchError as exc:
            sim_batch_launch_process.report_interrupt(job_id, exc)
            error = exc
            if isinstance(exc, sim_batch.BatchClientInterrupted):
                interrupted.set()
            retryable = launching and exc.code in RETRYABLE_LAUNCH_CODES
            report = failure_report(
                worker,
                code=exc.code or "batch_error",
                message=str(exc),
                outdir=outdir,
            )
            if timestamps.client_launched_at is not None:
                timestamps.add_to(report)
            report["environment"]["remote"]["job_ceiling"] = ceiling
            state = "failed"
        finally:
            watch.finished(index)
            check = partial(sim_decks_reattach.keeps_slot, config, manifest, index)
            slots.release(partial(check, job.follow is not None, settled, error))
        return report, _shard_summary(index, ids, job_id, state), retryable

    # A handled SIGINT/SIGTERM stops the launchers and raises nothing, so the
    # waves stay to report what each shard ended with (issue #11158).
    with sim_batch_launch_process.stopping_dispatch():
        worker = sim_batch_launch_process.scoped(run_one)
        results = _run_waves(prepared, worker, passes, refusal, watch, interrupted)
        stopped = sim_batch_launch_process.interrupted_fields()
    manifest.flush()
    return _merge_outcomes(
        request, manifest, outdir, results, config0, watch, interrupted, stopped
    )


def _merge_outcomes(
    request: dict[str, Any],
    manifest: DeckShardManifest,
    outdir: str,
    results: dict[int, ShardOutcome],
    config: sim_batch.BatchConfig,
    watch: sim_batch._CapacityWatch,
    interrupted: Event,
    stopped: dict[str, bool],
) -> dict[str, Any]:
    extra_remote = {
        **config.launch_environment(),
        **(
            {"capacity_retry_passes": watch.passes.counts}
            if watch.passes is not None
            else {}
        ),
        **({"interrupted": True} if interrupted.is_set() else stopped),
        **unconfirmed_fields(manifest),
    }
    if manifest.hosts == 1 and results[0][1]["state"] == "collected":
        # A split-to-single replacement still has a single-job report.
        report = results[0][0]
        report["environment"]["remote"].update(extra_remote)
        return report
    return merge_reports(
        [report for report, _, _ in results.values()],
        [summary for _, summary, _ in results.values()],
        outdir=outdir,
        shard_map=_batch_common.repo_relative_str(manifest.path),
        order=_order(request),
        extra_remote=extra_remote,
    )


def _settle_interrupted_wave(
    wave: list[DeckJob],
    futures: dict[int, Future[ShardOutcome]],
    results: dict[int, ShardOutcome],
    run_one: Callable[[DeckJob], ShardOutcome],
) -> None:
    """Drain active collectors and retain prior outcomes for unstarted retries."""
    for queued in futures.values():
        queued.cancel()
    for job in wave:
        future = futures.get(job.index)
        if future is not None and not future.cancelled():
            results[job.index] = future.result()
        elif job.index not in results:
            # The dispatch guard produces an interrupted outcome without uploading.
            results[job.index] = run_one(job)


def _run_waves(
    prepared: list[DeckJob],
    run_one: Callable[[DeckJob], ShardOutcome],
    passes: CapacityRetryPasses,
    refusal: RunnerVersionRefusal,
    watch: sim_batch._CapacityWatch,
    interrupted: Event,
) -> dict[int, ShardOutcome]:
    """Finish a wave before retrying its refused launches under fresh budgets."""
    cap = prepared[0].config.max_concurrent_jobs or len(prepared)
    with ThreadPoolExecutor(max_workers=max(1, min(cap, len(prepared)))) as pool:
        results: dict[int, ShardOutcome] = {}
        wave = prepared
        while wave:
            futures: dict[int, Future[ShardOutcome]] = {}
            try:
                if results:
                    indices = [j.index for j in wave]
                    passes.begin(indices, watch.sleep or sim_batch.time.sleep)
                    watch.start_retry_pass(indices)
                for job in wave:
                    futures[job.index] = pool.submit(run_one, job)
                for index, future in futures.items():
                    results[index] = future.result()
            except (KeyboardInterrupt, sim_batch.BatchClientInterrupted):
                interrupted.set()
                _settle_interrupted_wave(wave, futures, results, run_one)
                break
            if passes.number >= passes.limit or refusal.message or interrupted.is_set():
                break
            wave = [j for j in prepared if results[j.index][2]]
    return results


def attach_split(
    request: dict[str, Any],
    manifest_path: str,
    *,
    request_dir: str,
    outdir: str,
    collect_partial: bool,
) -> dict[str, Any]:
    """``--attach <shard map>`` for a split deck list: collect every mapped shard
    and merge them like the blocking run. The map must belong to this request;
    with ``collect_partial`` each ``status.json`` is read once and a non-terminal
    shard's decks are reported unfinished, not waited for. A cancelled job is one
    failed shard among the others (#9906). Reports get the submit's launch facts
    from the map (#10200). No pre-launch runner gate runs (#11251)."""
    protect_recovery_files(manifest_path)
    document = _load_shard_map(request, manifest_path)
    manifest = DeckShardManifest.from_document(manifest_path, document)
    slices = document[SLICES_KEY]
    collection_request = sim_batch_shards.without_submission_only(request)
    reports: list[dict[str, Any]] = []
    shards: list[dict[str, Any]] = []
    unfinished: list[dict[str, Any]] = []
    with sim_decks_attach.collecting_shards(
        collection_request, manifest, slices, request_dir=request_dir, outdir=outdir
    ) as staged:
        for index, ids in enumerate(slices):
            entry = manifest.prior[str(index)]
            job_id = str(entry["job_id"])
            sub = _slice_request(collection_request, ids)
            _files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
            units = worker[sim_decks.DECKS_FIELD]
            try:
                config = sim_decks_reattach._collect_config(sub, units)
                report, state = sim_decks_reattach.attach_shard(
                    config,
                    manifest,
                    entry,
                    worker,
                    outdir,
                    request,
                    collect_partial=collect_partial,
                    staged=staged,
                )
            except sim_batch.BatchError as exc:
                raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
            remote = report["environment"]["remote"]
            remote.update(launch_facts(entry))
            if state not in ("collected", "failed"):
                unfinished.append(
                    {"index": index, "job_id": job_id, "state": state, "unit_ids": ids}
                )
            reports.append(report)
            summary = _shard_summary(index, ids, job_id, state)
            sim_decks_reattach.mark_settled(manifest, index, report, state)
            if "max_launch_attempts" in remote:
                summary["max_launch_attempts"] = remote["max_launch_attempts"]
            summary["capacity"] = remote.get("capacity")
            shards.append(summary)
    extra = config.launch_environment(shards=shards)
    if unfinished:
        extra.update(unfinished_shards=unfinished, resumable=True)
    merged = merge_reports(
        reports,
        shards,
        outdir=outdir,
        shard_map=manifest_path,
        order=_order(request),
        extra_remote=extra,
    )
    return staged.checks.note_uncompared(merged) if staged else merged


def attach(
    request: dict[str, Any],
    worker_request: dict[str, Any],
    attach_job_id: str,
    *,
    request_dir: str,
    outdir: str,
    collect_partial: bool,
) -> dict[str, Any]:
    """``--attach`` for a deck list: a shard map (``*.json``) collects every
    shard of a split run; anything else is the one job id of an unsplit run."""
    if attach_job_id.endswith(".json"):
        with hold_output_dir(os.path.dirname(os.path.realpath(attach_job_id))):
            return attach_split(
                request,
                attach_job_id,
                request_dir=request_dir,
                outdir=outdir,
                collect_partial=collect_partial,
            )
    return sim_decks_attach.attach_single_job(
        request, worker_request, attach_job_id, request_dir=request_dir, outdir=outdir
    )
