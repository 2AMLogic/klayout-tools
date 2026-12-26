"""The records of the batch jobs a deck list has (issue #10669).

A split run records its jobs in the shard map, a single job in the
``batch-receipt.json`` that ``--submit-only`` already wrote
(:class:`JobReceipt`). A later run replaces those files, so the jobs they
named are first kept in ``batch-deck-jobs.json``: a deck edited and then
restored is still found in the job that was submitted with it.

Each record holds a digest of every deck the job runs
(:func:`sim_decks_inputs.input_digests`), also of the decks the run no longer
collects from it. :func:`recorded_jobs` reads all three files. One that exists
and cannot be read refuses the resume, because its jobs may be running.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from . import (
    sim_batch,
    sim_batch_receipt,
    sim_batch_shard_map,
    sim_batch_shards,
    sim_decks,
    sim_decks_inputs,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_launch_record import RECEIPT_UNWRITABLE_CODE
from .sim_decks_shard_map import SLICES_KEY, DeckShardManifest, units_digest
from .sim_errors import SimError

#: Key of a map entry or receipt holding deck id -> digest of its inputs.
DECK_INPUTS_KEY = "deck_inputs"
#: The jobs a newer shard map or receipt may no longer name.
EARLIER_JOBS_FILENAME = "batch-deck-jobs.json"
#: Followed jobs are collected in parallel, and each one rewrites that file.
_earlier_lock = threading.Lock()


@dataclass(frozen=True)
class RecordedJob:
    """A job an earlier run recorded. ``entry`` has a shard map entry's shape
    whichever file it came from; ``inputs`` maps every deck the job runs to its
    digest, ``None`` in a file from before issue #10669. ``only`` names the
    decks it is collected for, when that is not all of them."""

    entry: dict[str, Any]
    inputs: dict[str, str | None]
    reported: bool
    manifest: DeckShardManifest | None = None
    only: tuple[str, ...] | None = None

    @property
    def job_id(self) -> str:
        return self.entry["job_id"]

    @property
    def ids(self) -> list[str]:
        return list(self.inputs if self.only is None else self.only)

    @property
    def launched_at(self) -> str:
        entry = self.entry
        return entry.get("launched_at") or entry.get("launch_started_at") or ""

    def shared_with(self, left: dict[str, str]) -> dict[str, str]:
        """The decks of ``left`` this job runs as they are now. A deck without
        a recorded digest counts until :meth:`identified`."""
        ran = self.inputs
        return {i: d for i, d in left.items() if i in ran and ran[i] in (None, d)}

    def identified(self, config: Any, left: dict[str, str]) -> RecordedJob:
        """This job with the digests its record lacks taken from the inputs it
        uploaded: a deck may have been edited since."""
        if None not in self.inputs.values():
            return self
        ran = sim_decks_inputs.submitted_digests(config, self.job_id, left)
        return replace(self, inputs={i: ran[i] for i in self.inputs if i in ran})

    def limited_to(self, ids: list[str]) -> RecordedJob:
        """This job, collected for ``ids`` alone."""
        entry = {
            **self.entry,
            "units_sha256": units_digest(ids),
            DECK_INPUTS_KEY: self.inputs,
        }
        # A followed job is not settled. Older maps also say "collected" after
        # a poll timeout, and that must not carry over into the new record.
        if entry["state"] == "collected":
            entry.update(state="launched", collected_at=None)
        return replace(self, entry=entry, only=tuple(ids), reported=False)


def publish_before_launch(path: str, document: dict[str, Any]) -> None:
    """Put the record of a job on disk before its paid launch, or refuse:
    without one a later ``--resume`` launches a second job."""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        sim_batch_shard_map._publish_batch_json(path, document)
    except OSError as exc:
        raise sim_batch.BatchError(
            f"batch job not launched: its record {path} cannot be written ({exc}), "
            "and without one a later --resume would launch a second job for the "
            "same decks",
            code=RECEIPT_UNWRITABLE_CODE,
        ) from exc


def mark_shard(
    manifest: sim_batch._ShardManifest | DeckShardManifest, index: int, phase: str
) -> None:
    """``manifest.mark``, refusing a launch the map cannot record."""
    manifest.mark(index, phase)
    if phase == "launching":
        try:
            with manifest._lock:
                document = sim_batch_shard_map.map_document(manifest)
                publish_before_launch(manifest.path, document)
        except sim_batch.BatchError:
            manifest.mark(index, "launch_skipped")  # no launch to wait for
            raise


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
        keep_records(request, outdir)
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
        """Record a launch phase, as :meth:`_ShardManifest.mark` does. The
        record of ``launching`` has to be written for the launch to happen."""
        updated = sim_batch_shard_map.advance_entry(self._entry, phase)
        if updated is None:
            return
        self._entry = updated
        fields = ("launch_started_at", "launched_at", "allocation_confirmed")
        launch = {key: value for key, value in updated.items() if key in fields}
        document = {**self._document, **launch, "launch_state": updated["state"]}
        if updated["state"] == "launching":
            publish_before_launch(self.path, document)
        else:
            sim_batch._write_batch_receipt(self.path, document)


def settle_receipt(outdir: str, job_id: str, report: dict[str, Any]) -> None:
    """Record the terminal state ``report`` was collected in, in the receipt
    under ``outdir`` when it is this job's, and among the earlier jobs: a later
    ``--resume`` then submits the decks that failed instead of collecting the
    same failure again."""
    state = (report["environment"].get("remote") or {}).get("state")
    if state not in sim_batch.BATCH_TERMINAL_STATES:
        return
    receipt = sim_batch_receipt._read_receipt(outdir)
    if receipt is not None and receipt.get("job_id") == job_id:
        sim_batch._write_batch_receipt(
            os.path.join(outdir, sim_batch.BATCH_RECEIPT_FILENAME),
            {
                **receipt,
                "state": state,
                "completed_at": datetime.now(timezone.utc).isoformat(),
            },
        )
    path = os.path.join(outdir, EARLIER_JOBS_FILENAME)
    with _earlier_lock:
        if not os.path.isfile(path):
            return
        try:
            jobs, abandoned = _earlier_jobs(outdir)
        except SimError:
            return  # the next --resume refuses it; this report is paid for
        jobs = [
            replace(job, reported=True) if job.job_id == job_id else job for job in jobs
        ]
        sim_batch._write_batch_receipt(path, _earlier_document(jobs, abandoned))


def _unreadable(what: str, path: str, reason: object) -> SimError:
    return SimError(
        f"--resume: {what} {path} is unreadable ({reason}), and the jobs it "
        "records may still be running. Restore it, or drop --resume to submit "
        "every deck again",
        code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
    )


def _map_jobs(request: dict[str, Any], outdir: str) -> list[RecordedJob]:
    """The jobs of the shard map under ``outdir``."""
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
        raise _unreadable("shard map", path, e) from e


def _receipt_job(request: dict[str, Any], outdir: str) -> list[RecordedJob]:
    """The job of the submit receipt under ``outdir``, if it ran decks."""
    path = os.path.join(outdir, sim_batch.BATCH_RECEIPT_FILENAME)
    if not os.path.lexists(path):
        return []
    receipt = sim_batch_receipt._read_receipt_file(path)
    if receipt is None:
        raise _unreadable("submit receipt", path, "not a JSON object")
    if not isinstance(receipt.get("job_id"), str):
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


def _earlier_jobs(outdir: str) -> tuple[list[RecordedJob], list[str]]:
    """The kept jobs under ``outdir``, and the ids of those given up on."""
    path = os.path.join(outdir, EARLIER_JOBS_FILENAME)
    if not os.path.lexists(path):
        return [], []
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        jobs = [
            RecordedJob(
                {**row["entry"], "job_id": str(row["entry"]["job_id"])},
                dict(row[DECK_INPUTS_KEY]),
                bool(row["reported"]),
            )
            for row in document["jobs"]
        ]
        return jobs, [str(job_id) for job_id in document["abandoned"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise _unreadable("job record", path, e) from e


def _earlier_document(jobs: list[RecordedJob], abandoned: list[str]) -> dict[str, Any]:
    return {
        "jobs": [
            {
                "entry": job.entry,
                DECK_INPUTS_KEY: job.inputs,
                "reported": job.reported,
            }
            for job in jobs
        ],
        "abandoned": abandoned,
    }


def recorded_jobs(request: dict[str, Any], outdir: str) -> dict[str, RecordedJob]:
    """Every job recorded under ``outdir`` that was not given up on, by id.
    The shard map overrides the receipt, which overrides the kept record."""
    earlier, abandoned = _earlier_jobs(outdir)
    found = [*earlier, *_receipt_job(request, outdir), *_map_jobs(request, outdir)]
    return {job.job_id: job for job in found if job.job_id not in abandoned}


def keep_records(request: dict[str, Any], outdir: str) -> None:
    """Keep the recorded jobs before a new map or receipt replaces the file
    that names them. Raises before anything is launched when it cannot."""
    try:
        jobs = recorded_jobs(request, outdir)
        _kept, abandoned = _earlier_jobs(outdir)
    except SimError as exc:
        # Only a run without --resume gets here: a resume refused already.
        print_diagnostic(f"klt sim: warning: not keeping earlier jobs: {exc}")
        _set_aside_unreadable(outdir)
        return
    if jobs:
        _publish_earlier(outdir, list(jobs.values()), abandoned)


def _set_aside_unreadable(outdir: str) -> None:
    """Rename a kept record that cannot be read, which would otherwise refuse
    every later ``--resume``."""
    try:
        _earlier_jobs(outdir)
    except SimError:
        path = os.path.join(outdir, EARLIER_JOBS_FILENAME)
        with contextlib.suppress(OSError):
            os.replace(path, f"{path}.unreadable")


def abandon(request: dict[str, Any], outdir: str, job_id: str) -> None:
    """Never consult ``job_id`` again: a replacement takes over its decks."""
    jobs = recorded_jobs(request, outdir)
    _kept, abandoned = _earlier_jobs(outdir)
    jobs.pop(job_id, None)
    _publish_earlier(outdir, list(jobs.values()), [*abandoned, job_id])


def _publish_earlier(
    outdir: str, jobs: list[RecordedJob], abandoned: list[str]
) -> None:
    try:
        publish_before_launch(
            os.path.join(outdir, EARLIER_JOBS_FILENAME),
            _earlier_document(jobs, abandoned),
        )
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
