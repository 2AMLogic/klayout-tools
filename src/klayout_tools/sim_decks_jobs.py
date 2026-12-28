"""Deck job records for resume (#10669). The shard map and single-job receipt
record the job location and every submitted deck's digest. Before replacing
them, keep their jobs in batch-deck-jobs.json so a restored deck can still
find its job. An unreadable record refuses resume before any submission."""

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
from .sim_batch_launch_record import (
    OUTCOME_UNKNOWN,
    RECEIPT_UNWRITABLE_CODE,
    shard_launch_unconfirmed,
)
from .sim_batch_refusal import BatchLaunchUnknown
from .sim_decks_shard_map import (
    SLICES_KEY,
    DeckShardManifest,
    job_location,
    units_digest,
)
from .sim_errors import SimError
from .sim_report_destination import protect_recovery_files

#: Key of a map entry or receipt holding deck id -> digest of its inputs.
DECK_INPUTS_KEY = "deck_inputs"
#: The jobs a newer shard map or receipt may no longer name.
EARLIER_JOBS_FILENAME = "batch-deck-jobs.json"
#: Key of a map entry or receipt holding :func:`location`.
LOCATION_KEY = "location"
_LAUNCH_FIELDS = (
    "launch_started_at",
    "launched_at",
    "allocation_confirmed",
    OUTCOME_UNKNOWN,
)
_LOCATION_FIELDS = ("jobs_prefix", "region", "profile", "bucket_sha256")
#: ``error.code`` of a report that would replace a file job ids are kept in.
REPORT_OUT_COLLISION_CODE = "batch_shard_manifest_report_out"
#: ``error.code`` of a deck directory that would occupy such a file.
DECK_DIRECTORY_COLLISION_CODE = "batch_deck_directory_collision"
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

    @property
    def unconfirmed(self) -> bool:
        """A paid timeout stays unresolved even after the ordinary startup grace."""
        return (
            not self.reported
            and shard_launch_unconfirmed(self.entry)
            and self.entry.get("allocation_confirmed") is not True
        )

    def shared_with(self, left: dict[str, str]) -> dict[str, str]:
        """Find matching decks. A timed-out job holds its decks even if edited."""
        ran = self.inputs
        matches = {i: d for i, d in left.items() if i in ran and ran[i] in (None, d)}
        if self.unconfirmed and (
            changed := (ran.keys() & left.keys()) - matches.keys()
        ):
            error = BatchLaunchUnknown(
                self.job_id,
                f"The inputs of deck(s) {', '.join(sorted(changed))} changed "
                "since their paid launch, so no replacement was launched",
            )
            error.deck_ids = tuple(ran)
            raise SimError(str(error), code=error.code) from error
        return matches

    def identified(
        self, config: Any, left: dict[str, str], *, ended: bool
    ) -> RecordedJob:
        """This job with its verified location, and the digests its record
        lacks taken from the inputs it uploaded: a deck may have been edited
        since. Inputs that cannot tell hold the decks of a job that has not
        ``ended``; one that has ended returns none of them."""
        job = replace(self, entry={**self.entry, LOCATION_KEY: job_location(config)})
        if None not in job.inputs.values():
            return job
        ran = sim_decks_inputs.submitted_digests(config, job.job_id, left)
        if ran is None:
            if not ended:
                raise sim_batch.BatchError(
                    "its uploaded inputs are incomplete, so nothing shows which "
                    "files it is running",
                    code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
                )
            ran = {}
        return replace(job, inputs={i: ran[i] for i in job.inputs if i in ran})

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


def job_fields(config: Any, deck_inputs: dict[str, str]) -> dict[str, Any]:
    """What a map entry or receipt records about the job it is submitting."""
    return {DECK_INPUTS_KEY: deck_inputs, LOCATION_KEY: job_location(config)}


def _recorded_location(record: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    """The location of ``entry``'s job. An older record states only some of it,
    at the top of the file."""
    recorded = entry.get(LOCATION_KEY)
    if recorded is None:
        recorded = {key: record[key] for key in _LOCATION_FIELDS if key in record}
    return dict(recorded)


def verify_location(config: Any, job: RecordedJob) -> None:
    """Refuse unless ``config`` looks for ``job`` where it was submitted. Only
    there does a missing object mean that the job is gone. A record that does
    not state the whole location needs the job to be found."""
    recorded = job.entry.get(LOCATION_KEY) or {}
    resolved = job_location(config)
    differ = sorted(k for k, v in recorded.items() if resolved.get(k) != v)
    complete = "jobs_prefix" in recorded and "bucket_sha256" in recorded
    if not differ and (complete or sim_batch.job_exists(config, job.job_id)):
        return
    reason = (
        f"the batch {', '.join(differ)} differ(s) from where it was submitted"
        if differ
        else "it is not found at the configured location, and its record does "
        "not say where it was submitted"
    )
    raise sim_batch.BatchError(reason, code=sim_batch.BATCH_SHARD_MANIFEST_CODE)


def refuse_record_collisions(
    outdir: str,
    units: list[dict[str, Any]],
    report_out: str | None,
) -> None:
    """Protect the job IDs future resumes need before any work starts."""
    names = (
        sim_batch.BATCH_RECEIPT_FILENAME,
        EARLIER_JOBS_FILENAME,
        sim_batch.BATCH_SHARDS_FILENAME,
    )
    paths = [os.path.join(outdir, name) for name in names]
    protect_recovery_files(*paths)
    records = {os.path.realpath(path): os.path.basename(path) for path in paths}
    if report_out and (name := records.get(os.path.realpath(report_out))):
        raise SimError(
            f"--report-out '{report_out}' is {name}, which records the batch jobs "
            "of this output directory. Pass another --report-out path",
            code=REPORT_OUT_COLLISION_CODE,
        )
    for unit in units:
        directory = os.path.join(outdir, unit["id"])
        if name := records.get(os.path.realpath(directory)):
            raise SimError(
                f"Deck '{unit['id']}' needs the directory '{directory}', which "
                f"conflicts with the job record {name}. Rename the deck",
                code=DECK_DIRECTORY_COLLISION_CODE,
            )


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
            **job_fields(config, deck_inputs),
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
        launch = {key: updated[key] for key in _LAUNCH_FIELDS if key in updated}
        document = {**self._document, **launch, "launch_state": updated["state"]}
        if phase == "launching":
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
        if receipt.get(OUTCOME_UNKNOWN):
            receipt.update(launch_state="launched", launch_outcome_unknown=None)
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


def _map_jobs(outdir: str) -> list[RecordedJob]:
    """The jobs of the shard map under ``outdir``."""
    path = os.path.join(outdir, sim_batch.BATCH_SHARDS_FILENAME)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
        if document.get("mode") != sim_decks.DECK_MODE:
            return []
        slices = document[SLICES_KEY]
        manifest = DeckShardManifest.from_document(path, document)
        jobs = []
        for entry in document["shards"]:
            recorded = entry.get(DECK_INPUTS_KEY)
            if recorded is None:
                recorded = dict.fromkeys(slices[entry["index"]])
            jobs.append(
                RecordedJob(
                    {
                        **entry,
                        "job_id": str(entry["job_id"]),
                        LOCATION_KEY: _recorded_location(document, entry),
                    },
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
        # request_sha256 changes with client waits: `identified` reads the job.
        if {"netlist_sha256", "units_sha256"} & receipt.keys():
            return []  # a corner sweep's receipt
        recorded = dict.fromkeys(d["id"] for d in request[sim_decks.DECKS_FIELD])
    entry: dict[str, Any] = {
        **sim_batch_shard_map.pending_entry(
            0, receipt["job_id"], units_digest(list(recorded))
        ),
        "state": receipt.get("launch_state", "launched"),
        **{key: receipt[key] for key in _LAUNCH_FIELDS if key in receipt},
        LOCATION_KEY: _recorded_location(receipt, receipt),
    }
    reported = receipt.get("state") in sim_batch.BATCH_TERMINAL_STATES
    return [RecordedJob(entry, recorded, reported)]


def _report_job(outdir: str) -> list[RecordedJob]:
    """The job the deck report under ``outdir`` names as possibly still running:
    the only record of a blocking single-job run from before issue #10669. Its
    location and inputs are verified before it is followed."""
    path = os.path.join(outdir, sim_batch.BATCH_REPORT_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            report = json.load(handle)
        remote = report["environment"]["remote"]
        if (
            report["mode"] != sim_decks.DECK_MODE
            or remote["provider"] != "aws-batch-fleet"
            or remote.get("state") in sim_batch.BATCH_TERMINAL_STATES
            or not isinstance(remote["job_id"], str)
        ):
            return []
        ids = [str(unit["id"]) for unit in report["units"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return []  # not a report of a deck job
    entry = {
        **sim_batch_shard_map.pending_entry(0, remote["job_id"], units_digest(ids)),
        "state": "launched",
    }
    return [RecordedJob(entry, dict.fromkeys(ids), False)]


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
    The shard map overrides the receipt, which overrides the kept record, which
    overrides what a report says."""
    earlier, abandoned = _earlier_jobs(outdir)
    found = [
        *_report_job(outdir),
        *earlier,
        *_receipt_job(request, outdir),
        *_map_jobs(outdir),
    ]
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


def keep_reported_job(request: dict[str, Any], outdir: str) -> None:
    """Keep a legacy job ID before collection can replace its only report."""
    if _report_job(outdir):
        keep_records(request, outdir)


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
