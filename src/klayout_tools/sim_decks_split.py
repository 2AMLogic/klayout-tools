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

import hashlib
import json
import math
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

from . import (
    _batch_common,
    sim_batch,
    sim_batch_plan,
    sim_batch_shards,
    sim_decks,
    sim_decks_collect,
    sim_decks_pool,
    sim_remote,
)
from .sim_decks_split_failure import (
    RunnerVersionRefusal,
    failure_report,
    held_back_report,
)
from .sim_decks_split_launch import SplitLaunchWatch
from .sim_errors import SimError

#: Shard-map key holding the deck ids of every shard, in shard order.
SLICES_KEY = "deck_slices"


def units_digest(ids: list[str]) -> str:
    """Digest of a shard's ordered deck ids (the map's ``units_sha256``)."""
    return hashlib.sha256(json.dumps(list(ids)).encode("utf-8")).hexdigest()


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
) -> list[tuple[Any, ...]]:
    """Stage and validate every slice before the first S3 write: each
    shard's ``(index, ids, config, spec, worker, job_ceiling)``."""
    prepared = []
    for index, chunk in enumerate(slices):
        ids = [unit["id"] for unit in chunk]
        sub = _slice_request(pending_request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        try:
            config, spec, ceiling = sim_decks._prepare_decks_batch(sub, files, worker)
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        prepared.append((index, ids, config, spec, worker, ceiling))
    return prepared


def _open_manifest(
    request: dict[str, Any],
    prepared: list[tuple[Any, ...]],
    *,
    outdir: str,
    resume: bool,
    submit_only: bool = False,
) -> sim_batch._ShardManifest:
    """The run's shard map under ``outdir``. The whole (pre-resume) request's
    digest is its identity, so ``--attach`` takes the original file. With
    ``resume`` a map the same request already wrote there is reused, never
    replaced: a re-run of ``--submit-only`` keeps its job ids."""
    config0 = prepared[0][2]
    os.makedirs(outdir, exist_ok=True)
    return sim_batch._ShardManifest.open(
        outdir,
        sim_batch_shards.request_sha256(request),
        len(prepared),
        resume=resume,
        submit_only=submit_only,
        location={
            "jobs_prefix": getattr(config0, "jobs_prefix", None),
            "region": getattr(config0, "region", None),
            "profile": getattr(config0, "profile", None),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": sim_decks.DECK_MODE,
            SLICES_KEY: [ids for _i, ids, *_rest in prepared],
        },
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
    config0 = prepared[0][2]
    manifest = _open_manifest(request, prepared, outdir=outdir, resume=False)
    for index, ids, *_rest in prepared:
        manifest.record(index, sim_batch.new_job_id(), units_digest(ids))
    print(
        f"klt sim: notice: splitting {len(pending_request[sim_decks.DECKS_FIELD])} "
        f"decks into {len(slices)} batch jobs of at most "
        f"{max(len(ids) for _i, ids, *_r in prepared)} decks each "
        f"(batch.max_units_per_job; shard map: {manifest.path})",
        file=sys.stderr,
    )

    refusal = RunnerVersionRefusal()
    watch = SplitLaunchWatch(len(prepared))

    def run_one(item: tuple[Any, ...]) -> tuple[dict[str, Any], dict[str, Any]]:
        index, ids, config, spec, worker, _ceiling = item
        job_id = manifest.planned_job_id(index) or sim_batch.new_job_id()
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
            watch.submit(config, job_id, spec, manifest=manifest, index=index)
            watch.launch(config, job_id, manifest=manifest, index=index)
            report = sim_decks_collect.collect(
                config,
                job_id,
                worker,
                outdir=outdir,
                prelaunch=config.feature_diagnostic,
                policy=request,
            )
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
            state = "failed"
        finally:
            watch.finished(index)
        return report, _shard_summary(index, ids, job_id, state)

    cap = (config0.max_concurrent_jobs or len(prepared)) if prepared else 1
    with ThreadPoolExecutor(max_workers=max(1, min(cap, len(prepared)))) as pool:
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
