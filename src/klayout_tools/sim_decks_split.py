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
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from functools import partial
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
    sim_deck_init_provenance,
    sim_decks,
    sim_decks_attach,
    sim_decks_batch,
    sim_decks_collect,
    sim_decks_inputs,
    sim_decks_jobs,
    sim_decks_pool,
    sim_decks_pool_width,
    sim_decks_reattach,
    sim_decks_resume,
)
from ._broken_pipe import print_diagnostic
from .output_lock import hold_output_dir
from .sim_decks_shard_map import (
    SLICES_KEY,
    DeckShardManifest,
    annotate,
    launch_facts,
    units_digest,
)
from .sim_decks_shard_map import load as _load_shard_map
from .sim_decks_shard_map import slice_request as _slice_request
from .sim_decks_split_failure import (
    RunnerVersionRefusal,
    failure_report,
    held_back_report,
)
from .sim_errors import SimError


def plan_slices(
    request: dict[str, Any], units: list[dict[str, Any]]
) -> list[list[dict[str, Any]]]:
    """Keep recorded retry slices, or plan the jobs for a fresh submission."""
    if previous_shards := sim_decks_resume.retry_shards():
        return sim_decks_resume.retry_slices(previous_shards, units)
    config = sim_batch.resolve_batch_config(
        request,
        corner_count=1,
        timeout_s=sim_batch_plan.deck_serial_worst_s(units),
        check_runner=False,
    )
    return sim_decks_batch.balanced_slices(config, units)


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


def _prepare_shards(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    follow: Sequence[sim_decks_reattach.RecordedJob],
    *,
    request_dir: str,
    capacity_wait_flag: float | None,
) -> list[tuple[Any, ...]]:
    """``(index, ids, config, spec, worker, ceiling)`` of every shard, the
    ``follow`` jobs first (they have no spec to submit), then one per slice."""
    prepared: list[tuple[Any, ...]] = []
    try:
        for job in follow:
            config, worker = sim_decks_reattach.prepare_job(request, job, request_dir)
            prepared.append((len(prepared), job.ids, config, None, worker, None))
        for chunk in slices:
            ids = [unit["id"] for unit in chunk]
            sub = _slice_request(pending_request, ids)
            files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
            config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
                sub, files, worker, capacity_wait_flag=capacity_wait_flag
            )
            prepared.append((len(prepared), ids, config, spec, worker, ceiling))
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    return prepared


def _open_map(
    request: dict[str, Any],
    prepared: list[tuple[Any, ...]],
    follow: Sequence[sim_decks_reattach.RecordedJob],
    outdir: str,
) -> sim_batch._ShardManifest:
    """The new shard map of ``prepared``, holding the ``follow`` jobs' entries."""
    config = prepared[-1][2]
    os.makedirs(outdir, exist_ok=True)
    manifest = sim_batch._ShardManifest.open(
        outdir,
        sim_batch_shards.request_sha256(request),
        len(prepared),
        resume=False,
        location={
            "jobs_prefix": getattr(config, "jobs_prefix", None),
            "region": getattr(config, "region", None),
            "profile": getattr(config, "profile", None),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": sim_decks.DECK_MODE,
            SLICES_KEY: [ids for _i, ids, *_rest in prepared],
        },
    )
    manifest.prior.update(
        (str(index), {**job.entry, "index": index}) for index, job in enumerate(follow)
    )
    return manifest


def _record_slices(
    manifest: sim_batch._ShardManifest | DeckShardManifest,
    fresh: list[tuple[Any, ...]],
    *,
    followed: bool,
) -> None:
    """Record a new job id per slice, before the first submit, and say how
    the decks were split."""
    for index, ids, *_rest, ceiling in fresh:
        manifest.record(
            index,
            sim_batch.new_job_id(),
            units_digest(ids),
            job_ceiling=ceiling,  # per-shard ceiling (#10200)
        )
    if len(fresh) > 1 or not followed:
        sizes = [len(ids) for _index, ids, *_rest in fresh]
        print_diagnostic(
            f"klt sim: notice: splitting {sum(sizes)} decks into "
            f"{len(sizes)} batch jobs of at most {max(sizes)} decks each "
            f"(shard map: {manifest.path})",
        )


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
    follow: Sequence[sim_decks_reattach.RecordedJob] = (),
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
    ``capacity_wait.source`` says ``flag`` (issue #9944).

    ``follow`` are the jobs of an earlier run that ``--resume`` collects rather
    than submits again (issue #10669). They come first, keep their job ids in
    the new map, and count toward ``batch.max_concurrent_jobs``."""
    prepared = _prepare_shards(
        request,
        pending_request,
        slices,
        follow,
        request_dir=request_dir,
        capacity_wait_flag=capacity_wait_flag,
    )
    config0 = prepared[-1][2]
    sim_decks_jobs.keep_records(request, outdir)
    manifest: Any = _open_map(request, prepared, follow, outdir)
    if sim_decks_resume.retry_shards():
        # Preserve the completed rows and replace only the refused slices. The
        # new indexes cannot shift ``follow[index]`` below: ``plan`` follows no
        # job during a capacity retry.
        document = _load_shard_map(request, manifest.path)
        manifest = DeckShardManifest.from_document(manifest.path, document)
        indexes = {tuple(ids): i for i, ids in enumerate(document[SLICES_KEY])}
        prepared = [
            (indexes[tuple(ids)], ids, *rest) for _index, ids, *rest in prepared
        ]
    _record_slices(manifest, prepared[len(follow) :], followed=bool(follow))

    refusal = RunnerVersionRefusal()
    watch = sim_batch._CapacityWatch(len(prepared))
    slots = sim_decks_reattach.JobSlots(config0.max_concurrent_jobs, len(follow))

    @sim_batch_observer.observe_batch_jobs(sim_batch_observer.current_job_observer())
    def run_one(item: tuple[Any, ...]) -> tuple[dict[str, Any], dict[str, Any]]:
        index, ids, config, spec, worker, ceiling = item
        recorded = follow[index] if index < len(follow) else None
        job_id = recorded.job_id if recorded else manifest.planned_job_id(index)
        job_id = job_id or sim_batch.new_job_id()
        sim_batch_receipt.bind_allocation_record(
            config, job_id, manifest.path, (manifest, index)
        )
        if recorded is None and not slots.acquire():
            watch.finished(index)
            report = sim_decks_reattach.cap_held_report(worker, config0, outdir)
            return report, _shard_summary(index, ids, job_id, "pending")
        if recorded is None and (message := refusal.message) is not None:
            slots.release()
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
        timestamps = sim_decks_batch.ClientTimestamps()
        settled, error = False, None
        try:
            if recorded is not None:
                report, state = sim_decks_reattach.follow_job(
                    config, manifest, recorded, worker, outdir, request
                )
                settled = sim_decks_reattach.is_settled(report, state)
                if settled:
                    manifest.mark(index, "collected")
                return report, _shard_summary(index, ids, job_id, state)
            with sim_batch_transport.scope_sharded_metadata_env():
                with sim_decks_inputs.upload_snapshot(spec) as (root, digests):
                    annotate(
                        manifest, index, **sim_decks_jobs.job_fields(config, digests)
                    )
                    timestamps.client_submitted_at = sim_batch._utc_now()
                    sim_batch.submit_job(config, job_id, spec, staged_inputs_root=root)
                manifest.mark(index, "submitted")
                observed = watch.launch(
                    config,
                    job_id,
                    index,
                    on_phase=partial(sim_decks_jobs.mark_shard, manifest, index),
                )
                timestamps.client_launched_at = sim_batch._utc_now()
            manifest.mark(index, "launched")
            report = sim_decks_collect.collect(
                config,
                job_id,
                worker,
                outdir=outdir,
                prelaunch=config.feature_diagnostic,
                prelaunch_init=sim_deck_init_provenance.from_config(request, config),
                policy=request,
                capacity_wait=observed,
                shard_map=manifest.path,
                timestamps=timestamps,
            )
            report["environment"]["remote"]["job_ceiling"] = ceiling
            annotate(manifest, index, **sim_batch.capacity_wait_field(config, observed))
            refusal.observe(index, report)
            state = "collected" if report.get("status") == "pass" else "failed"
            if settled := sim_decks_reattach.is_settled(report, state):
                manifest.mark(index, "collected")
        except sim_batch.BatchError as exc:
            error = exc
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
            # A job that may still be running keeps its slot past this wait.
            check = partial(sim_decks_reattach.keeps_slot, config, manifest, index)
            slots.release(partial(check, job_id, recorded is not None, settled, error))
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
        order=_order(request),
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
                check_budget_ceiling=False,
            )
            report, state = sim_decks_reattach.attach_shard(
                config,
                manifest,
                entry,
                worker,
                outdir,
                request,
                collect_partial=collect_partial,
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
        if sim_decks_reattach.is_settled(report, state):
            manifest.mark(index, "collected")
        if "max_launch_attempts" in remote:
            summary["max_launch_attempts"] = remote["max_launch_attempts"]
        summary["capacity"] = remote.get("capacity")
        shards.append(summary)
    extra = config.launch_environment(shards=shards)
    if unfinished:
        extra.update(unfinished_shards=unfinished, resumable=True)
    return merge_reports(
        reports,
        shards,
        outdir=outdir,
        shard_map=manifest_path,
        order=_order(request),
        extra_remote=extra,
    )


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
