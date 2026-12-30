"""Plan a blocking deck dispatch against the submitted jobs in its shard map."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_observer,
    sim_batch_owner,
    sim_batch_plan,
    sim_batch_receipt,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_decks_batch,
    sim_decks_inputs,
    sim_decks_jobs,
    sim_decks_reattach,
    sim_decks_resume,
    sim_decks_shard_map,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_prelaunch import reconcile_engine_minimum
from .sim_decks_shard_map import BLOCKING_RUN_KEY, SLICES_KEY, slice_request
from .sim_errors import SimError
from .sim_report_destination import protect_recovery_files
from .sim_request_overrides import _with_capacity_retries_override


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


def _has_reservation(row: dict[str, Any]) -> bool:
    # Even a pending upload can publish job.json before losing its acknowledgement.
    return row["state"] in ("pending", "submitted") and not (
        sim_batch_observer.is_retired_job(row["job_id"])
    )


@dataclass
class RecordedJobs:
    """The previous map, including reservations a changed request supersedes."""

    document: dict[str, Any]
    matches: bool

    @classmethod
    def read(cls, request: dict[str, Any], outdir: str) -> RecordedJobs | None:
        path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
        if not os.path.lexists(path):
            return None
        if os.path.islink(path) or not os.path.isfile(path):
            raise SimError(
                f"--resume: {path} is not a regular shard map",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        doc = sim_decks_shard_map.read_document(path, action="--resume")
        ids = [unit for chunk in doc[SLICES_KEY] for unit in chunk]
        jobs = [e["job_id"] for e in doc["shards"]]
        if (
            doc.get("mode") != "decks"
            or len(set(ids)) != len(ids)
            or len(set(jobs)) != len(jobs)
            or not all(sim_batch_async._JOB_ID_RE.fullmatch(j) for j in jobs)
            or any(
                e.get("state")
                not in ("pending", "failed", *sim_batch._ShardManifest._STATE_FIELDS)
                for e in doc["shards"]
            )
        ):
            raise SimError(
                f"--resume: invalid deck jobs in {path}",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        written_as = [
            form
            for form in sim_decks_shard_map.resume_switch_forms(request)
            if doc["fingerprint"] == sim_batch_shards.request_sha256(form)
        ]
        if written_as and set(ids).difference(d["id"] for d in request["decks"]):
            raise SimError(
                f"--resume: {path} records a deck outside its request",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        return cls(
            doc,
            any(
                sim_batch_shards.shard_map_mismatch(doc, form) is None
                for form in written_as
            ),
        )

    def pending_slices(
        self, request: dict[str, Any], pending: list[dict[str, Any]]
    ) -> list[list[dict[str, Any]]]:
        """Keep recorded groups when skipping units would rebalance the shards."""
        by_id = {u["id"]: u for u in pending}
        if not self.matches or not any(
            _has_reservation(e)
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
        # A group that still fits keeps its reservation even when a sibling splits.
        config = sim_batch.resolve_batch_config(
            request,
            corner_count=1,
            timeout_s=sim_batch_plan.deck_serial_worst_s(pending),
            check_runner=False,
        )
        return [
            chunk
            for group in groups
            for chunk in sim_decks_batch.balanced_slices(config, group)
        ]

    def warn_superseded(self, dispatch: dict[str, list[str]]) -> None:
        for row in self.document["shards"]:
            old = row["job_id"]
            if old in dispatch or not _has_reservation(row):
                continue
            ids = set(self.document[SLICES_KEY][row["index"]])
            replacements = [
                job for job, group in dispatch.items() if ids.intersection(group)
            ]
            detail = f", replacement: {', '.join(replacements)}" if replacements else ""
            qualifier = "possibly submitted " if row["state"] == "pending" else ""
            print_diagnostic(
                f"klt sim: --resume: superseded {qualifier}job {old}{detail}. "
                f"To release its reservation, run klt sim --cancel {old} "
                "using the original fleet settings."
            )


@dataclass
class DeckJob:
    index: int
    ids: list[str]
    config: sim_batch.BatchConfig
    worker: dict[str, Any]
    spec: sim_batch.BatchJobSpec | None = None
    ceiling: dict[str, Any] | None = None
    inputs_sha256: str | None = None
    deck_inputs: dict[str, str] = field(default_factory=dict)
    follow: sim_decks_jobs.RecordedJob | None = None
    job_id: str = ""
    upload_root: str | None = None
    submitted_at: str | None = None

    def submit_if_needed(
        self,
        manifest: sim_decks_shard_map.DeckShardManifest,
        timestamps: sim_decks_batch.ClientTimestamps,
    ) -> None:
        if self.spec is None:
            return
        if self.upload_root is None:
            sim_batch_observer.notify_attached(
                self.config,
                self.job_id,
                staged=True,
                allocated=sim_batch_receipt.shard_confirms_allocation(
                    (manifest, self.index), self.job_id
                ),
            )
            return
        self.submitted_at = timestamps.client_submitted_at = sim_batch._utc_now()
        sim_batch.submit_job(
            self.config,
            self.job_id,
            self.spec,
            staged_inputs_root=self.upload_root,
            unit_count=len(self.ids),
            shard=(self.index, manifest.hosts),
        )
        manifest.mark(self.index, "submitted")
        self.upload_root = None

    def can_reuse(self, old: dict[str, Any]) -> bool:
        if not _has_reservation(old):
            return False
        digest = old.get("inputs_sha256")
        if digest is not None and digest != self.inputs_sha256:
            return False
        if not sim_batch.job_exists(self.config, old["job_id"]):
            return False
        if digest is None:
            digest = sim_decks_shard_map.uploaded_inputs_digest(
                self.config, old["job_id"]
            )
        return bool(digest == self.inputs_sha256)


def launch_config(prepared: list[DeckJob]) -> sim_batch.BatchConfig:
    """The config of the run's launches. Followed jobs come first and keep the
    request as written, without overrides such as ``--capacity-retries``."""
    return next((j for j in prepared if j.follow is None), prepared[0]).config


def _stage_jobs(
    pending_request: dict[str, Any],
    groups: list[list[str]],
    request_dir: str,
    wait: float | None,
    staging: str,
) -> list[DeckJob]:
    from . import sim_decks

    prepared: list[DeckJob] = []
    for index, ids in enumerate(groups):
        sub = slice_request(pending_request, ids)
        files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
        config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
            sub, files, worker, capacity_wait_flag=wait
        )
        root, digest = sim_decks_shard_map.stage_inputs(spec, index, staging)
        prepared.append(
            DeckJob(
                index,
                ids,
                config,
                worker,
                spec,
                ceiling,
                digest,
                deck_inputs=sim_decks_inputs.staged_digests(root),
                upload_root=root,
            )
        )
    configs = reconcile_engine_minimum(pending_request, [j.config for j in prepared])
    for job, config in zip(prepared, configs, strict=True):
        job.config = config
    return prepared


def prepare(
    request: dict[str, Any],
    pending_request: dict[str, Any],
    slices: list[list[dict[str, Any]]],
    request_dir: str,
    outdir: str,
    wait: float | None,
    recorded: RecordedJobs | None,
    follow: Sequence[sim_decks_jobs.RecordedJob],
    staging: str,
) -> tuple[sim_decks_shard_map.DeckShardManifest, list[DeckJob]]:
    from . import sim_decks

    path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    protect_recovery_files(path)  # rechecked at publication
    groups = [[u["id"] for u in chunk] for chunk in slices]
    # Collectors run first so they can release their slots before new launches.
    prepared = []
    for previous in follow:
        config, worker = sim_decks_reattach.prepare_job(request, previous, request_dir)
        prepared.append(
            DeckJob(
                0, previous.ids, config, worker, follow=previous, job_id=previous.job_id
            )
        )
    prepared.extend(_stage_jobs(pending_request, groups, request_dir, wait, staging))
    config = prepared[0].config
    document = None
    if sim_decks_resume.retry_shards():
        document = sim_decks_shard_map.load(request, path)
    elif (
        recorded
        and recorded.matches
        and not sim_decks_shard_map.location_mismatch(
            recorded.document, config, request
        )
    ):
        document = recorded.document
    # Keep completed rows even if a new ceiling splits one of their siblings.
    old_rows = (
        {tuple(document[SLICES_KEY][e["index"]]): e for e in document["shards"]}
        if document
        else {}
    )
    map_groups = [job.ids for job in prepared]
    pending_ids = {unit for group in map_groups for unit in group}
    # A mixed resume map describes only the work of this invocation. A
    # reservation retry also needs the completed rows of the original plan.
    if not follow or sim_decks_resume.retry_shards():
        map_groups.extend(
            list(group) for group in old_rows if pending_ids.isdisjoint(group)
        )
    order = {unit["id"]: i for i, unit in enumerate(request[sim_decks.DECKS_FIELD])}
    map_groups.sort(key=lambda group: order[group[0]])
    indexes = {tuple(group): i for i, group in enumerate(map_groups)}
    prior = {
        str(indexes[group]): {**entry, "index": indexes[group]}
        for group, entry in old_rows.items()
        if group in indexes
    }
    for job in prepared:
        key = tuple(job.ids)
        job.index = indexes[key]
        old = old_rows.get(key)
        if job.follow is not None:
            entry = {**job.follow.entry, "index": job.index}
            job.follow = replace(job.follow, entry=entry)
            prior[str(job.index)] = entry
        elif recorded and old and job.can_reuse(old):
            job.job_id = old["job_id"]
            job.upload_root = None
            prior[str(job.index)] = {
                **old,
                "state": "submitted",
                "index": job.index,
                "inputs_sha256": job.inputs_sha256,
                **sim_decks_jobs.job_fields(job.config, job.deck_inputs),
            }
        else:
            job.job_id = sim_batch.new_job_id()
            prior[str(job.index)] = sim_batch_shard_map.pending_entry(
                job.index,
                job.job_id,
                sim_decks_shard_map.units_digest(job.ids),
                job_ceiling=job.ceiling,
                inputs_sha256=job.inputs_sha256,
                **sim_decks_jobs.job_fields(job.config, job.deck_inputs),
            )

    manifest = sim_decks_shard_map.DeckShardManifest(
        path,
        sim_batch_shards.request_sha256(request),
        len(map_groups),
        prior=prior,
        location={
            **sim_decks_shard_map.job_location(prepared[0].config),
            **sim_decks_shard_map.admit(
                path,
                request,
                recorded.document if recorded else {},
                prepared[0].config,
                "--resume" if recorded else "run",
            ),
            **sim_batch_shards.shard_map_request_fields(request),
            "mode": sim_decks.DECK_MODE,
            SLICES_KEY: map_groups,
            BLOCKING_RUN_KEY: True,
        },
    )
    if recorded:
        recorded.warn_superseded({job.job_id: job.ids for job in prepared})
    sim_decks_jobs.keep_records(request, outdir)
    manifest.flush()
    if groups and (len(groups) > 1 or (not follow and manifest.hosts > 1)):
        print_diagnostic(
            f"klt sim: notice: splitting {sum(map(len, groups))} "
            f"decks into {len(groups)} batch jobs of at most "
            f"{max(map(len, groups))} decks each "
            f"(shard map: {manifest.path})",
        )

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
    from . import sim_decks, sim_decks_split

    recorded = None
    follow: list[sim_decks_jobs.RecordedJob] = []
    occupied = 0
    # A set resume uses the same fleet-checked reservations as a standalone
    # resume. A partial-report retry already withdrew its unfinished shards.
    if resume and sim_batch_observer.capacity_retry_report() is None:
        recorded = RecordedJobs.read(request, outdir)
    if recorded and pending and sim_batch_owner.RECORD_KEY in recorded.document:
        # Refuse beside a live submitter before anything is probed or launched.
        path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
        sim_decks_shard_map.admit(path, request, recorded.document)
    if resume and pending:
        follow, pending = sim_decks_reattach.plan(
            request, pending, request_dir=request_dir, outdir=outdir
        )
        occupied = sim_decks_reattach.occupied_slots(
            request, pending, follow, outdir=outdir
        )
    if not pending and not follow:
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
    pending_ids = [unit["id"] for unit in pending]
    pending_request = slice_request(request, pending_ids)
    # Apply the launch flag to the dispatch, preserving older maps' request identity.
    pending_request = _with_capacity_retries_override(pending_request, capacity_retries)
    retained = recorded.pending_slices(pending_request, pending) if recorded else []
    slices = retained or (plan_slices(pending_request, pending) if pending else [])
    # A replacement for a recorded run needs a durable ID even if it now fits
    # in a single job. Use the same write-before-upload plan on every resume.
    # Only that plan can hold a job back for a slot.
    if (
        len(follow) + len(slices) > 1
        or ((recorded or occupied) and slices)
        or sim_decks_resume.retry_shards()
        or (follow and follow[0].unconfirmed and follow[0].manifest is not None)
    ):
        return sim_decks_split.run_split(
            request,
            pending_request,
            slices,
            recorded=recorded,
            follow=follow,
            occupied=occupied,
            request_dir=request_dir,
            outdir=outdir,
            capacity_wait_flag=capacity_wait_flag,
        )
    if follow:
        return sim_decks_reattach.collect_job(
            request, follow[0], request_dir=request_dir, outdir=outdir
        )
    files, worker_request = sim_decks.stage_deck_job(
        pending_request, request_dir=request_dir
    )
    return sim_decks_batch._run_decks_batch(
        pending_request,
        files,
        worker_request,
        outdir=outdir,
        capacity_wait_flag=capacity_wait_flag,
        attach_deck_ids=tuple(pending_ids)
        if len(pending) < len(request[sim_decks.DECKS_FIELD])
        else (),
    )
