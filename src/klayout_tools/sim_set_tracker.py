"""What one ``klt sim --batch-set`` member's client observed of each of its
batch jobs (shards), and the ``--capacity-retries`` state the member's worker
thread and the set's scheduler thread share (issues #5014, #5324, #9725,
#9993).

Split out of :mod:`klayout_tools.sim_set_runtime`, which re-exports
:class:`_ShardTracker`, to keep that module under the file-size ceiling, as
:mod:`klayout_tools.sim_set_member` is.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_observer import (
    INSTANCE_LISTED_STATE,
    AllocationRecord,
    FleetAllocations,
    JobObserver,
)
from .sim_errors import ShardDispatchClosed, SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

RetrySignal = Literal["launch_refusal", "reported_refusal", "poll_timeout"]


class _Stall(NamedTuple):
    job_id: str
    held: bool
    failure: tuple[str, dict[str, Any]] | None


def _unallocated_pending(job: dict[str, Any]) -> bool:
    return job["last_state"] == "pending" and not job.get("allocation_confirmed")


class _ShardTracker:
    """Per-member shard state and retry bookkeeping shared by worker and scheduler."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        *,
        inventory: FleetAllocations | None = None,
    ) -> None:
        self._inventory = inventory if inventory is not None else FleetAllocations()
        self._fleet: BatchConfig | None = None
        self._lock = threading.Lock()
        self._clock = clock
        self._jobs: dict[str, dict[str, Any]] = {}
        self._allocation_records: dict[str, AllocationRecord] = {}
        self._publishing: set[str] = set()
        self._historical_jobs: set[str] = set()
        self._retries_spent = 0
        self._stall_request: tuple[str, float] | None = None
        self._outstanding: list[str] = []
        self._closed = False

    def observer(
        self,
        path: str,
        record_job: Callable[[str], None],
        capacity_retries: int,
        launch_budget_s: float | None,
    ) -> JobObserver:
        """Callbacks shared by the worker's submit, attach and inventory paths."""
        return JobObserver(
            path,
            record_job,
            self.on_state,
            self.on_failure,
            self.on_awaiting_retry,
            on_launched=partial(
                self.on_launched, defer_unconfirmed=bool(capacity_retries)
            ),
            launch_budget_s=launch_budget_s,
            admit_dispatch=self.admit_dispatch,
            publication=self.publication,
            stall_retry_requested=(
                partial(self.stall_retry_requested, budget_s=launch_budget_s)
                if launch_budget_s is not None and capacity_retries
                else None
            ),
            on_replaced_job=self.on_replaced_job,
            on_allocation_record=self.bind_allocation_record,
            on_inventory=self.on_inventory,
            was_listed=self.was_listed,
            on_attached=record_job if capacity_retries else None,
        )

    def on_job(self, job_id: str) -> None:
        with self._lock:
            self._register_pending(job_id)

    def _register_pending(self, job_id: str) -> None:
        if job_id not in self._jobs:
            self._jobs[job_id] = {
                "last_state": "pending",
                "interrupted_observations": 0,
                "since": self._clock(),
            }

    def on_launched(
        self, job_id: str, allocated: bool, *, defer_unconfirmed: bool = True
    ) -> None:
        """A successful launch can still be booting without status.json.

        With set retries enabled the worker verifies unconfirmed allocation.
        Otherwise an unconfirmed launch remains subject to the stall budget.
        """
        if not allocated and not defer_unconfirmed:
            return
        with self._lock:
            self._register_pending(job_id)
            self._historical_jobs.discard(job_id)
            self._jobs[job_id]["launch_acknowledged"] = True
            if allocated:
                self._jobs[job_id]["allocation_confirmed"] = True

    def bind_allocation_record(
        self, config: BatchConfig, job_id: str, record: AllocationRecord
    ) -> None:
        with self._lock:
            self._fleet = config
            self._allocation_records[job_id] = record

    def finish_allocation_records(self) -> None:
        """Hand off unfinished records after the worker releases its output lock."""
        with self._lock:
            fleet = self._fleet
            records = [
                (job, self._allocation_records[job])
                for job, state in self._active_jobs()
                if job in self._allocation_records
                and state["last_state"] not in BATCH_TERMINAL_STATES
            ]
        if fleet is not None:
            for job, record in records:
                self._inventory.when_listed(fleet, job, record.confirm_after_run)

    def on_inventory(self, config: BatchConfig, listed: set[str]) -> bool:
        with self._lock:
            self._fleet = config
        return self._confirm_listed(self._inventory.observe(config, listed), listed)

    def was_listed(self, config: BatchConfig, job_id: str) -> bool:
        seen = self._inventory.observe(config, set())
        self._confirm_listed(seen, set())
        return job_id in seen

    def refresh_allocations(self) -> bool:
        """Replay sibling observations on the owning worker before withdrawal."""
        with self._lock:
            fleet = self._fleet
        return fleet is not None and self.on_inventory(fleet, set())

    def _confirm_listed(
        self, seen: set[str] | frozenset[str], listed: set[str]
    ) -> bool:
        """Remember instances for this member without reviving completed jobs."""
        writers = []
        with self._lock:
            active = False
            for job_id in (seen & self._jobs.keys()) - self._historical_jobs:
                job = self._jobs[job_id]
                if job["last_state"] in BATCH_TERMINAL_STATES:
                    continue
                active = True
                if job_id in listed and job["last_state"] == "pending":
                    job.update(last_state=INSTANCE_LISTED_STATE, since=self._clock())
                if not job.get("allocation_confirmed"):
                    job["allocation_confirmed"] = True
                    if record := self._allocation_records.get(job_id):
                        writers.append(record.confirm)
        for persist in writers:
            persist()
        return active

    def on_state(self, job_id: str, state: str) -> None:
        if state == INSTANCE_LISTED_STATE:
            self.on_job(job_id)
            self._confirm_listed({job_id}, {job_id})
            return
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
                self._historical_jobs.discard(job_id)
            job["last_state"] = state
            if state == "interrupted":
                job["interrupted_observations"] += 1

    def on_replaced_job(self, job_id: str) -> None:
        """The resume policy will replace a failed or interrupted job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and job["last_state"] in ("failed", "interrupted"):
                self._historical_jobs.add(job_id)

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

    def _failed_job(self) -> tuple[str, dict[str, Any]] | None:
        """An observed failed shard, preferring one with a runner error (lock held)."""
        first_failed = None
        for job_id, job in self._active_jobs():
            if job["last_state"] != "failed":
                continue
            if job.get("error"):
                return job_id, job["error"]
            if first_failed is None:
                first_failed = job_id
        return (first_failed, {}) if first_failed is not None else None

    def _stalled_job(
        self,
        now: float,
        budget_s: float,
        since_floor: float | None = None,
        *,
        include_acknowledged: bool = False,
    ) -> str | None:
        """First pending job past its budget in this snapshot (lock held)."""
        for job_id, job in self._jobs.items():
            since = job["since"]
            if since_floor is not None:
                since = max(since, since_floor)
            if (
                _unallocated_pending(job)
                and not job.get("awaiting_retry")
                and (include_acknowledged or not job.get("launch_acknowledged"))
                and now - since > budget_s
            ):
                return job_id
        return None

    def stalled_job(
        self, budget_s: float, since_floor: float | None = None
    ) -> str | None:
        """For the admission gate, age held jobs from at least the abandonment."""
        with self._lock:
            return self._stalled_job(self._clock(), budget_s, since_floor)

    def expired_pending_job(self, budget_s: float) -> str | None:
        """A worker can verify a pending job after an unconfirmed launch."""
        with self._lock:
            if self._failed_job() is not None:
                return None
            return self._stalled_job(self._clock(), budget_s, include_acknowledged=True)

    def pending_job(self) -> str | None:
        """A job id last seen ``pending``, in first-sight order (issue
        #5849). Last *seen*: once the member's worker stops observing (its
        ``run`` returned), the frozen state is what the gate acts on."""
        with self._lock:
            for job_id, job in self._jobs.items():
                if job["last_state"] == "pending":
                    return job_id
        return None

    def scan_stall(self, budget_s: float, grace_s: float, limit: int) -> _Stall | None:
        """Decide whether to hold or close a member at one instant under the lock."""
        with self._lock:
            now = self._clock()
            job_id = self._stalled_job(now, budget_s)
            if job_id is None:
                self._stall_request = None
                return None
            failure = self._failed_job()
            if failure is None and self._retries_spent < limit and not self._closed:
                if self._stall_request is None or self._stall_request[0] != job_id:
                    self._stall_request = (job_id, now)
                if now - self._stall_request[1] <= grace_s:
                    return _Stall(job_id, True, None)
            self._closed = True
            return _Stall(job_id, False, failure)

    def capacity_retry(
        self, limit: int, signal: RetrySignal, budget_s: float | None = None
    ) -> tuple[list[str], int | None]:
        """Plan a replacement after the run returns, without spending the pass.
        A timeout can arrive before the scheduler scans an expired budget.
        A capacity refusal can precede the scan or even job registration."""
        with self._lock:
            if self._closed or not limit:
                return [], None
            pending = [
                j for j, job in self._jobs.items() if job["last_state"] == "pending"
            ]
            refused = signal != "poll_timeout"
            if self._retries_spent >= limit or not self._can_retry(refused, budget_s):
                if signal != "reported_refusal":
                    pending = [
                        j
                        for j, job in self._active_jobs()
                        if job["last_state"] not in BATCH_TERMINAL_STATES
                    ]
                self._hold_pending(pending)
                return [], None
            return pending, self._retries_spent + 1

    def _can_retry(self, refused: bool, budget_s: float | None = None) -> bool:
        """A timeout needs a pending job whose launch budget has elapsed."""
        if any(
            job["last_state"] not in ("cancelled", "done")
            and not _unallocated_pending(job)
            for _, job in self._active_jobs()
        ):
            return False
        if refused:
            return True
        if budget_s is not None and self._stalled_job(
            self._clock(), budget_s, include_acknowledged=True
        ):
            return True
        if self._stall_request is None:
            return False
        job_id, requested_at = self._stall_request
        job = self._jobs[job_id]
        return (
            _unallocated_pending(job)
            and not job.get("awaiting_retry")
            and job["since"] <= requested_at
        )

    def stall_retry_requested(self, job_id: str, budget_s: float) -> bool:
        """A still-pending poll can yield to the worker handling the stall."""
        with self._lock:
            if self._closed or not self._can_retry(refused=False, budget_s=budget_s):
                return False
            job = self._jobs.get(job_id)
            return (
                job is not None
                and _unallocated_pending(job)
                and self._clock() - job["since"] > budget_s
            )

    def hold_pending(self, job_ids: list[str]) -> None:
        """Keep the slot occupied while these jobs can still launch."""
        with self._lock:
            self._hold_pending(job_ids)

    def _hold_pending(self, job_ids: list[str]) -> None:
        self._outstanding = list(job_ids)
        for job_id in job_ids:
            self._jobs[job_id].pop("awaiting_retry", None)

    @property
    def outstanding_jobs(self) -> list[str]:
        with self._lock:
            return list(self._outstanding)

    def held_job(
        self, budget_s: float | None = None, since_floor: float = 0.0
    ) -> str | None:
        """A job still holding an abandoned member's slot, optionally past grace."""
        with self._lock:
            for job_id in self._outstanding:
                job = self._jobs[job_id]
                if job["last_state"] not in BATCH_TERMINAL_STATES and (
                    budget_s is None
                    or self._clock() - max(since_floor, job["since"]) > budget_s
                ):
                    return job_id
        if budget_s is None:
            return self.pending_job()
        return self.stalled_job(budget_s, since_floor=since_floor)

    def admit_dispatch(self) -> None:
        """A queued shard may submit or launch only while its member is open."""
        with self._lock:
            self._check_dispatch()

    def _check_dispatch(self) -> None:
        if self._closed:
            raise ShardDispatchClosed("batch-set member closed before shard dispatch")

    @contextmanager
    def publication(self, job_id: str) -> Iterator[None]:
        """Admit the descriptor write after the input copy. Closure can snapshot
        the ID even if the remote write or its acknowledgement is still pending."""
        with self._lock:
            self._check_dispatch()
            self._publishing.add(job_id)
        try:
            yield
        finally:
            with self._lock:
                self._publishing.remove(job_id)

    def _active_jobs(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """Jobs relevant to dispatch, excluding jobs replaced during resume.

        A subsequent state change makes a historical job active again.
        The caller holds the tracker lock.
        """
        return (
            (job_id, job)
            for job_id, job in self._jobs.items()
            if job_id not in self._historical_jobs
        )

    def start_attempt(
        self, *, capacity_retry: bool, resuming_interrupted: bool = False
    ) -> int:
        """Admit the attempt and return the number of capacity retries started."""
        with self._lock:
            if self._closed:
                raise SimError("batch-set member closed before the attempt started")
            self._stall_request = None
            self._allocation_records.clear()
            if resuming_interrupted:
                self._historical_jobs.update(
                    job_id
                    for job_id, job in self._jobs.items()
                    if job["last_state"] == "interrupted"
                )
            if capacity_retry:
                self._retries_spent += 1
            return self._retries_spent

    def close(self) -> None:
        """Issue #9993 (the set, finishing a member whose worker is still
        running): the worker's late outcome is discarded, so it must never
        re-submit the member, whatever its ``run`` ends with."""
        with self._lock:
            self._closed = True
            for job_id in sorted(self._publishing):
                self._register_pending(job_id)

    @property
    def retries_spent(self) -> int:
        """How many ``--capacity-retries`` passes the member has used."""
        with self._lock:
            return self._retries_spent

    def summary(self, report: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Per-shard rows (job id order of first sight); shards a
        ``--collect-partial`` read left unfinished carry the state it read."""
        with self._lock:
            jobs = {
                k: {
                    x: y
                    for x, y in v.items()
                    if x
                    not in (
                        "since",
                        "awaiting_retry",
                        "launch_acknowledged",
                        "allocation_confirmed",
                    )
                }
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
