"""Plan a blocking deck dispatch against the submitted jobs in its shard map."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import partial
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_launch_record,
    sim_batch_plan,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_decks_batch,
    sim_decks_resume,
    sim_decks_shard_map,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_launch_record import shard_launch_unconfirmed
from .sim_batch_refusal import BatchLaunchUnknown
from .sim_decks_shard_map import BLOCKING_RUN_KEY, SLICES_KEY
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

    def unconfirmed_slices(self) -> list[list[str]]:
        """The deck groups of jobs whose paid launch is still unconfirmed."""
        return [
            self.document[SLICES_KEY][e["index"]]
            for e in self.document["shards"]
            if shard_launch_unconfirmed(e)
        ]

    def pending_slices(
        self, request: dict[str, Any], pending: list[dict[str, Any]]
    ) -> list[list[dict[str, Any]]]:
        """Keep recorded groups when skipping units would rebalance the shards."""
        by_id = {u["id"]: u for u in pending}
        held = self.unconfirmed_slices()
        if not self.matches or not any(
            (e.get("state") in ("pending", "submitted") or shard_launch_unconfirmed(e))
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
        # An unconfirmed job already has its group, which cannot be split now.
        return [
            chunk
            for group in groups
            for chunk in (
                [group]
                if [u["id"] for u in group] in held
                else sim_decks_batch.balanced_slices(config, group)
            )
        ]

    def warn_superseded(self, dispatch: dict[str, list[str]]) -> None:
        for row in self.document["shards"]:
            old = row["job_id"]
            if row["state"] not in ("pending", "submitted") or old in dispatch:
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
    spec: sim_batch.BatchJobSpec
    worker: dict[str, Any]
    ceiling: dict[str, Any]
    inputs_sha256: str
    job_id: str = ""
    upload_root: str | None = None
    submitted_at: str | None = None
    #: The map row of an earlier paid launch that is still unconfirmed.
    unconfirmed: dict[str, Any] | None = None

    def keep_unconfirmed(self, old: dict[str, Any]) -> None:
        """Keep ``old``'s job: it may still start, so it is never replaced."""
        if old.get("inputs_sha256", self.inputs_sha256) != self.inputs_sha256:
            raise BatchLaunchUnknown(
                old["job_id"],
                f"The inputs of deck(s) {', '.join(self.ids)} changed since their "
                "paid launch, so no replacement was launched",
            )
        self.job_id, self.upload_root, self.unconfirmed = old["job_id"], None, old

    def launch(
        self,
        watch: sim_batch._CapacityWatch,
        manifest: sim_decks_shard_map.DeckShardManifest,
        attached: sim_decks_shard_map.DeckShardManifest | None,
    ) -> tuple[str | None, sim_batch.CapacityWaitObserved | None]:
        """Launch the job if it needs it; only confirm an unconfirmed one."""
        if self.unconfirmed is not None:
            sim_batch_launch_record.confirmed_shard(
                self.config, manifest, self.index, self.unconfirmed
            )
            return None, None
        return watch.launch(
            self.config,
            self.job_id,
            self.index,
            on_phase=partial(manifest.mark, self.index),
            attached=attached,
        )

    def submit_if_needed(
        self,
        manifest: sim_decks_shard_map.DeckShardManifest,
        timestamps: sim_decks_batch.ClientTimestamps,
    ) -> None:
        if self.upload_root is None:
            return
        self.submitted_at = timestamps.client_submitted_at = sim_batch._utc_now()
        sim_batch.submit_job(
            self.config, self.job_id, self.spec, staged_inputs_root=self.upload_root
        )
        manifest.mark(self.index, "submitted")
        self.upload_root = None

    def can_reuse(self, old: dict[str, Any]) -> bool:
        # An upload can publish job.json before its acknowledgement is lost.
        if old.get("state") not in ("pending", "submitted"):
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
        config, spec, ceiling = sim_decks_batch._prepare_decks_batch(
            sub, files, worker, capacity_wait_flag=wait
        )
        root, digest = sim_decks_shard_map.stage_inputs(spec, index, staging)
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
    map_groups = list(groups)
    pending_ids = {unit for group in groups for unit in group}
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
        if old and shard_launch_unconfirmed(old):
            job.keep_unconfirmed(old)
            prior[str(job.index)] = {**old, "index": job.index}
        elif recorded and old and job.can_reuse(old):
            job.job_id = old["job_id"]
            job.upload_root = None
            prior[str(job.index)] = {
                **old,
                "state": "submitted",
                "index": job.index,
                "inputs_sha256": job.inputs_sha256,
            }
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
            BLOCKING_RUN_KEY: True,
        },
    )
    if recorded:
        recorded.warn_superseded({job.job_id: job.ids for job in prepared})
    manifest.flush()
    if manifest.hosts > 1:
        print_diagnostic(
            f"klt sim: notice: splitting {sum(len(job.ids) for job in prepared)} "
            f"decks into {len(prepared)} batch jobs of at most "
            f"{max(len(job.ids) for job in prepared)} decks each "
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
    from . import sim_batch_observer, sim_decks, sim_decks_split

    recorded = RecordedJobs.read(request, outdir) if resume else None
    # A batch-set member plans afresh, unless that would replace an unconfirmed job.
    member = sim_batch_observer.current_job_observer() is not None
    if member and recorded and not recorded.unconfirmed_slices():
        recorded = None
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
    pending_ids = [unit["id"] for unit in pending]
    pending_request = _slice_request(request, pending_ids)
    # Apply the launch flag to the dispatch, preserving older maps' request identity.
    pending_request = _with_capacity_retries_override(pending_request, capacity_retries)
    retained = recorded.pending_slices(pending_request, pending) if recorded else []
    slices = retained or sim_decks_split.plan_slices(pending_request, pending)
    # A replacement for a recorded run needs a durable ID even if it now fits
    # in a single job. Use the same write-before-upload plan on every resume.
    if len(slices) > 1 or recorded or sim_decks_resume.retry_shards():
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
        outdir=outdir,
        capacity_wait_flag=capacity_wait_flag,
        attach_deck_ids=tuple(pending_ids)
        if len(pending) < len(request[sim_decks.DECKS_FIELD])
        else (),
    )
