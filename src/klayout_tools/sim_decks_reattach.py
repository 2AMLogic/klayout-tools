"""Which batch jobs a deck list already has, and collecting them again
(issue #10669).

``--resume`` used to submit every deck without a completion record, even while
a job from an earlier run was still running it. Each submit now records what
its job runs: a split run in its shard map, a single job in the
``batch-receipt.json`` that ``--submit-only`` already wrote
(:class:`JobReceipt`). The record holds a digest of every deck's inputs, the
same key that decides whether a finished deck is skipped
(:func:`sim_decks._unit_input_key`), so an edited deck never picks up the
result of the old one. A record without digests gets them from the inputs
the job uploaded (:mod:`sim_decks_inputs`).

:func:`plan` splits the decks left to run into those a recorded job may still
answer for and those to submit. :func:`collect_job` and
:func:`sim_decks_split.run_split` then collect the recorded jobs through
:func:`attach_shard`, the function behind ``--attach <shard map>``. It
launches nothing.

Imports :mod:`sim_decks` at load time; :mod:`sim_decks` imports this module
lazily, inside the functions that use it.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import partial
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_observer,
    sim_batch_plan,
    sim_batch_receipt,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_decks,
    sim_decks_collect,
    sim_decks_inputs,
    sim_decks_resume,
)
from .sim_batch_cancel import terminal_or_cancelled
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE, CANCELLED_STATE
from .sim_decks_shard_map import (
    SLICES_KEY,
    DeckShardManifest,
    launch_facts,
    slice_request,
    units_digest,
)
from .sim_decks_split_failure import (
    failure_report,
    held_back_report,
    unfinished_report,
)
from .sim_errors import SimError

#: Per-unit diagnostic code of a shard whose job is gone / never submitted.
SHARD_LOST_CODE = "lost_shard"
#: Key of a map entry or receipt holding deck id -> digest of its inputs.
DECK_INPUTS_KEY = "deck_inputs"

#: Map entry states of a job no launch was accepted for. ``failed`` is a shard
#: held back after a runner version refusal.
_NEVER_LAUNCHED = ("pending", "submitted", "failed")


class JobReceipt:
    """The submit receipt of a deck list that runs as one job, kept from
    before the launch so a client that dies in between still leaves the job
    id. ``launch_state`` follows a shard map entry's ``state``; the receipt's
    own ``state`` stays ``null`` until the job's outcome was collected."""

    def __init__(
        self,
        outdir: str,
        config: sim_batch.BatchConfig,
        job_id: str,
        request: dict[str, Any],
        deck_inputs: dict[str, str],
    ) -> None:
        self.path = os.path.join(outdir, sim_batch.BATCH_RECEIPT_FILENAME)
        self._document = {
            "job_id": job_id,
            "jobs_prefix": getattr(config, "jobs_prefix", None),
            "region": getattr(config, "region", None),
            "profile": getattr(config, "profile", None),
            "request_sha256": sim_batch_shards.request_sha256(request),
            "unit_count": len(deck_inputs),
            DECK_INPUTS_KEY: deck_inputs,
            "state": None,
        }
        self._entry = sim_batch_shard_map.pending_entry(
            0, job_id, units_digest(list(deck_inputs))
        )
        sim_batch_receipt.bind_allocation_record(config, job_id, self.path, None)

    def mark(self, phase: str) -> None:
        """Record a launch phase, as :meth:`_ShardManifest.mark` does."""
        updated = sim_batch_shard_map.advance_entry(self._entry, phase)
        if updated is None:
            return
        self._entry = updated
        fields = ("launch_started_at", "launched_at", "allocation_confirmed")
        launch = {key: value for key, value in updated.items() if key in fields}
        sim_batch._write_batch_receipt(
            self.path, {**self._document, **launch, "launch_state": updated["state"]}
        )


def settle_receipt(outdir: str, job_id: str, report: dict[str, Any]) -> None:
    """Record the terminal state ``report`` was collected in, when the receipt
    under ``outdir`` is this job's: a later ``--resume`` then submits the decks
    that failed instead of collecting the same failure again."""
    state = (report["environment"].get("remote") or {}).get("state")
    receipt = sim_batch_receipt._read_receipt(outdir)
    if (
        state in sim_batch.BATCH_TERMINAL_STATES
        and receipt is not None
        and receipt.get("job_id") == job_id
    ):
        sim_batch._write_batch_receipt(
            os.path.join(outdir, sim_batch.BATCH_RECEIPT_FILENAME),
            {
                **receipt,
                "state": state,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            },
        )


def is_settled(report: dict[str, Any], state: str) -> bool:
    """Whether a shard's job ended and its outcome is in ``report``. One the
    client stopped polling is not: it may still be running."""
    remote = report["environment"]["remote"]
    return (
        state == "collected" or remote.get("state") in sim_batch.BATCH_TERMINAL_STATES
    )


@dataclass(frozen=True)
class RecordedJob:
    """A job an earlier run recorded. ``entry`` has a shard map entry's shape
    whichever file it came from; ``inputs`` maps each deck to its digest,
    ``None`` in a file from before issue #10669."""

    entry: dict[str, Any]
    inputs: dict[str, str | None]
    reported: bool
    manifest: DeckShardManifest | None = None

    @property
    def job_id(self) -> str:
        return self.entry["job_id"]

    @property
    def ids(self) -> list[str]:
        return list(self.inputs)

    @property
    def launched_at(self) -> str:
        entry = self.entry
        return entry.get("launched_at") or entry.get("launch_started_at") or ""

    def shared_with(self, left: dict[str, str]) -> dict[str, str]:
        """The decks of ``left`` this job runs as they are now. A deck without
        a recorded digest counts until :meth:`confirmed`."""
        ran = self.inputs
        return {i: d for i, d in left.items() if i in ran and ran[i] in (None, d)}

    def confirmed(self, config: Any, left: dict[str, str]) -> dict[str, str]:
        """:meth:`shared_with`, with the digests the record lacks taken from the
        inputs the job uploaded: a deck may have been edited since."""
        if None not in self.inputs.values():
            return self.shared_with(left)
        ran = sim_decks_inputs.submitted_digests(config, self.job_id, left)
        return {i: d for i, d in left.items() if i in self.inputs and ran.get(i) == d}

    def limited_to(self, inputs: dict[str, str]) -> RecordedJob:
        entry = {
            **self.entry,
            "units_sha256": units_digest(list(inputs)),
            DECK_INPUTS_KEY: inputs,
        }
        return replace(self, entry=entry, inputs=dict(inputs))


def _map_jobs(request: dict[str, Any], outdir: str) -> list[RecordedJob]:
    """The jobs of the shard map under ``outdir``. An unreadable map refuses
    the resume, as it does for a corner request: its jobs may be running."""
    path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if document.get("mode") != sim_decks.DECK_MODE:
            return []
        same = document.get("request_sha256") == sim_batch_shards.request_sha256(
            request
        )
        slices = document[SLICES_KEY]
        manifest = DeckShardManifest.from_document(path, document)
        jobs = []
        for entry in document["shards"]:
            recorded = entry.get(DECK_INPUTS_KEY)
            if recorded is None:
                recorded = dict.fromkeys(slices[entry["index"]] if same else ())
            jobs.append(
                RecordedJob(
                    {**entry, "job_id": str(entry["job_id"])},
                    dict(recorded),
                    entry["state"] == "collected",
                    manifest,
                )
            )
        return jobs
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as e:
        raise SimError(
            f"--resume: shard map {path} is unreadable ({e}), and the jobs it "
            "records may still be running. Restore it, or drop --resume to "
            "submit every deck again",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        ) from e


def _receipt_job(request: dict[str, Any], outdir: str) -> list[RecordedJob]:
    """The job of the submit receipt under ``outdir``, if it ran decks."""
    receipt = sim_batch_receipt._read_receipt(outdir)
    if receipt is None or not isinstance(receipt.get("job_id"), str):
        return []
    recorded = receipt.get(DECK_INPUTS_KEY)
    if not isinstance(recorded, dict):
        if receipt.get("request_sha256") != sim_batch_shards.request_sha256(request):
            return []
        recorded = dict.fromkeys(d["id"] for d in request[sim_decks.DECKS_FIELD])
    entry: dict[str, Any] = {
        **sim_batch_shard_map.pending_entry(
            0, receipt["job_id"], units_digest(list(recorded))
        ),
        "state": receipt.get("launch_state", "launched"),
        **{
            key: receipt[key]
            for key in ("launch_started_at", "launched_at", "allocation_confirmed")
            if key in receipt
        },
    }
    reported = receipt.get("state") in sim_batch.BATCH_TERMINAL_STATES
    return [RecordedJob(entry, recorded, reported)]


def _never_started(config: sim_batch.BatchConfig, job: RecordedJob) -> bool:
    """An unknown launch outcome, and no status for as long as a poll waits
    for a first one (issue #9100)."""
    started = job.entry.get("launch_started_at")
    if job.entry["state"] != "launching" or not isinstance(started, str):
        return False
    age = datetime.now(timezone.utc) - datetime.fromisoformat(started)
    return (
        age.total_seconds() >= sim_batch._BATCH_PROVISION_SLACK_S
        and sim_batch_async._job_head(
            config, job.job_id, sim_batch._run_subprocess, "status.json"
        )
        is None
    )


def _state_to_follow(config: sim_batch.BatchConfig, job: RecordedJob) -> str | None:
    """The state of a job that may still answer for its decks, ``None`` when
    they have to be submitted. Only evidence that the job cannot return them
    gives ``None``: an unreadable status is ``unknown``, not absence."""
    if job.entry["state"] in _NEVER_LAUNCHED:
        return None
    if job.reported and None not in job.inputs.values():
        return None  # older maps also say "collected" after a poll timeout
    status = sim_batch._read_status(config, job.job_id, sim_batch._run_subprocess)
    if status is None:
        gone = not sim_batch.job_exists(config, job.job_id)
        return None if gone or _never_started(config, job) else "unknown"
    state = str(status.get("state") or "unknown")
    if state == "interrupted":
        # The documented recovery of a Spot-reclaimed job, as for corners.
        sim_batch_observer.report_replaced_job(job.job_id)
        print(
            f"klt sim: notice: batch job {job.job_id} is still interrupted (Spot "
            f"reclaimed); submitting its unfinished decks again",
            file=sys.stderr,
        )
        return None
    if state == CANCELLED_STATE:
        return None
    if state in sim_batch.BATCH_TERMINAL_STATES and job.reported:
        return None
    return state


def plan(
    request: dict[str, Any],
    pending: list[dict[str, Any]],
    *,
    request_dir: str,
    outdir: str,
) -> tuple[list[RecordedJob], list[dict[str, Any]]]:
    """Split ``pending`` into the recorded jobs to collect, each limited to
    the decks it is collected for, and the decks to submit. The newest job
    that may still return a deck gets it. A job whose state cannot be
    established refuses the resume before anything is submitted."""
    found = [*_map_jobs(request, outdir), *_receipt_job(request, outdir)]
    jobs = {job.job_id: job for job in reversed(found)}
    if not jobs or sim_batch_observer.capacity_retry_report() is not None:
        return [], pending
    left = sim_decks_inputs.input_digests(pending, request_dir)
    follow: list[RecordedJob] = []
    config = None
    for job in sorted(jobs.values(), key=lambda j: j.launched_at, reverse=True):
        inputs = job.shared_with(left)
        if not inputs or sim_batch_observer.is_retired_job(job.job_id):
            continue
        try:
            config = config or _collect_config(request, pending)
            state = _state_to_follow(config, job)
            if state is not None:
                inputs = job.confirmed(config, left)
        except sim_batch.BatchError as exc:
            raise SimError(
                f"--resume: cannot tell whether batch job {job.job_id} may still "
                f"return {len(inputs)} of the unfinished deck(s), so nothing was "
                f"submitted: {exc}",
                code=exc.code,
            ) from exc
        if state is None or not inputs:
            continue
        print(
            f"klt sim: notice: --resume found {len(inputs)} unfinished deck(s) in "
            f"batch job {job.job_id} (state: {state}); collecting that job instead "
            "of submitting them again. To give up on a running job, --cancel it",
            file=sys.stderr,
        )
        follow.append(job.limited_to(inputs))
        for deck_id in inputs:
            del left[deck_id]
    return follow, [unit for unit in pending if unit["id"] in left]


def _collect_config(
    request: dict[str, Any], units: list[dict[str, Any]]
) -> sim_batch.BatchConfig:
    return sim_batch.resolve_batch_config(
        request,
        corner_count=1,
        timeout_s=sim_batch_plan.deck_serial_worst_s(units),
        check_runner=False,
    )


def prepare_job(
    request: dict[str, Any], job: RecordedJob, request_dir: str
) -> tuple[sim_batch.BatchConfig, dict[str, Any]]:
    """The config and worker request a recorded job is collected with."""
    sub = slice_request(request, job.ids)
    _files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
    return _collect_config(sub, worker[sim_decks.DECKS_FIELD]), worker


def follow_job(
    config: sim_batch.BatchConfig,
    manifest: DeckShardManifest | sim_batch._ShardManifest | None,
    job: RecordedJob,
    worker: dict[str, Any],
    outdir: str,
    policy: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """Wait for a recorded job and collect it, telling a batch set about it."""
    sim_batch_observer.notify_attached(
        config, job.job_id, allocated=job.entry.get("allocation_confirmed") is True
    )
    report, state = attach_shard(config, manifest, job.entry, worker, outdir, policy)
    report["environment"]["remote"].update(launch_facts(job.entry))
    return report, state


def collect_job(
    request: dict[str, Any], job: RecordedJob, *, request_dir: str, outdir: str
) -> dict[str, Any]:
    """The report of the one job that has every deck left to run."""
    try:
        config, worker = prepare_job(request, job, request_dir)
        report, state = follow_job(config, None, job, worker, outdir, request)
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if job.manifest is not None and is_settled(report, state):
        job.manifest.mark(job.entry["index"], "collected")
    return report


def _read_units(ids: list[str], local_dir: str) -> dict[str, Any]:
    """The collected report, limited to the decks it is collected for: a
    resume can leave out decks of the job that finished or changed since."""
    report = sim_decks_collect.read_deck_report(local_dir)
    kept = [unit for unit in report["units"] if unit.get("id") in ids]
    if len(kept) != len(report["units"]):
        report["units"] = kept
        report["status"] = "pass"  # recounted from the units that are left
        sim_decks_resume._recount(report)
    return report


def _partial_state(
    config: sim_batch.BatchConfig,
    manifest: DeckShardManifest | sim_batch._ShardManifest,
    entry: dict[str, Any],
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


def attach_shard(
    config: Any,
    manifest: DeckShardManifest | sim_batch._ShardManifest | None,
    entry: dict[str, Any],
    worker: dict[str, Any],
    outdir: str,
    policy: dict[str, Any] | None,
    *,
    collect_partial: bool = False,
) -> tuple[dict[str, Any], str]:
    """Collect one recorded shard; returns its report and its state
    (``collected`` / ``failed`` / the non-terminal state that was found).
    ``policy`` is the submitter's request, whose PDK policy grades the shard
    (issue #9399). A run's only job has no ``manifest``. A cancelled job is one
    failed shard, with ``batch_job_cancelled`` on its decks (issue #9906)."""
    job_id = str(entry["job_id"])
    if entry.get("state") == "failed" and (
        message := entry.get("runner_version_refusal")
    ):
        return held_back_report(worker, message, outdir), "failed"
    try:
        if collect_partial and manifest is not None:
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
            lost = failure_report(
                worker, code=SHARD_LOST_CODE, message=message, outdir=outdir
            )
            return lost, "failed"
        submitted = sim_batch._submitted_job_config(config, job_id)
        report = sim_decks_collect.collect(
            submitted,
            job_id,
            worker,
            outdir=outdir,
            read_report=partial(
                _read_units, [unit["id"] for unit in worker[sim_decks.DECKS_FIELD]]
            ),
            policy=policy,
            shard_map=manifest.path if manifest is not None else None,
        )
    except sim_batch.BatchError as exc:
        if exc.code != BATCH_JOB_CANCELLED_CODE:
            raise
        sim_decks._install_unit_trees(
            worker[sim_decks.DECKS_FIELD], outdir=outdir, source_root=None
        )
        report = failure_report(worker, code=exc.code, message=str(exc), outdir=outdir)
        report["environment"]["remote"]["state"] = "cancelled"
    settle_receipt(outdir, job_id, report)
    return report, ("collected" if report.get("status") == "pass" else "failed")
