"""Client observations across the dispatch rounds of one sharded simulation."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import (
    sim_batch,
    sim_batch_instance_refresh,
    sim_batch_resume_receipt,
    sim_batch_run_jobs,
    sim_batch_shard_map,
    sim_batch_shards,
)
from .sim_batch_instance_records import FIELD
from .sim_batch_instance_time import attach_remote, with_run_total
from .sim_batch_resume import NEVER_RAN_CODES
from .sim_errors import SimError

_FILENAME = "batch-run-history.json"
#: Marks a completion record's stored history whose invocation still dispatches:
#: it is a new round of that run, not a re-report of it (issue #10610).
REDISPATCH = "redispatch"


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _utc(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(UTC).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        pass
    return None


def _entries(document: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = document.get(key)
    if not isinstance(rows, list):
        return []
    return [
        row
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("job_id"), str)
    ]


def _usable(data: dict[str, Any]) -> bool:
    """Whether ``data`` names a run's observations well enough to carry them
    into a later round."""
    if type(data.get("observed_rounds")) is not int or data["observed_rounds"] < 1:
        return False
    if not isinstance(data.get("jobs"), list) or not isinstance(
        data.get("from_start"), bool
    ):
        return False
    return not data["from_start"] or type(data.get("declared_hosts")) is int


def _previous(path: Path, fingerprint: str, digest: str) -> dict[str, Any]:
    data = _read(path)
    if (data.get("fingerprint"), data.get("request_sha256")) != (fingerprint, digest):
        return {}
    # `--resume` only reuses a history that is still open.
    if data.get("schema_version") != 1 or data.get("closed") is not False:
        return {}
    return data if _usable(data) else {}


def _carried(record: Any) -> dict[str, Any]:
    """The observations a completion record stored (``RunHistory.carried``):
    ``{}`` when it stored none -- a record predating that (issue #9356) or
    one whose fields cannot be read -- so the record is reused as before."""
    return record if isinstance(record, dict) and _usable(record) else {}


def discard(
    artifacts_dir: str, record_path: str, *, keep_history: bool = False
) -> None:
    """Remove the completion record a fresh run supersedes, then the history
    that went with it, so that a later ``--resume`` cannot list an earlier
    run's jobs (issue #12137). ``keep_history`` leaves the history of another
    request whose jobs are still to be collected from here (issue #12613)."""
    history_path = os.path.join(artifacts_dir, _FILENAME)
    superseded = [("completion record", record_path), ("run history", history_path)]
    for kind, path in superseded[:1] if keep_history else superseded:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            raise SimError(f"cannot remove batch {kind} {path}: {exc}") from exc


def _map(root: Path, fingerprint: str, request: dict[str, Any]) -> list[dict[str, Any]]:
    data = _read(root / sim_batch.BATCH_SHARDS_FILENAME)
    if data.get("fingerprint") != fingerprint or sim_batch_shards.shard_map_mismatch(
        data, request
    ):
        return []
    return _entries(data, "shards")


@dataclass
class RunHistory:
    root: Path
    fingerprint: str
    request: dict[str, Any]
    digest: str
    declared_hosts: int | None
    from_start: bool
    rounds: int
    jobs: dict[str, dict[str, Any]]
    stale_ids: set[str]
    resume: bool
    #: A ``--resume`` of one ordinary job with no earlier observations: nothing
    #: is written or reported unless it has something to say (issue #12137).
    quiet: bool = False
    #: ``--refresh-instance-time`` (issue #12613): read every job's ledger again.
    #: Set from the caller's flag, never from anything a file says.
    refresh: sim_batch_instance_refresh.Refresh | None = None
    #: The saved total was complete: it already counted every job of the run.
    counted: bool = False
    #: The saved report counted a job that nothing names any more.
    lost: bool = False
    #: Jobs whose ledger the refresh could not read.
    unread: int = 0

    def observe(self, job_id: str, launch: Any, *, launched: bool = False) -> None:
        job = self.jobs.setdefault(job_id, {"job_id": job_id})
        stamp = _utc(launch)
        if stamp is not None:
            job["launched_at"] = min(stamp, job.get("launched_at", stamp))
        if launched or stamp is not None:
            job["launched"] = True

    def observe_terminal(self, job_id: str, state: Any, timestamp: Any) -> None:
        stamp = _utc(timestamp)
        if stamp is None or state not in sim_batch.BATCH_TERMINAL_STATES:
            return
        # Re-reading "done" on a later day is the same observation. A failed
        # job that subsequently finishes has reached a different terminal state.
        states = self.jobs[job_id].setdefault("terminal_states", {})
        states[state] = min(stamp, states.get(state, stamp))

    def observe_map(self, entries: list[dict[str, Any]]) -> None:
        for row in entries:
            job_id = row["job_id"]
            if job_id in self.stale_ids:
                continue
            self.observe(
                job_id,
                row.get("launched_at"),
                launched=row.get("state") in ("launched", "collected"),
            )
            if Path(job_id).name == job_id:
                receipt = _read(self.root / f"batch-receipt-{job_id}.json")
                if (receipt.get("job_id"), receipt.get("request_sha256")) == (
                    job_id,
                    self.digest,
                ):
                    self.observe_receipt(receipt)

    def observe_probed(self, entries: list[dict[str, Any]], probed: Any) -> None:
        """Observe the terminal states this resume's harvest read from
        ``status.json`` and left in the map (issue #12613). Of a failed job it
        collects nothing, so the run has no other evidence that it ended."""
        now = datetime.now(UTC).isoformat()
        for row in entries if isinstance(probed, dict) else []:
            self.observe_terminal(row["job_id"], probed.get(row["job_id"]), now)

    def observe_receipt(self, receipt: dict[str, Any]) -> None:
        job_id = receipt["job_id"]
        self.observe(job_id, receipt.get("launched_at"))
        self.observe_terminal(job_id, receipt.get("state"), receipt.get("completed_at"))

    def observe_prior(self, rows: list[dict[str, Any]]) -> None:
        """Carry an earlier round's job rows into this one."""
        for row in rows:
            job_id = row["job_id"]
            self.observe(
                job_id, row.get("launched_at"), launched=row.get("launched") is True
            )
            states = row.get("terminal_states")
            if isinstance(states, dict):
                for state, stamp in states.items():
                    self.observe_terminal(job_id, state, stamp)
            if isinstance(row.get(sim_batch_run_jobs.RECORD), dict):
                self.jobs[job_id][sim_batch_run_jobs.RECORD] = row[
                    sim_batch_run_jobs.RECORD
                ]
            if FIELD in row:
                self.jobs[job_id][FIELD] = row[FIELD]

    def observe_environment(self, remote: dict[str, Any]) -> None:
        """Observe, and retain the record of, each job ``remote`` describes."""
        if "fleet" in remote:
            rows = _entries(remote, "fleet")
        elif isinstance(remote.get("job_id"), str):
            rows = [remote]
        else:
            rows = []
        receipt = _read(self.root / sim_batch.BATCH_RECEIPT_FILENAME)
        for row in rows:
            self.observe(row["job_id"], row.get("client_launched_at"))
            # Following an unsharded receipt can change the job grouping.
            if receipt.get("job_id") == row[
                "job_id"
            ] and sim_batch_resume_receipt.runs_units_of(receipt, self.request):
                self.observe_receipt(receipt)
            self.observe_terminal(
                row["job_id"], row.get("state"), row.get("client_status_terminal_at")
            )
            sim_batch_run_jobs.retain(self.jobs[row["job_id"]], row)

    def write(self, *, closed: bool) -> None:
        sim_batch._write_batch_receipt(
            str(self.root / _FILENAME),
            {
                "schema_version": 1,
                "fingerprint": self.fingerprint,
                "request_sha256": self.digest,
                "declared_hosts": self.declared_hosts,
                "observed_rounds": self.rounds,
                "from_start": self.from_start,
                "closed": closed,
                "jobs": list(self.jobs.values()),
            },
        )

    def carried(self) -> dict[str, Any] | None:
        """This run's observations as its completion record stores them
        (issue #9356): what :meth:`write` says about the run rather than the
        file, for a ``--resume`` that re-reports the record to carry forward."""
        if self.quiet:
            return None
        return {
            "declared_hosts": self.declared_hosts,
            "observed_rounds": self.rounds,
            "from_start": self.from_start,
            "jobs": list(self.jobs.values()),
        }


def begin(
    artifacts_dir: str,
    fingerprint: sim_batch_shards.ShardFingerprint | None,
    request: dict[str, Any],
    hosts: int,
    resume: bool,
    reused: bool,
    attach: str | None,
    record: dict[str, Any] | None = None,
    refresh: sim_batch_instance_refresh.Refresh | None = None,
) -> RunHistory | None:
    """Open the run's history for one invocation. ``record`` is the completion
    record's stored observations when this invocation reads that record (issue
    #9356), so they carry forward -- from the history file when it is still
    open, else from the record. A re-report (nothing harvested or dispatched)
    is no round; one marked :data:`REDISPATCH` is the next round."""
    batch = request.get("batch")
    split = isinstance(batch, dict) and (
        batch.get("max_units_per_job") or batch.get("job_ceiling_check") == "split"
    )
    if attach is not None or (hosts == 1 and not (resume or split)):
        return None
    fingerprint = sim_batch_shards.resolve_fingerprint(fingerprint)
    if fingerprint is None:
        return None
    root = Path(artifacts_dir)
    digest = sim_batch_shards.receipt_request_sha256(request)
    prior = _previous(root / _FILENAME, fingerprint, digest) if resume else {}
    if not prior and record is not None:
        prior = _carried(record)
    entries = _map(root, fingerprint, request)
    quiet = hosts == 1 and not (split or prior or (resume and entries))
    if quiet and not resume:
        return None
    # A record is an earlier round even when it left no observations to carry.
    legacy = resume and bool(entries or reused or record is not None)
    replay = record is not None and not record.get(REDISPATCH)
    history = RunHistory(
        root,
        fingerprint,
        request,
        digest,
        prior.get("declared_hosts", None if legacy else hosts),
        prior.get("from_start", not legacy),
        prior["observed_rounds"]
        if replay and prior
        else prior.get("observed_rounds", 0) + 1,
        {},
        set() if resume else {row["job_id"] for row in entries},
        resume,
        quiet,
        refresh,
    )
    history.observe_prior(_entries(prior, "jobs"))
    if resume:
        history.observe_map(entries)
        probed = _read(root / sim_batch.BATCH_SHARDS_FILENAME).get(
            sim_batch_shard_map.PROBED_KEY
        )
        history.observe_probed(entries, probed)
    if not quiet:
        history.write(closed=False)
    return history


def _with_run_time(
    history: RunHistory,
    environment: dict[str, Any] | None,
    followed: Any,
    jobs: list[dict[str, Any]],
    unattributed: int,
) -> dict[str, Any] | None:
    """``environment`` with the run's instance time summed over every job of
    the run on a ``--resume`` (issue #12524). Any other invocation followed
    all of them itself."""
    if not history.resume:
        return environment
    return with_run_total(
        environment,
        followed,
        jobs,
        from_start=history.from_start or history.counted,
        unattributed=unattributed,
        lost=history.lost,
    )


def begin_submit(
    manifest: sim_batch._ShardManifest,
    request: dict[str, Any],
    hosts: int,
    record_path: str,
) -> None:
    """Open the history of a split ``--submit-only`` in place of the finished
    run's it supersedes, so the ``--resume`` that collects its jobs knows the
    run from its first launch (issue #12613). A retry of the submit, from the
    map it left, is another round of the same run."""
    artifacts_dir = os.path.dirname(manifest.path)
    history = begin(
        artifacts_dir,
        manifest._fingerprint,
        request,
        hosts,
        bool(manifest.prior),
        False,
        None,
    )
    discard(artifacts_dir, record_path)
    if history is not None:
        history.write(closed=False)


def finish(
    history: RunHistory | None,
    environment: dict[str, Any] | None,
    corners: list[dict[str, Any]],
    total: int,
) -> dict[str, Any] | None:
    remote = environment or {}
    replaced_launch = remote.pop(sim_batch_resume_receipt.REPLACED_RECEIPT_LAUNCH, None)
    if history is None:
        return environment
    if history.refresh is None:
        # Issue #12524: read before a job's block is retained, so its history
        # record, the run's job list and a later replay all carry the reading.
        followed = attach_remote(environment, history.request, "batch")
        return _finish(history, environment, corners, total, followed, replaced_launch)
    followed = sim_batch_instance_refresh.read_again(history, remote, corners)
    reported = _finish(history, environment, corners, total, followed, replaced_launch)
    sim_batch_instance_refresh.save(history, reported)
    return reported


def _finish(
    history: RunHistory,
    environment: dict[str, Any] | None,
    corners: list[dict[str, Any]],
    total: int,
    followed: Any,
    replaced_launch: tuple[str, Any] | None,
) -> dict[str, Any] | None:
    remote = environment or {}
    if replaced_launch is not None:
        history.observe(*replaced_launch)
    history.observe_map(_map(history.root, history.fingerprint, history.request))
    ordinary = history.declared_hosts == 1 and not (history.quiet or history.jobs)
    if ordinary and "fleet" not in remote:
        # An opt-in split policy can still submit one ordinary, unsharded job.
        history.write(closed=True)
        run_jobs = sim_batch_run_jobs.listing(history.jobs, corners)
        return _with_run_time(history, environment, followed, *run_jobs)
    history.observe_environment(remote)
    jobs_listed, unattributed = sim_batch_run_jobs.listing(history.jobs, corners)
    environment = _with_run_time(
        history, environment, followed, jobs_listed, unattributed
    )
    completed = sum(
        not any(diag["code"] in NEVER_RAN_CODES for diag in corner["diagnostics"])
        for corner in corners
    )
    complete = completed == total
    if history.quiet:
        # Restored units that name another job are listed like any others.
        if not sim_batch_run_jobs.names_unobserved_job(corners, remote):
            # Keep the record for the `--resume` an unfinished run invites.
            if not complete:
                history.write(closed=False)
            return environment
        history.quiet = False
    history.write(closed=complete)
    listed: dict[str, Any] = {}
    if history.resume:
        listed.update(jobs=jobs_listed, unattributed_units=unattributed)
    jobs = history.jobs.values()
    launches = sum(job.get("launched") is True for job in jobs)
    return {
        **(environment or {}),
        "run": {
            "declared_hosts": history.declared_hosts,
            "rounds": history.rounds if history.from_start else None,
            "observed_rounds": history.rounds,
            "history_coverage": "from_start" if history.from_start else "partial",
            "observed_launched_jobs": launches
            if launches or history.from_start
            else None,
            "first_launch": min(
                (job["launched_at"] for job in jobs if "launched_at" in job),
                default=None,
            ),
            "last_terminal": max(
                (
                    stamp
                    for job in jobs
                    for stamp in job.get("terminal_states", {}).values()
                ),
                default=None,
            ),
            "completed_units": completed,
            "total_units": total,
            "complete": complete,
            **listed,
        },
    }
