"""``--submit-only`` for a deck list on the ``batch`` backend (issue #9978).

A list that fits one job is :func:`sim_decks_batch._submit_decks_batch_only`,
as before. A list the split cap cuts into several jobs
(:func:`sim_decks_split.plan_slices`, issue #5378) is the detached half of
the blocking split run (:func:`sim_decks_split.run_split`), as
:func:`sim_batch_async.submit_only` is the corner path's: every slice is
staged and validated, the shard map the blocking run writes is put under
the deck output directory (``<outdir>/batch-shards.json`` -- the request
digest, the job location, ``deck_slices``, and one job id and
``units_sha256`` per shard), one job per slice is launched, and the corner
path's sharded receipt is returned. Nothing is polled or downloaded: a
fresh client runs the original request with ``--attach <map>`` and
:func:`sim_decks_split.attach_split` collects it as it does a blocking
run's map.

Everything that can refuse the submit does so before the first upload: a
concurrency cap below the shard count (a submit launches every job before
it exits, so it cannot start a queued slice later) and an output directory
that already holds a map (resuming a partially launched map is issue
#9979). The map is written through the manifest writer in a raising mode,
so a map that cannot be written fails the submit with nothing uploaded or
launched. A shard whose submit or launch then fails ends the submit with an
error naming the shard and the map, which is kept as it stands.
The shard map, the caller's receipt, and the implicit attach report must
leave each deck's collection directory available for attach. Neither report
may replace the shard map. The split submit owns the output directory from
the occupied-map check through launch.

:mod:`sim_decks` imports this module lazily, inside its ``--submit-only``
branch; this module imports :mod:`sim_decks` at load time.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_plan,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_batch_transport,
    sim_decks,
    sim_decks_batch,
    sim_decks_split,
)
from .output_lock import hold_output_dir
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
SHARD_MAP_UNWRITABLE_CODE = "batch_shard_manifest_unwritable"


@dataclass(frozen=True)
class _Slice:
    index: int
    ids: list[str]
    config: sim_batch.BatchConfig
    spec: sim_batch.BatchJobSpec
    ceiling: dict[str, Any]


#: What stops a shard: the transport's error, or the map write's.
_Failure = sim_batch.BatchError | SimError


class _SubmittedManifest(sim_batch._ShardManifest):
    """The shard map of a submit that returns once every slice is launched.
    Its caller reads the map back from another process, so a write that
    fails raises :class:`OSError` instead of warning (issue #9978); every
    other writer of a map keeps :func:`sim_batch._write_batch_receipt`."""

    def _flush_locked(self) -> None:
        sim_batch_shard_map._publish_batch_json(
            self.path, sim_batch_shard_map.map_document(self)
        )


def submit(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    request_dir: str,
    *,
    outdir: str,
    artifacts_dir: str | None,
    report_out: str | None = None,
) -> dict[str, Any]:
    """``--submit-only`` for the deck list ``request``: the one job's
    receipt, or :func:`submit_split`'s when the split cap cuts the list.
    ``outdir`` is the resolved deck output directory a split writes its map
    under; ``artifacts_dir`` is ``-o`` as given, which the CLI reuses for the
    implicit attach report."""
    slices = sim_decks_split.plan_slices(request, units)
    if len(slices) > 1:
        return submit_split(
            request,
            slices,
            request_dir=request_dir,
            outdir=outdir,
            artifacts_dir=artifacts_dir,
            report_out=report_out,
        )
    files, worker_request = sim_decks.stage_deck_job(request, request_dir=request_dir)
    return sim_decks_batch._submit_decks_batch_only(
        request,
        files,
        worker_request,
        artifacts_dir=outdir if artifacts_dir is not None else None,
    )


def submit_split(
    request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
    outdir: str,
    artifacts_dir: str | None = None,
    report_out: str | None = None,
) -> dict[str, Any]:
    """``--submit-only`` for the ``slices`` of ``request``: the sharded
    submission receipt of :func:`sim_batch_async.submit_only`, its
    ``manifest_path`` the map under ``outdir``.

    ``--wait-for-capacity`` reaches each launch through the request: the
    dispatcher folds the flag into ``batch.capacity_wait_s`` before this
    runs, and a submit returns no report to carry the flag's provenance.
    """
    map_path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    _refuse_report_out(report_out, map_path)
    prepared = _prepare(request, slices, request_dir=request_dir)
    _refuse_capped_concurrency(prepared)
    with hold_output_dir(outdir):
        if os.path.lexists(map_path):
            raise _occupied(map_path)
        _check_collection_dirs(prepared, outdir, map_path, report_out, artifacts_dir)
        manifest, jobs = _record(request, prepared, outdir, map_path)
        _launch(manifest, prepared, jobs, map_path)
    return _receipt(request, prepared, jobs, map_path)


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
    slices: list[list[dict[str, Any]]],
    *,
    request_dir: str,
) -> list[_Slice]:
    """Stage, validate and assess every slice -- the blocking run's own
    preflight -- so a bad one refuses before the map is written."""
    prepared = []
    for index, chunk in enumerate(slices):
        ids = [unit["id"] for unit in chunk]
        sub = sim_decks_split._slice_request(request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        try:
            config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
                sub, files, worker
            )
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        prepared.append(_Slice(index, ids, config, spec, ceiling))
    return prepared


def _refuse_capped_concurrency(prepared: list[_Slice]) -> None:
    """A submit cannot honor ``batch.max_concurrent_jobs`` below the shard
    count: the blocking run starts a queued slice as an earlier one is
    *collected*, and a submit-only client collects nothing, so the queued
    slices would never launch (issue #9978; partial dispatch is #9979)."""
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


def _occupied(map_path: str) -> SimError:
    """The refusal for a map that is already at ``map_path`` -- a file, a
    directory or a symlink, dangling or not -- which is never changed."""
    return SimError(
        f"--submit-only: '{map_path}' already exists: a split deck list writes "
        "its shard map there, and resuming an existing map is not supported "
        "(issue #9979). Use a new -o directory; the existing map is unchanged",
        code=SHARD_MAP_EXISTS_CODE,
    )


def _record(
    request: dict[str, Any],
    prepared: list[_Slice],
    outdir: str,
    map_path: str,
) -> tuple[sim_batch._ShardManifest, dict[int, str]]:
    """Open the shard map the blocking run writes and record every shard's
    job id before the first upload; a write that fails ends the submit."""
    config0 = prepared[0].config
    jobs: dict[int, str] = {}
    try:
        os.makedirs(outdir, exist_ok=True)
        manifest = _SubmittedManifest.open(
            outdir,
            sim_batch_shards.request_sha256(request),
            len(prepared),
            resume=False,
            location={
                "jobs_prefix": getattr(config0, "jobs_prefix", None),
                "region": getattr(config0, "region", None),
                "profile": getattr(config0, "profile", None),
                **sim_batch_shards.shard_map_request_fields(request),
                "mode": sim_decks.DECK_MODE,
                sim_decks_split.SLICES_KEY: [item.ids for item in prepared],
            },
        )
        for item in prepared:
            jobs[item.index] = sim_batch.new_job_id()
            manifest.record(
                item.index, jobs[item.index], sim_decks_split.units_digest(item.ids)
            )
    except OSError as exc:
        raise SimError(
            f"--submit-only: could not write the shard map '{map_path}': {exc}; "
            "nothing was uploaded or launched",
            code=SHARD_MAP_UNWRITABLE_CODE,
        ) from exc
    return manifest, jobs


def _mark(
    manifest: sim_batch._ShardManifest, index: int, state: str, map_path: str
) -> None:
    """Advance shard ``index`` to ``state``; a map write that fails is the
    submit's error, not a warning."""
    try:
        manifest.mark(index, state)
    except OSError as exc:
        raise SimError(
            f"--submit-only: could not update the shard map '{map_path}': {exc}",
            code=SHARD_MAP_UNWRITABLE_CODE,
        ) from exc


def _launch(
    manifest: sim_batch._ShardManifest,
    prepared: list[_Slice],
    jobs: dict[int, str],
    map_path: str,
) -> None:
    """Submit and launch every shard at once (the concurrency preflight
    passed). Every shard settles before the failure of the lowest shard
    ends the submit."""
    watch = sim_batch._CapacityWatch(len(prepared))
    with ThreadPoolExecutor(max_workers=len(prepared)) as pool:
        outcomes = pool.map(
            partial(_launch_shard, manifest, watch, jobs, map_path), prepared
        )
        stopped = next(
            (
                (item, exc)
                for item, exc in zip(prepared, outcomes, strict=True)
                if exc is not None
            ),
            None,
        )
    if stopped is not None:
        item, exc = stopped
        raise _failed_submit(exc, item, jobs[item.index], map_path)


def _launch_shard(
    manifest: sim_batch._ShardManifest,
    watch: Any,
    jobs: dict[int, str],
    map_path: str,
    item: _Slice,
) -> _Failure | None:
    """Submit, then launch, one shard; returns what stopped it. The shard
    map keeps the last state it could write, as the blocking run's does."""
    index, job_id = item.index, jobs[item.index]
    try:
        with sim_batch_transport.scope_sharded_metadata_env():
            sim_batch.submit_job(item.config, job_id, item.spec)
            _mark(manifest, index, "submitted", map_path)
            watch.launch(
                item.config,
                job_id,
                index,
                on_phase=partial(_mark, manifest, index, map_path=map_path),
            )
        _mark(manifest, index, "launched", map_path)
    except (sim_batch.BatchError, SimError) as exc:
        return exc
    finally:
        watch.finished(index)
    return None


def _failed_submit(exc: _Failure, item: _Slice, job_id: str, map_path: str) -> SimError:
    """The submit's error once a shard stopped it: an unwritable map
    already names itself; a transport failure names the shard, the map that
    is kept, and what collects it."""
    if not isinstance(exc, sim_batch.BatchError):
        return exc
    return SimError(
        f"--submit-only: shard {item.index} (job {job_id}) failed: {exc}\n"
        f"Shard map '{map_path}' is kept as it stands: --attach '{map_path}' "
        "--collect-partial collects the shards that launched and reports every "
        "other shard unfinished",
        code=exc.code or "batch_error",
    )


def _receipt(
    request: dict[str, Any],
    prepared: list[_Slice],
    jobs: dict[int, str],
    map_path: str,
) -> dict[str, Any]:
    """The corner path's sharded receipt for the deck slices: each shard's
    slice of the request's deck order, the map, and the assessment of the
    shard with the greatest time bound."""
    shards = []
    unit_start = 0
    for item in prepared:
        job_id = jobs[item.index]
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
        "manifest_path": map_path,
        "bucket": config0.bucket,
        "region": config0.region,
        "jobs_prefix": config0.jobs_prefix,
        "launched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_sha256": sim_batch_shards.request_sha256(request),
        "unit_count": unit_start,
        "job_ceiling": largest.ceiling,
    } | sim_batch_plan.prelaunch_diagnostics_field(config0)
