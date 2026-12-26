"""Plan a blocking deck dispatch against the submitted jobs in its shard map."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_plan,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_decks_batch,
    sim_decks_resume,
    sim_decks_shard_map,
)
from ._broken_pipe import print_diagnostic
from .sim_decks_shard_map import SLICES_KEY
from .sim_errors import SimError
from .sim_request_overrides import _with_capacity_retries_override


def _slice_request(request: dict[str, Any], ids: list[str]) -> dict[str, Any]:
    from .sim_decks import DECKS_FIELD

    wanted = set(ids)
    return {
        **request,
        DECKS_FIELD: [
            entry for entry in request[DECKS_FIELD] if entry.get("id") in wanted
        ],
    }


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


@dataclass
class RecordedJobs:
    """The previous map, including reservations a changed request supersedes."""

    document: dict[str, Any]
    matches: bool

    @classmethod
    def read(cls, request: dict[str, Any], outdir: str) -> RecordedJobs | None:
        path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
        if not os.path.isfile(path):
            return None
        try:
            doc = sim_decks_shard_map.read_document(path, action="--resume")
        except SimError as exc:
            print_diagnostic(f"klt sim: {exc}. Planning fresh jobs.")
            return None
        ids = [unit for chunk in doc[SLICES_KEY] for unit in chunk]
        jobs = [e["job_id"] for e in doc["shards"]]
        if (
            doc.get("mode") != "decks"
            or len(set(ids)) != len(ids)
            or len(set(jobs)) != len(jobs)
            or not all(sim_batch_async._JOB_ID_RE.fullmatch(j) for j in jobs)
        ):
            print_diagnostic(
                f"klt sim: --resume: invalid deck jobs in {path}. Planning fresh jobs."
            )
            return None
        matches = doc["fingerprint"] == sim_batch_shards.request_sha256(request)
        return cls(
            doc, matches and sim_batch_shards.shard_map_mismatch(doc, request) is None
        )

    def pending_slices(
        self, pending: list[dict[str, Any]]
    ) -> list[list[dict[str, Any]]]:
        """Keep recorded groups when skipping units would rebalance the shards."""
        by_id = {u["id"]: u for u in pending}
        if not self.matches or not any(
            e.get("state") == "submitted"
            and set(self.document[SLICES_KEY][e["index"]]) <= by_id.keys()
            for e in self.document["shards"]
        ):
            return []
        groups = [
            [by_id[i] for i in ids if i in by_id] for ids in self.document[SLICES_KEY]
        ]
        groups = [group for group in groups if group]
        if [u["id"] for group in groups for u in group] != list(by_id):
            return []
        return groups

    def warn_superseded(self, dispatch: dict[str, list[str]]) -> None:
        for row in self.document["shards"]:
            old = row["job_id"]
            if row.get("state") != "submitted" or old in dispatch:
                continue
            ids = set(self.document[SLICES_KEY][row["index"]])
            replacements = [
                job for job, group in dispatch.items() if ids.intersection(group)
            ]
            detail = f", replacement: {', '.join(replacements)}" if replacements else ""
            print_diagnostic(
                f"klt sim: --resume: superseded job {old}{detail}. "
                f"To release its reservation, run klt sim --cancel {old}"
            )


@dataclass
class DeckJob:
    index: int
    ids: list[str]
    config: sim_batch.BatchConfig
    spec: sim_batch.BatchJobSpec
    worker: dict[str, Any]
    ceiling: dict[str, Any]
    inputs_sha256: str
    job_id: str = ""
    upload_root: str | None = None
    submitted_at: str | None = None


def _stage_jobs(
    pending_request: dict[str, Any],
    groups: list[list[str]],
    request_dir: str,
    wait: float | None,
    staging: str,
) -> list[DeckJob]:
    from . import sim_decks

    prepared = []
    for index, ids in enumerate(groups):
        sub = _slice_request(pending_request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        try:
            config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
                sub, files, worker, capacity_wait_flag=wait
            )
            root, digest = sim_decks_shard_map.stage_inputs(spec, index, staging)
        except sim_batch.BatchError as exc:
            raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
        prepared.append(
            DeckJob(index, ids, config, spec, worker, ceiling, digest, upload_root=root)
        )

    return prepared


def prepare(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    request_dir: str,
    outdir: str,
    wait: float | None,
    recorded: RecordedJobs | None,
    staging: str,
) -> tuple[sim_decks_shard_map.DeckShardManifest, list[DeckJob]]:
    from . import sim_decks

    path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    groups = [[u["id"] for u in chunk] for chunk in slices]
    prepared = _stage_jobs(pending_request, groups, request_dir, wait, staging)
    config = prepared[0].config
    document = None
    if sim_decks_resume.retry_shards():
        document = sim_decks_shard_map.load(request, path)
    elif (
        recorded
        and recorded.matches
        and sim_decks_shard_map.location_mismatch(recorded.document, config, request)
        is None
    ):
        document = recorded.document
    # Keep original indexes and completed rows when each pending group is intact.
    old_rows = (
        {tuple(document[SLICES_KEY][e["index"]]): e for e in document["shards"]}
        if document
        else {}
    )
    map_groups = groups
    prior: dict[str, dict[str, Any]] = {}
    if document and all(tuple(group) in old_rows for group in groups):
        map_groups = document[SLICES_KEY]
        prior = {str(e["index"]): e for e in document["shards"]}
    indexes = {tuple(group): i for i, group in enumerate(map_groups)}
    for job in prepared:
        key = tuple(job.ids)
        job.index = indexes[key]
        old = old_rows.get(key)
        if (
            recorded
            and old
            and old.get("state") == "submitted"
            and old.get("inputs_sha256", job.inputs_sha256) == job.inputs_sha256
        ):
            job.job_id = old["job_id"]
            job.upload_root = None
            prior[str(job.index)] = {**old, "index": job.index}
        else:
            job.job_id = sim_batch.new_job_id()
            prior[str(job.index)] = sim_batch_shard_map.pending_entry(
                job.index,
                job.job_id,
                sim_decks_shard_map.units_digest(job.ids),
                job_ceiling=job.ceiling,
                inputs_sha256=job.inputs_sha256,
            )

    manifest = sim_decks_shard_map.DeckShardManifest(
        path,
        sim_batch_shards.request_sha256(request),
        len(map_groups),
        prior=prior,
        location={
            **sim_decks_shard_map.job_location(prepared[0].config),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": sim_decks.DECK_MODE,
            SLICES_KEY: map_groups,
        },
    )
    manifest.flush()
    if recorded:
        recorded.warn_superseded({job.job_id: job.ids for job in prepared})
    return manifest, prepared


def run_pending(
    request: dict[str, Any],
    pending: list[dict[str, Any]],
    *,
    request_dir: str,
    backend: str,
    outdir: str,
    ngspice_binary: str,
    resume: bool,
    capacity_wait_flag: float | None = None,
    capacity_retries: int | None = None,
) -> dict[str, Any]:
    """Submit only the ``pending`` units as one batch job (an empty report
    when a resume left nothing to run), or as one job per slice when the
    split cap cuts them (issue #5378). ``capacity_wait_flag`` reaches every
    launch's report (issue #9944)."""
    from . import sim_batch_observer, sim_decks, sim_decks_split

    recorded = None
    if resume and sim_batch_observer.current_job_observer() is None:
        recorded = RecordedJobs.read(request, outdir)
    if not pending:
        if recorded:
            recorded.warn_superseded({})
        return sim_decks._build_deck_report(
            units=[],
            results=[],
            backend=backend,
            outdir=outdir,
            ngspice_binary=ngspice_binary,
            max_workers=1,
        )
    pending_request = _slice_request(request, [u["id"] for u in pending])
    # Apply the launch flag to the dispatch, preserving older maps' request identity.
    pending_request = _with_capacity_retries_override(pending_request, capacity_retries)
    retained = recorded.pending_slices(pending) if recorded else []
    slices = retained or sim_decks_split.plan_slices(pending_request, pending)
    if len(slices) > 1 or retained or sim_decks_resume.retry_shards():
        return sim_decks_split.run_split(
            request,
            pending_request,
            slices,
            recorded=recorded,
            request_dir=request_dir,
            outdir=outdir,
            capacity_wait_flag=capacity_wait_flag,
        )
    files, worker_request = sim_decks.stage_deck_job(
        pending_request, request_dir=request_dir
    )
    return sim_decks_batch._run_decks_batch(
        pending_request,
        files,
        worker_request,
        recorded=recorded,
        outdir=outdir,
        capacity_wait_flag=capacity_wait_flag,
    )
