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

import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, cast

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
    sim_decks_pool_width,
    sim_decks_resume,
    sim_remote,
)
from .output_lock import hold_output_dir
from .sim_batch_cancel import terminal_or_cancelled
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE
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
from .sim_errors import SimError

#: Per-unit diagnostic code of a shard whose job is gone / never submitted.
SHARD_LOST_CODE = "lost_shard"


def plan_slices(
    request: dict[str, Any], units: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    """Balanced contiguous slices of ``units`` under the request's
    ``max_units_per_job``; a single slice (no split) when it is unset or the
    list already fits."""
    if previous_shards := sim_decks_resume.retry_shards():
        return sim_decks_resume.retry_slices(previous_shards, units)
    return slices_for_cap(units, _plan_config(request, units).max_units_per_job)


def slices_for_cap(
    units: list[dict[str, Any]], cap: int | None
) -> list[list[dict[str, Any]]]:
    """Partition a fresh deck list under its resolved per-job unit cap."""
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
    """Merge units in request order and recount them. Each shard retains its
    worker's PDK comparison (#9399), capacity wait (#9944), launch configuration
    (#9908), thread pin, generated init and own ``environment.remote`` (#10200).
    The run's ``max_workers`` is the one width every shard observed, else
    ``None`` (#10710). Keep the first slice's pool diagnostic and first reported
    top-level diagnostics; append one warning (#10282) naming every on-demand
    shard that ran on Spot."""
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
    prepared = []
    for index, chunk in enumerate(slices):
        ids = [unit["id"] for unit in chunk]
        sub = _slice_request(pending_request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        try:
            config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
                sub, files, worker, capacity_wait_flag=capacity_wait_flag
            )
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        prepared.append((index, ids, config, spec, worker, ceiling))
    config0 = prepared[0][2]
    os.makedirs(outdir, exist_ok=True)
    manifest = sim_batch._ShardManifest.open(
        outdir,
        sim_batch_shards.request_sha256(request),
        len(slices),
        resume=False,
        location={
            "jobs_prefix": getattr(config0, "jobs_prefix", None),
            "region": getattr(config0, "region", None),
            "profile": getattr(config0, "profile", None),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": sim_decks.DECK_MODE,
            SLICES_KEY: [ids for _i, ids, *_rest in prepared],
        },
    )
    if sim_decks_resume.retry_shards():
        # Preserve the completed rows and replace only the refused slices.
        document = _load_shard_map(request, manifest.path)
        manifest = DeckShardManifest.from_document(manifest.path, document)
        indexes = {tuple(ids): i for i, ids in enumerate(document[SLICES_KEY])}
        prepared = [
            (indexes[tuple(ids)], ids, config, spec, worker, ceiling)
            for _index, ids, config, spec, worker, ceiling in prepared
        ]
    for index, ids, _c, _s, _w, ceiling in prepared:  # per-shard ceiling (#10200)
        manifest.record(
            index, sim_batch.new_job_id(), units_digest(ids), job_ceiling=ceiling
        )
    print(
        f"klt sim: notice: splitting {len(pending_request[sim_decks.DECKS_FIELD])} "
        f"decks into {len(slices)} batch jobs of at most "
        f"{max(len(ids) for _i, ids, *_r in prepared)} decks each "
        f"(batch.max_units_per_job; shard map: {manifest.path})",
        file=sys.stderr,
    )

    refusal = RunnerVersionRefusal()
    watch = sim_batch._CapacityWatch(len(prepared))

    @sim_batch_observer.observe_batch_jobs(sim_batch_observer.current_job_observer())
    def run_one(item: tuple[Any, ...]) -> tuple[dict[str, Any], dict[str, Any]]:
        index, ids, config, spec, worker, ceiling = item
        job_id = manifest.planned_job_id(index) or sim_batch.new_job_id()
        sim_batch_receipt.bind_allocation_record(
            config, job_id, manifest.path, (manifest, index)
        )
        if (message := refusal.message) is not None:
            manifest.record(
                index,
                job_id,
                units_digest(ids),
                state="failed",
                runner_version_refusal=message,
            )
            watch.finished(index)
            return held_back_report(worker, message, outdir), _shard_summary(
                index, ids, job_id, "failed"
            )
        try:
            with sim_batch_transport.scope_sharded_metadata_env():
                sim_batch.submit_job(config, job_id, spec)
                manifest.mark(index, "submitted")
                observed = watch.launch(
                    config, job_id, index, on_phase=partial(manifest.mark, index)
                )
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
            )
            report["environment"]["remote"]["job_ceiling"] = ceiling
            annotate(manifest, index, **sim_batch.capacity_wait_field(config, observed))
            refusal.observe(index, report)
            manifest.mark(index, "collected")
            state = "collected" if report.get("status") == "pass" else "failed"
        except sim_batch.BatchError as exc:
            report = failure_report(
                worker,
                code=exc.code or "batch_error",
                message=str(exc),
                outdir=outdir,
            )
            report["environment"]["remote"]["job_ceiling"] = ceiling
            state = "failed"
        finally:
            watch.finished(index)
        return report, _shard_summary(index, ids, job_id, state)

    cap = (config0.max_concurrent_jobs or len(prepared)) if prepared else 1
    with ThreadPoolExecutor(max_workers=max(1, min(cap, len(prepared)))) as pool:
        results = list(pool.map(run_one, prepared))
    manifest.flush()
    reports = [report for report, _s in results]
    return merge_reports(
        reports,
        [summary for _r, summary in results],
        outdir=outdir,
        shard_map=_batch_common.repo_relative_str(manifest.path),
        extra_remote=config0.launch_environment(),
    )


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


def _partial_state(
    config: sim_batch.BatchConfig, manifest: DeckShardManifest, entry: dict[str, Any]
) -> tuple[str, dict[str, Any] | None]:
    """An unfinished shard's remote state and the status read that gave it (#10200)."""
    job_id = str(entry["job_id"])
    try:
        status = sim_batch._read_status(config, job_id, sim_batch._run_subprocess)
    except Exception:  # An unreadable status is "unknown".
        status = None
    # Record terminal IDs even when cancellation ends collection before polling.
    state = str((status or {}).get("state") or "unknown")
    on_state = sim_batch_observer.observed_state_hook(job_id)
    if on_state is not None and state in sim_batch.BATCH_TERMINAL_STATES:
        on_state(state)
    terminal_or_cancelled(job_id, status or {})
    if (
        state in sim_batch.BATCH_WAITING_STATES
        or state in sim_batch.BATCH_TERMINAL_STATES
    ):
        # The worker ran. Even if collection fails, a submit retry must skip it.
        manifest.mark(entry["index"], "launched")
    elif entry.get("state") == "submitted":
        return "unlaunched", status
    return state, status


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
    try:
        if collect_partial:
            state, status = _partial_state(config, manifest, entry)
            if state not in sim_batch.BATCH_TERMINAL_STATES:
                return (
                    unfinished_report(
                        config, job_id, worker, state, status, outdir=outdir
                    ),
                    state,
                )
        if not sim_batch.job_exists(config, job_id):
            message = (
                f"no batch job {job_id!r} for this shard (expired or wrong bucket)"
            )
            return (
                failure_report(
                    worker, code=SHARD_LOST_CODE, message=message, outdir=outdir
                ),
                "failed",
            )
        submitted = sim_batch._submitted_job_config(config, job_id)
        report = sim_decks_collect.collect(
            submitted,
            job_id,
            worker,
            outdir=outdir,
            policy=policy,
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
