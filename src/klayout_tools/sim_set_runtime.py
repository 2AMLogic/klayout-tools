"""Runtime pieces of ``klt sim --batch-set``: the incremental manifest, the
recovery advice for a job that never launched, the member report write and
the worker-thread scheduler (split out of :mod:`klayout_tools.sim_set` to
keep that module under the file-size ceiling; issues #3520, #5014, #5324,
#5849). The per-member shard tracker lives in
:mod:`klayout_tools.sim_set_tracker` and is re-exported here."""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from . import sim_batch_launch_process as launch_process
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import _BATCH_LAUNCH_TIMEOUT_S, BatchClientInterrupted
from .sim_batch_failure import BATCH_JOB_FAILED_CODE
from .sim_batch_observer import FleetAllocations
from .sim_batch_staged import read_terminal_state
from .sim_errors import SimError
from .sim_portable import portable_report
from .sim_set_tracker import _ShardTracker  # (re-exported for sim_set)

#: Report written in each member's assigned directory once collection succeeds.
REPORT_FILENAME = "report.json"


def _check_aggregate_destination(
    aggregate_path: str | None, dirs: list[str], *, reports: bool
) -> None:
    """Refuse, before any member is launched, an aggregate report that would
    replace a member's job records, without which its ``--resume`` pays for the
    jobs again (issue #10669), or with ``reports`` a member's report."""
    if not aggregate_path:
        return
    from .sim_batch import BATCH_RECEIPT_FILENAME, BATCH_SHARDS_FILENAME
    from .sim_decks_jobs import EARLIER_JOBS_FILENAME, REPORT_OUT_COLLISION_CODE

    protected: list[tuple[str, str, str | None]] = [
        (name, "job record", REPORT_OUT_COLLISION_CODE)
        for name in (
            BATCH_RECEIPT_FILENAME,
            BATCH_SHARDS_FILENAME,
            EARLIER_JOBS_FILENAME,
        )
    ]
    if reports:
        protected.append((REPORT_FILENAME, "report", None))
    aggregate = os.path.realpath(aggregate_path)
    for directory in dirs:
        for name, kind, code in protected:
            member = os.path.join(directory, name)
            if aggregate == os.path.realpath(member) or (
                os.path.exists(aggregate)
                and os.path.exists(member)
                and os.path.samefile(aggregate, member)
            ):
                raise SimError(
                    f"--report-out '{aggregate_path}' would overwrite "
                    f"member {kind} '{member}'",
                    code=code,
                    carried=(aggregate_path, member),
                )


#: Schema version of the manifest file.
MANIFEST_SCHEMA_VERSION = 1

#: Issue #5324: a member whose job was accepted but never left ``pending``
#: within the ``capacity_wait_s`` budget is reported, not waited on forever.
NOT_LAUNCHED_CODE = "not_launched"

#: Issue #5324: a member still unfinished when the client was interrupted.
SET_INTERRUPTED_CODE = "set_interrupted"

#: Issue #9993: how long the set keeps a stalled member for its
#: ``--capacity-retries`` re-submit before ending it ``not_launched`` as
#: before. The poll can yield early, but a worker blocked in a fleet call
#: still has a bounded window to return.
STALL_RETRY_GRACE_S = _BATCH_LAUNCH_TIMEOUT_S


def _pending_job_advice(job_id: str) -> str:
    """Recovery text for a job that never launched (issues #8359, #9993).
    Re-verified against 2am's ``batch-fleet-provision.sh`` ``cmd_cancel``:
    since 2am#8954 the fleet's cancel verb reaches a queued job too (it marks
    ``status.json`` ``cancelled``, and no later launch can create an
    instance), and on a saturated fleet the recovery that ran was a cancel
    followed by a fresh submit, while ``--attach`` waits on a job no instance
    boots. Name the status read, the cancel and the fresh submit -- a set's
    own ``--capacity-retries`` does both itself, but only against a
    provisioner with queued-only withdrawal (``cancel-queued``, issue #10053);
    with any other the job stays queued for the manual recovery."""
    return (
        f"check it with klt sim --job-status {job_id}; cancel it with "
        f"klt sim --cancel {job_id}, then submit the request again -- a set's "
        "--capacity-retries does this itself only when the fleet's provisioner "
        "supports queued-only withdrawal (cancel-queued, klayout-tools#10053)"
    )


def not_launched_message(job_id: str, budget_s: float) -> str:
    return (
        f"batch job {job_id} was accepted but did not launch "
        f"within {budget_s:g}s (still pending) -- {_pending_job_advice(job_id)}"
    )


def write_member_report(
    path: str, report: dict[str, Any], *, request: str, portable: bool
) -> None:
    """Write the member report at its aggregate entry's destination.

    Portable artifact paths resolve from the directory containing this file.
    """
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    payload = portable_report(
        report, enabled=portable, request=request, backend="batch", outdir=directory
    )
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")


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

    def record_error(self, index: int, entry: dict[str, Any]) -> None:
        """Keep the recovery IDs of a worker that returned an error."""
        fields: dict[str, Any] = {"status": "error"}
        if entry["job_ids"]:
            fields.update(job_id=entry["job_id"], job_ids=entry["job_ids"])
        if entry["error"]["code"] == NOT_LAUNCHED_CODE:
            fields["error_code"] = NOT_LAUNCHED_CODE
        self.update(index, **fields)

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
    if spent := tracker.retries_spent:
        entry["capacity_retries"] = spent
    return entry


def _launch_budget(capacity_wait_s: Any) -> float | None:
    """The pending-job budget (issue #5324): ``capacity_wait_s`` when it is a
    positive number, else ``None`` (no bound -- the pre-existing behaviour)."""
    if isinstance(capacity_wait_s, bool) or not isinstance(
        capacity_wait_s, int | float
    ):
        return None
    return float(capacity_wait_s) if capacity_wait_s > 0 else None


class _MemberScheduler:
    """Runs members on daemon worker threads; see :func:`_execute_members`."""

    def __init__(
        self,
        paths: list[str],
        manifest: _Manifest,
        launch_budget: float | None,
        poll_interval_s: float,
        run_member: Callable[[int, _ShardTracker], dict[str, Any]],
        capacity_retries: int = 0,
    ) -> None:
        self.paths = paths
        self.manifest = manifest
        self.launch_budget = launch_budget
        self.poll_interval_s = poll_interval_s
        self.run_member = run_member
        self.capacity_retries = capacity_retries
        inventory = FleetAllocations()
        self.trackers = [_ShardTracker(inventory=inventory) for _ in paths]
        self.results: list[dict[str, Any] | None] = [None] * len(paths)
        self.started: set[int] = set()
        self.abandoned: set[int] = set()
        self.abandoned_at: dict[int, float] = {}
        #: Abandoned members whose vacated slot is not re-filled yet (#11334).
        self.owed: set[int] = set()
        self.pending = list(range(len(paths)))
        self.cond = threading.Condition()
        self.stopping = False
        self._held_watch_stop = threading.Event()

    def _finish(self, index: int, code: str, message: str) -> None:
        """Record an unfinished member (caller holds ``cond``)."""
        self.abandoned.add(index)
        self.trackers[index].close()
        self.results[index] = _unfinished_entry(
            index, self.paths[index], self.trackers[index], self.manifest,
            code, message,
        )  # fmt: skip

    def _next_index(self) -> int | None:
        """Take the next pending member (caller holds ``cond``)."""
        if self.stopping or not self.pending or launch_process.stop_requested():
            return None
        index = self.pending.pop(0)
        if not self.pending:
            self._held_watch_stop.set()
        self.started.add(index)
        return index

    def _worker(self, index: int | None) -> None:
        while index is not None:
            try:
                entry = self.run_member(index, self.trackers[index])
                self.trackers[index].finish_allocation_records()
            except BaseException as exc:  # never lose the member's slot
                entry = _unfinished_entry(
                    index, self.paths[index], self.trackers[index], self.manifest,
                    SET_INTERRUPTED_CODE, f"{type(exc).__name__}: {exc}",
                )  # fmt: skip
            with self.cond:
                if index in self.abandoned:
                    break  # the scheduler already recorded this member
                if entry.get("status") == "error" and launch_process.stop_requested():
                    return  # the interrupt's own flush records this member
                self.results[index] = entry
                self.cond.notify_all()
                if self.trackers[index].outstanding_jobs:
                    self._hold_replacement(index)
                    break
                # Issue #6278: record this result and take the next member
                # under one hold of ``cond``, so a concurrent scan never sees
                # an instant where no live member exists yet this worker is
                # about to drain ``self.pending``.
                index = self._next_index()
        if index is not None:
            self._watch_held(index)

    def _watch_held(self, index: int) -> None:
        """After member execution ends, observe its held jobs until admission
        resumes. Reads run outside the scheduler lock, on the idle worker."""
        tracker = self.trackers[index]
        while not self._held_watch_stop.is_set():
            with self.cond:
                if index not in self.owed or not self.pending:
                    return
            fleet, jobs = tracker.unfinished_snapshot()
            if fleet is None or not jobs:
                return
            for job_id in jobs:
                if self._held_watch_stop.is_set():
                    return
                if state := read_terminal_state(fleet, job_id):
                    tracker.on_state(job_id, state)
                    with self.cond:
                        self.cond.notify_all()
            self._held_watch_stop.wait(self.poll_interval_s)

    def _hold_replacement(self, index: int) -> None:
        """Put a vacated slot back under the admission gate (holds ``cond``)."""
        self.abandoned.add(index)
        self.abandoned_at[index] = time.monotonic()
        self.owed.add(index)

    def _spawn(self) -> None:
        """Start a worker on the next pending member, claimed here under
        ``cond`` rather than on thread entry, so no scan can take a spawned
        but not-yet-run worker for an absent one (issue #8567)."""
        index = self._next_index()
        if index is None:
            return
        worker = launch_process.scoped(self._worker)
        threading.Thread(target=worker, args=(index,), daemon=True).start()

    def _admit_replacements(self, budget: float | None) -> None:
        """Re-fill each abandoned member's slot only when its own hold clears
        (#5849, #11334). A still-held job has a grace window of ``budget`` from
        the later of its acceptance and the member's abandonment (#6324).
        With no budget, skip that grace wait. If every vacant slot is held,
        one hold is past grace, and no live worker remains, convert unstarted
        members to ``not_launched`` (#6278). Caller holds ``cond``.
        """
        held = {i for i in self.owed if self.trackers[i].held_job() is not None}
        for index in sorted(self.owed - held):
            if not self.pending:
                break
            self.owed.discard(index)
            self._spawn()
        for index, abandoned_at in sorted(self.abandoned_at.items()):
            tracker = self.trackers[index]
            job_id = tracker.held_job(budget, since_floor=abandoned_at)
            if job_id is None:
                continue  # every held job is still inside its grace window
            if any(self.results[i] is None for i in self.started):
                return  # a live worker is still draining self.pending (#6278)
            grace = f" past its {budget:g}s grace window" if budget is not None else ""
            state = "still pending"
            advice = _pending_job_advice(job_id)
            if tracker.outstanding_jobs:
                state = "still outstanding"
                advice = (
                    f"check it with klt sim --job-status {job_id}. If it is still "
                    f"pending, cancel it with klt sim --cancel {job_id}, then "
                    "submit the request again"
                )
            message = (
                f"batch job {job_id} of abandoned member {index} is {state}{grace}; "
                "not submitting the remaining members while it holds fleet "
                f"capacity -- {advice}"
            )
            while self.pending:
                self._finish(self.pending.pop(0), NOT_LAUNCHED_CODE, message)
            self.owed.clear()
            self._held_watch_stop.set()
            return

    def _scan_stalled(self) -> None:
        """Abandon members whose job sat pending past the budget -- unless a
        ``--capacity-retries`` pass can still re-submit the member (issue
        #9993: it is then held for its worker to cancel the stuck job and
        submit again) -- then apply the admission gate (holds ``cond``)."""
        if self.launch_budget is None:
            self._admit_replacements(None)
            return
        for index in sorted(self.started):
            if self.results[index] is not None:
                continue
            tracker = self.trackers[index]
            stall = tracker.scan_stall(
                self.launch_budget, STALL_RETRY_GRACE_S, self.capacity_retries
            )
            if stall is None or stall.held:
                continue
            job_id = stall.job_id
            if stall.failure is None:
                self._finish(
                    index,
                    NOT_LAUNCHED_CODE,
                    not_launched_message(job_id, self.launch_budget),
                )
            else:
                failed_id, error = stall.failure
                message = f"batch job {failed_id} failed"
                if error:
                    message += f": {error['message']}"
                self._finish(index, error.get("code") or BATCH_JOB_FAILED_CODE, message)
            self._hold_replacement(index)
        self._admit_replacements(self.launch_budget)

    def _flush_interrupted(self, exc: BaseException) -> None:
        signalled = isinstance(exc, BatchClientInterrupted)
        cause = str(exc) if signalled else type(exc).__name__
        with self.cond:
            self.stopping = True
            reason = f"{cause} before the member finished"
            job_ids: list[str] = []
            for index, result in enumerate(self.results):
                if result is None:
                    self._finish(index, SET_INTERRUPTED_CODE, reason)
                    job_ids += self.manifest.job_ids(index)
        if signalled:
            print_diagnostic(
                f"klt sim: {cause}; jobs of unfinished members: "
                f"{', '.join(job_ids) or 'none submitted'} (check klt sim "
                "--job-status, withdraw with klt sim --cancel)"
            )
            launch_process.wait_for_launchers()

    def run(self, workers: int) -> list[dict[str, Any]]:
        # Members run on daemon threads, so a signal is handled here (#11158).
        with launch_process.interrupts(lambda name: f"client terminated by {name}"):
            try:
                with self.cond:
                    for _ in range(workers):
                        self._spawn()
                    while any(r is None for r in self.results):
                        self.cond.wait(timeout=self.poll_interval_s)
                        self._scan_stalled()
            except BaseException as exc:
                self._flush_interrupted(exc)
            finally:
                self._held_watch_stop.set()
        return [r for r in self.results if r is not None]
