"""Runtime pieces of ``klt sim --batch-set``: the incremental manifest, the
per-member shard tracker and the worker-thread scheduler (split out of
:mod:`klayout_tools.sim_set` to keep that module under the file-size ceiling;
issues #3520, #5014, #5324, #5849)."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from .sim_batch_failure import BATCH_JOB_FAILED_CODE

#: Report written in each member's assigned directory once collection succeeds.
REPORT_FILENAME = "report.json"

#: Schema version of the manifest file.
MANIFEST_SCHEMA_VERSION = 1

#: Issue #5324: a member whose job was accepted but never left ``pending``
#: within the ``capacity_wait_s`` budget is reported, not waited on forever.
NOT_LAUNCHED_CODE = "not_launched"

#: Issue #5324: a member still unfinished when the client was interrupted.
SET_INTERRUPTED_CODE = "set_interrupted"


def _pending_job_advice(job_id: str) -> str:
    """Recovery text for a job that never launched (issue #8359). A queued
    job has no instance, so the fleet's cancel verb refuses it and the client
    cannot withdraw it; name the status read and the attach forms instead."""
    return (
        f"check it with klt sim --job-status {job_id}; re-attach it with "
        f"--attach {job_id}, or --attach <batch-shards.json> for a sharded run"
    )


class _Manifest:
    """Thread-safe, atomically rewritten ``set-manifest.json``."""

    def __init__(self, path: str, paths: list[str], dirs: list[str]) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._frozen: set[int] = set()
        self._entries: list[dict[str, Any]] = [
            {
                "index": i,
                "request": request,
                "dir": dirs[i],
                "status": "pending",
                "job_id": None,
                "job_ids": [],
                "attempts": 0,
            }
            for i, request in enumerate(paths)
        ]
        self._flush()

    def update(self, index: int, **fields: Any) -> None:
        with self._lock:
            if index in self._frozen:
                return  # abandoned member: its final entry is already written
            self._entries[index].update(fields)
            self._flush()

    def finalize(
        self, index: int, *, extra_job_ids: Iterable[str] = (), **fields: Any
    ) -> dict[str, Any]:
        """Freeze a member and return the recorded state at that instant.
        ``extra_job_ids`` -- ids seen elsewhere (the shard tracker) but not
        yet recorded -- are appended before the freeze (issue #8567).
        Issue #8585: the scalar ``job_id`` is then derived from the final id
        list, as ``_unfinished_entry`` does for the envelope -- ``_record_job``
        writes the list and the scalar in two flushed steps, so a freeze
        between them would otherwise keep a scalar that contradicts
        ``job_ids``."""
        with self._lock:
            entry = self._entries[index]
            entry.update(fields)
            ids = entry["job_ids"]
            added = [job_id for job_id in extra_job_ids if job_id not in ids]
            ids.extend(added)
            entry["job_id"] = ids[0] if len(ids) == 1 else None
            self._frozen.add(index)
            self._flush()
            return dict(entry)

    def job_ids(self, index: int) -> list[str]:
        with self._lock:
            return list(self._entries[index]["job_ids"])

    def append_job(self, index: int, job_id: str) -> list[str]:
        with self._lock:
            if index in self._frozen:
                return list(self._entries[index]["job_ids"])
            ids = self._entries[index]["job_ids"]
            if job_id not in ids:
                ids.append(job_id)
            self._flush()
            return list(ids)

    def _flush(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = f"{self.path}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "schema_version": MANIFEST_SCHEMA_VERSION,
                    "requests": self._entries,
                },
                handle,
                indent=2,
            )
            handle.write("\n")
        os.replace(tmp, self.path)


def _record_job(manifest: _Manifest | None, index: int) -> Callable[[str], None]:
    """Issue #4971: write each job id into the manifest the moment it exists,
    so a client killed mid-poll leaves the request -> job id mapping on disk."""

    def _on_job(job_id: str) -> None:
        if manifest is None:
            return
        ids = manifest.append_job(index, job_id)
        manifest.update(
            index, status="running", job_id=ids[0] if len(ids) == 1 else None
        )

    return _on_job


class _ShardTracker:
    """Issue #5014: what this client observed of each batch job (shard) of one
    member -- last state and how many times it saw ``interrupted``. Observed
    only; relaunches by the fleet's ``reconcile`` are never inferred.

    Issue #5324: also when each job was first seen / last changed state, so the
    set can tell a job that was accepted but never launched (still ``pending``)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._jobs: dict[str, dict[str, Any]] = {}

    def on_job(self, job_id: str) -> None:
        with self._lock:
            self._jobs.setdefault(
                job_id,
                {
                    "last_state": "pending",
                    "interrupted_observations": 0,
                    "since": self._clock(),
                },
            )

    def on_state(self, job_id: str, state: str) -> None:
        with self._lock:
            job = self._jobs.setdefault(
                job_id,
                {
                    "last_state": state,
                    "interrupted_observations": 0,
                    "since": self._clock(),
                },
            )
            if job["last_state"] != state:
                job["since"] = self._clock()
                job.pop("error", None)
            job["last_state"] = state
            if state == "interrupted":
                job["interrupted_observations"] += 1

    def on_failure(self, job_id: str, error: dict[str, Any]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job["last_state"] == "failed":
                job["error"] = {"message": error["message"], "code": error.get("code")}

    def on_awaiting_retry(self, job_id: str, awaiting: bool) -> None:
        """Issue #9725: the fleet refused this job's launch for capacity and a
        capacity-retry pass can still re-launch it (``awaiting``), or it has
        launched. Such a job is waiting on that pass, not stalled, so
        :meth:`stalled_job` skips it; its pending window restarts once it
        launches."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.get("awaiting_retry", False) == awaiting:
                return
            job["awaiting_retry"] = awaiting
            if not awaiting:
                job["since"] = self._clock()

    def failed_job(self) -> tuple[str, dict[str, Any]] | None:
        """An observed failed shard, preferring one with a runner error."""
        first_failed = None
        with self._lock:
            for job_id, job in self._jobs.items():
                if job["last_state"] != "failed":
                    continue
                if job.get("error"):
                    return job_id, job["error"]
                if first_failed is None:
                    first_failed = job_id
        return (first_failed, {}) if first_failed is not None else None

    def stalled_job(
        self, budget_s: float, since_floor: float | None = None
    ) -> str | None:
        """A job id that has sat in ``pending`` for more than ``budget_s`` --
        since its last state change, floored at ``since_floor`` when that is
        later (issue #6324: the admission gate floors the window at the
        member's abandonment, so a job already held then keeps a full window
        measured from the abandonment while a shard accepted later gets its
        own)."""
        now = self._clock()
        with self._lock:
            for job_id, job in self._jobs.items():
                since = job["since"]
                if since_floor is not None and since_floor > since:
                    since = since_floor
                if (
                    job["last_state"] == "pending"
                    and not job.get("awaiting_retry")
                    and now - since > budget_s
                ):
                    return job_id
        return None

    def pending_job(self) -> str | None:
        """A job id last seen ``pending``, in first-sight order (issue
        #5849). Last *seen*: once the member's worker stops observing (its
        ``run`` returned), the frozen state is what the gate acts on."""
        with self._lock:
            for job_id, job in self._jobs.items():
                if job["last_state"] == "pending":
                    return job_id
        return None

    def summary(self, report: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Per-shard rows (job id order of first sight); shards a
        ``--collect-partial`` read left unfinished carry the state it read."""
        with self._lock:
            jobs = {
                k: {x: y for x, y in v.items() if x not in ("since", "awaiting_retry")}
                for k, v in self._jobs.items()
            }
        remote = ((report or {}).get("environment") or {}).get("remote") or {}
        for shard in remote.get("unfinished_shards") or ():
            if isinstance(shard, dict) and shard.get("job_id"):
                jobs.setdefault(
                    str(shard["job_id"]),
                    {
                        "last_state": str(shard.get("state") or "unknown"),
                        "interrupted_observations": 0,
                    },
                )
        return [{"job_id": job_id, **row} for job_id, row in jobs.items()]


def _unfinished_entry(
    index: int,
    path: str,
    tracker: _ShardTracker,
    manifest: _Manifest,
    code: str,
    message: str,
) -> dict[str, Any]:
    """An ``error`` entry for a member that never produced a report. Its job
    ids come from the manifest -- with every job the tracker saw merged in
    at the freeze (issue #8567: one sighted before the manifest recorded it
    would otherwise be dropped while ``shards`` still names it) -- so the
    caller can check on or re-attach them."""
    shards = tracker.summary(None)
    member = manifest.finalize(
        index,
        status="error",
        error_code=code,
        extra_job_ids=[shard["job_id"] for shard in shards],
    )
    job_ids = member["job_ids"]
    entry = {
        "index": index,
        "request": path,
        "status": "error",
        "exit_code": 4,
        "job_id": job_ids[0] if len(job_ids) == 1 else None,
        "job_ids": job_ids,
        "report": None,
        "error": {"message": message, "code": code},
        "shards": shards,
    }
    if code == NOT_LAUNCHED_CODE and job_ids:
        entry["expected_report"] = os.path.join(member["dir"], REPORT_FILENAME)
    return entry


class _MemberScheduler:
    """Runs members on daemon worker threads; see :func:`_execute_members`."""

    def __init__(
        self,
        paths: list[str],
        manifest: _Manifest,
        launch_budget: float | None,
        poll_interval_s: float,
        run_member: Callable[[int, _ShardTracker], dict[str, Any]],
    ) -> None:
        self.paths = paths
        self.manifest = manifest
        self.launch_budget = launch_budget
        self.poll_interval_s = poll_interval_s
        self.run_member = run_member
        self.trackers = [_ShardTracker() for _ in paths]
        self.results: list[dict[str, Any] | None] = [None] * len(paths)
        self.started: set[int] = set()
        self.abandoned: set[int] = set()
        self.abandoned_at: dict[int, float] = {}
        self.replacement_debt = 0
        self.pending = list(range(len(paths)))
        self.cond = threading.Condition()
        self.stopping = False

    def _finish(self, index: int, code: str, message: str) -> None:
        """Record an unfinished member (caller holds ``cond``)."""
        self.abandoned.add(index)
        self.results[index] = _unfinished_entry(
            index, self.paths[index], self.trackers[index], self.manifest,
            code, message,
        )  # fmt: skip

    def _next_index(self) -> int | None:
        """Take the next pending member (caller holds ``cond``)."""
        if self.stopping or not self.pending:
            return None
        index = self.pending.pop(0)
        self.started.add(index)
        return index

    def _worker(self, index: int | None) -> None:
        while index is not None:
            try:
                entry = self.run_member(index, self.trackers[index])
            except BaseException as exc:  # never lose the member's slot
                entry = _unfinished_entry(
                    index, self.paths[index], self.trackers[index], self.manifest,
                    SET_INTERRUPTED_CODE, f"{type(exc).__name__}: {exc}",
                )  # fmt: skip
            with self.cond:
                if index in self.abandoned:
                    return  # superseded: a replacement worker took this slot
                self.results[index] = entry
                self.cond.notify_all()
                # Issue #6278: record this result and take the next member
                # under one hold of ``cond``, so a concurrent scan never sees
                # an instant where no live member exists yet this worker is
                # about to drain ``self.pending``.
                index = self._next_index()

    def _spawn(self) -> None:
        """Start a worker on the next pending member, claimed here under
        ``cond`` rather than on thread entry, so no scan can take a spawned
        but not-yet-run worker for an absent one (issue #8567)."""
        index = self._next_index()
        if index is None:
            return
        threading.Thread(target=self._worker, args=(index,), daemon=True).start()

    def _held_job(self) -> str | None:
        """A job of an abandoned member last seen ``pending`` -- fleet
        capacity the set still holds beyond its live members (issue #5849)."""
        for index in sorted(self.abandoned):
            job_id = self.trackers[index].pending_job()
            if job_id is not None:
                return job_id
        return None

    def _admit_replacements(self, budget: float) -> None:
        """Issue #5849: a replacement member is admitted only while no
        abandoned member still holds a ``pending`` job, so the set's fleet
        footprint matches its thread footprint instead of growing once per
        abandonment under congestion. A job that never launches cannot starve
        the rest: once one stays ``pending`` a further ``budget`` (the launch
        budget, narrowed by the caller) past its grace window -- measured from
        the later of its acceptance and its member's abandonment, so a shard
        accepted after the abandonment gets a full window of its own instead
        of inheriting whatever was left of its member's (issue #6324) -- the
        unstarted members become ``not_launched`` entries naming the held job
        rather than being submitted (caller holds ``cond``).

        Issue #6278: that conversion fires only once no live member remains
        (a started member whose result is still ``None``). While one is live,
        its worker keeps draining ``self.pending`` at the reduced concurrency,
        so one held job does not end every unstarted member of a partially
        healthy set."""
        held = self._held_job()
        if held is None:
            while self.replacement_debt > 0 and self.pending:
                self.replacement_debt -= 1
                self._spawn()
            return
        for index in sorted(self.abandoned):
            abandoned_at = self.abandoned_at.get(index)
            if abandoned_at is None:
                continue  # interrupt-abandoned, not scan-abandoned
            job_id = self.trackers[index].stalled_job(budget, since_floor=abandoned_at)
            if job_id is None:
                continue  # every held job is still inside its grace window
            if any(self.results[i] is None for i in self.started):
                return  # a live worker is still draining self.pending (#6278)
            message = (
                f"batch job {job_id} of abandoned member {index} is still "
                f"pending past its {budget:g}s grace window; "
                "not submitting the remaining members while it holds fleet "
                f"capacity -- {_pending_job_advice(job_id)}"
            )
            while self.pending:
                self._finish(self.pending.pop(0), NOT_LAUNCHED_CODE, message)
            self.replacement_debt = 0
            return

    def _scan_stalled(self) -> None:
        """Abandon members whose job sat pending past the budget, then apply
        the admission gate (holds ``cond``)."""
        if self.launch_budget is None:
            return
        for index in sorted(self.started):
            if self.results[index] is not None:
                continue
            tracker = self.trackers[index]
            job_id = tracker.stalled_job(self.launch_budget)
            if job_id is None:
                continue
            failure = tracker.failed_job()
            if failure is None:
                self._finish(
                    index,
                    NOT_LAUNCHED_CODE,
                    f"batch job {job_id} was accepted but did not launch "
                    f"within {self.launch_budget:g}s (still pending) -- "
                    f"{_pending_job_advice(job_id)}",
                )
            else:
                failed_id, error = failure
                message = f"batch job {failed_id} failed"
                if error:
                    message += f": {error['message']}"
                self._finish(index, error.get("code") or BATCH_JOB_FAILED_CODE, message)
            self.abandoned_at[index] = time.monotonic()
            self.replacement_debt += 1
        self._admit_replacements(self.launch_budget)

    def _flush_interrupted(self, exc: BaseException) -> None:
        with self.cond:
            self.stopping = True
            reason = f"{type(exc).__name__} before the member finished"
            for index, result in enumerate(self.results):
                if result is None:
                    self._finish(index, SET_INTERRUPTED_CODE, reason)

    def run(self, workers: int) -> list[dict[str, Any]]:
        try:
            with self.cond:
                for _ in range(workers):
                    self._spawn()
                while any(r is None for r in self.results):
                    self.cond.wait(timeout=self.poll_interval_s)
                    self._scan_stalled()
        except BaseException as exc:
            self._flush_interrupted(exc)
        return [r for r in self.results if r is not None]
