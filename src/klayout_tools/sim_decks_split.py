"""Splitting one deck list into several batch jobs (issue #5378).

A ``decks`` request on the batch backend normally runs as one job, so a long
list can hit the fleet's whole-job ceiling and lose every completed unit.
With a unit cap or ``batch.job_ceiling_check: "split"`` the list is cut
into balanced contiguous slices (the corner path's own
:func:`~klayout_tools.sim_remote._shard_corner_points` arithmetic), one job
per slice, at most ``batch.max_concurrent_jobs`` in flight. The slices are
recorded in the corner path's shard map (``batch-shards.json``, one
``units_sha256`` per shard), the per-slice reports are merged back into the
single deck-report shape in request order, and
``--attach <shard map> [--collect-partial]`` collects them later.

Imports :mod:`sim_decks`, :mod:`sim_decks_batch` and
:mod:`sim_decks_collect` at load time; :mod:`sim_decks` imports this module
lazily, inside the functions that use it. Each slice is collected by
:func:`sim_decks_collect.collect` under the submitter's PDK policy, so every
shard is graded against its own worker and the merged report keeps each
shard's stamp (issue #9399), for a shard this client launched its
``capacity_wait`` (issue #9944), each shard's own thread pin and generated
init (issue #9908), its own ``environment.remote`` block under ``remote``
(issue #10200) and one warning for on-demand slices run on Spot (issue #10282).

``--submit-only`` on a split list is :mod:`sim_decks_split_submit`: the
same map, launched without the wait, for a fresh client's ``--attach``.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from threading import Event
from typing import Any

from . import (
    _batch_common,
    sim_batch,
    sim_batch_launch_fields,
    sim_batch_observer,
    sim_batch_plan,
    sim_batch_receipt,
    sim_batch_shards,
    sim_batch_transport,
    sim_decks,
    sim_decks_attach,
    sim_decks_batch,
    sim_decks_collect,
    sim_decks_pool,
    sim_decks_split_plan,
)
from ._broken_pipe import print_diagnostic
from .output_lock import hold_output_dir
from .sim_batch_capacity_retry import CapacityRetryPasses
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE
from .sim_batch_refusal import RETRYABLE_LAUNCH_CODES
from .sim_decks_shard_map import (
    SLICES_KEY,
    DeckShardManifest,
    annotate,
    launch_facts,
    units_digest,
)
from .sim_decks_shard_map import load as _load_shard_map
from .sim_decks_split_failure import (
    RunnerVersionRefusal,
    failure_report,
    held_back_report,
    unfinished_report,
)
from .sim_decks_split_plan import DeckJob
from .sim_decks_split_plan import _slice_request as _slice_request
from .sim_decks_split_plan import plan_slices as plan_slices
from .sim_errors import SimError

#: Per-unit diagnostic code of a shard whose job is gone / never submitted.
SHARD_LOST_CODE = "lost_shard"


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
    """Merge units in request order and recount them. Each shard retains its
    worker's PDK comparison (#9399), capacity wait (#9944), launch configuration
    (#9908), thread pin, generated init and own ``environment.remote`` (#10200).
    Keep the first slice's pool diagnostic and first reported top-level diagnostics;
    append one warning (#10282) naming every on-demand shard that ran on Spot."""
    sim_decks_collect.attach_shard_stamps(shards, reports)
    units = [unit for report in reports for unit in report["units"]]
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


def run_split(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
    outdir: str,
    capacity_wait_flag: float | None = None,
    recorded: sim_decks_split_plan.RecordedJobs | None = None,
) -> dict[str, Any]:
    """Submit one batch job per slice of ``pending_request`` and merge the
    reports. ``request`` is the whole (pre-resume) request: its digest is the
    shard map's identity, so ``--attach`` can be given the original file.

    Every slice is staged and validated before the first S3 write. A shard
    that fails (transport error, failed or timed-out job) is reported on its
    own units and in ``environment.remote.shards[]``; the other shards'
    units are kept. A slice waiting out a capacity refusal, or lost to one,
    is named on stderr (issue #9976). ``capacity_wait_flag`` is
    ``--wait-for-capacity`` as the CLI gave it, so each launched shard's
    ``capacity_wait.source`` says ``flag`` (issue #9944)."""
    os.makedirs(outdir, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="klt-deck-shards-") as staging:
        manifest, prepared = sim_decks_split_plan.prepare(
            request,
            pending_request,
            slices,
            request_dir,
            outdir,
            capacity_wait_flag,
            recorded,
            staging,
        )
        return _run_prepared(request, prepared, manifest, outdir)


ShardOutcome = tuple[dict[str, Any], dict[str, Any], bool]


def _run_prepared(
    request: dict[str, Any],
    prepared: list[DeckJob],
    manifest: DeckShardManifest,
    outdir: str,
) -> dict[str, Any]:
    config0 = prepared[0].config
    print_diagnostic(
        f"klt sim: notice: splitting {sum(len(job.ids) for job in prepared)} "
        f"decks into {len(prepared)} batch jobs of at most "
        f"{max(len(job.ids) for job in prepared)} decks each "
        f"(shard map: {manifest.path})",
    )

    refusal = RunnerVersionRefusal()
    interrupted = Event()
    watch = sim_batch._CapacityWatch(len(prepared))

    observer = sim_batch_observer.current_job_observer()
    # Batch-set members leave withdrawal and re-submission to the set scheduler.
    passes = CapacityRetryPasses(
        config0.capacity_retries if observer is None else 0,
        (job.index for job in prepared),
    )
    if observer is None:
        watch.passes = passes

    @sim_batch_observer.observe_batch_jobs(observer)
    def run_one(
        job: DeckJob,
    ) -> ShardOutcome:
        index, ids, config = job.index, job.ids, job.config
        job_id, worker, ceiling = job.job_id, job.worker, job.ceiling
        sim_batch_receipt.bind_allocation_record(
            config, job_id, manifest.path, (manifest, index)
        )
        if (message := refusal.message) is not None:
            if job.upload_root is not None:
                manifest.record(
                    index,
                    job_id,
                    units_digest(ids),
                    state="failed",
                    runner_version_refusal=message,
                )
            watch.finished(index)
            return (
                held_back_report(worker, message, outdir),
                _shard_summary(index, ids, job_id, "failed"),
                False,
            )
        timestamps = sim_decks_batch.ClientTimestamps(
            client_submitted_at=job.submitted_at
        )
        launching = False
        retryable = False
        try:
            if interrupted.is_set():
                raise sim_batch.BatchError(
                    "client interrupted before dispatch",
                    code=sim_batch.BATCH_INTERRUPTED_CODE,
                )
            with sim_batch_transport.scope_sharded_metadata_env():
                if job.upload_root is not None:
                    job.submitted_at = timestamps.client_submitted_at = (
                        sim_batch._utc_now()
                    )
                    sim_batch.submit_job(
                        config, job_id, job.spec, staged_inputs_root=job.upload_root
                    )
                    manifest.mark(index, "submitted")
                    job.upload_root = None
                launching = True
                observed = watch.launch(
                    config, job_id, index, on_phase=partial(manifest.mark, index)
                )
                launching = False
                timestamps.client_launched_at = sim_batch._utc_now()
            manifest.mark(index, "launched")
            report = sim_decks_collect.collect(
                config,
                job_id,
                worker,
                outdir=outdir,
                prelaunch=config.feature_diagnostic,
                policy=request,
                capacity_wait=observed,
                shard_map=manifest.path,
                timestamps=timestamps,
            )
            report["environment"]["remote"]["job_ceiling"] = ceiling
            annotate(manifest, index, **sim_batch.capacity_wait_field(config, observed))
            refusal.observe(index, report)
            manifest.mark(index, "collected")
            state = "collected" if report.get("status") == "pass" else "failed"
        except sim_batch.BatchError as exc:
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
        return report, _shard_summary(index, ids, job_id, state), retryable

    results = _run_waves(prepared, run_one, passes, refusal, watch, interrupted)
    manifest.flush()
    return merge_reports(
        [report for report, _, _ in results.values()],
        [summary for _, summary, _ in results.values()],
        outdir=outdir,
        shard_map=_batch_common.repo_relative_str(manifest.path),
        extra_remote={
            **config0.launch_environment(),
            **({"capacity_retry_passes": passes.counts} if observer is None else {}),
            **({"interrupted": True} if interrupted.is_set() else {}),
        },
    )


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
        results = dict(
            zip((j.index for j in prepared), pool.map(run_one, prepared), strict=True)
        )
        while (
            passes.number < passes.limit
            and refusal.message is None
            and not interrupted.is_set()
        ):
            retry = [j for j in prepared if results[j.index][2]]
            if not retry:
                break
            indices = [j.index for j in retry]
            try:
                passes.begin(indices, sim_batch.time.sleep)
                watch.start_retry_pass(indices)
                results.update(zip(indices, pool.map(run_one, retry), strict=True))
            except (KeyboardInterrupt, sim_batch.BatchClientInterrupted):
                interrupted.set()
                break
    return results


def attach_split(
    request: dict[str, Any],
    manifest_path: str,
    *,
    request_dir: str,
    outdir: str,
    collect_partial: bool,
) -> dict[str, Any]:
    """``--attach <shard map>`` for a split deck list: collect every shard
    the map records and merge them like the blocking run. The map must belong
    to this request; with ``collect_partial`` each shard's ``status.json`` is
    read once and a shard not in a terminal state reports its decks as
    unfinished instead of being waited for. A job the fleet cancelled is one
    failed shard among the others (issue #9906). Each shard's report gets the
    launch facts the submit recorded in the map (issue #10200) before the merge."""
    document = _load_shard_map(request, manifest_path)
    manifest = DeckShardManifest.from_document(manifest_path, document)
    slices = document[SLICES_KEY]
    collection_request = sim_batch_shards.without_submission_only(request)
    reports: list[dict[str, Any]] = []
    shards: list[dict[str, Any]] = []
    unfinished: list[dict[str, Any]] = []
    for index, ids in enumerate(slices):
        entry = manifest.prior[str(index)]
        job_id = str(entry["job_id"])
        sub = _slice_request(collection_request, ids)
        _files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        units = worker[sim_decks.DECKS_FIELD]
        try:
            config = sim_batch.resolve_batch_config(
                sub,
                corner_count=1,
                timeout_s=sim_batch_plan.deck_serial_worst_s(units),
            )
            report, state = _attach_shard(
                config, manifest, entry, worker, outdir, collect_partial, request
            )
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        report["environment"]["remote"].update(launch_facts(entry))
        if state not in ("collected", "failed"):
            unfinished.append(
                {"index": index, "job_id": job_id, "state": state, "unit_ids": ids}
            )
        reports.append(report)
        summary = _shard_summary(index, ids, job_id, state)
        remote = report["environment"]["remote"]
        if (
            remote.get("state") in sim_batch.BATCH_TERMINAL_STATES
            or state == "collected"
        ):
            manifest.mark(index, "collected")
        if "max_launch_attempts" in remote:
            summary["max_launch_attempts"] = remote["max_launch_attempts"]
        summary["capacity"] = remote.get("capacity")
        shards.append(summary)
    extra = config.launch_environment(shards=shards)
    if unfinished:
        extra.update(unfinished_shards=unfinished, resumable=True)
    return merge_reports(
        reports, shards, outdir=outdir, shard_map=manifest_path, extra_remote=extra
    )


def _attach_shard(
    config: Any,
    manifest: DeckShardManifest,
    entry: dict[str, Any],
    worker: dict[str, Any],
    outdir: str,
    collect_partial: bool,
    policy: dict[str, Any] | None,
) -> tuple[dict[str, Any], str]:
    """Collect one recorded shard; returns its report and its state
    (``collected`` / ``failed`` / the non-terminal state that was found).
    ``policy`` is the submitter's request, whose PDK policy grades a
    collected shard (issue #9399). A job the fleet cancelled is one failed
    shard -- its decks carry the ``batch_job_cancelled`` diagnostic and the
    other shards are still collected (issue #9906)."""
    job_id = str(entry["job_id"])
    if entry.get("state") == "failed" and (
        message := entry.get("runner_version_refusal")
    ):
        return held_back_report(worker, message, outdir), "failed"
    timestamps = sim_decks_batch.ClientTimestamps()
    try:
        if collect_partial:
            state, status = sim_decks_attach.partial_state(
                config, manifest, entry, timestamps
            )
            if state not in sim_batch.BATCH_TERMINAL_STATES:
                report = unfinished_report(
                    config, job_id, worker, state, status, outdir=outdir
                )
                if state != "unlaunched":
                    timestamps.add_to(report)
                return report, state
        if not sim_batch.job_exists(config, job_id):
            message = (
                f"no batch job {job_id!r} for this shard (expired or wrong bucket)"
            )
            report = failure_report(
                worker, code=SHARD_LOST_CODE, message=message, outdir=outdir
            )
            if timestamps.client_status_terminal_at is not None:
                timestamps.add_to(report)
            return report, "failed"
        submitted = sim_batch._submitted_job_config(config, job_id)
        report = sim_decks_collect.collect(
            submitted,
            job_id,
            worker,
            outdir=outdir,
            policy=policy,
            timestamps=timestamps,
            shard_map=manifest.path,
        )
    except sim_batch.BatchError as exc:
        if exc.code != BATCH_JOB_CANCELLED_CODE:
            raise
        sim_decks._install_unit_trees(
            worker[sim_decks.DECKS_FIELD], outdir=outdir, source_root=None
        )
        report = failure_report(worker, code=exc.code, message=str(exc), outdir=outdir)
        report["environment"]["remote"]["state"] = "cancelled"
        timestamps.add_to(report)
    return report, ("collected" if report.get("status") == "pass" else "failed")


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
        request, worker_request, attach_job_id, outdir=outdir
    )
