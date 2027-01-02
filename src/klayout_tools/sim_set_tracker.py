"""Per-member shard observations and capacity-retry state shared by the
batch-set worker and scheduler (issues #5014, #5324, #9725, #9993)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import TYPE_CHECKING, Any

from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_observer import (
    INSTANCE_LISTED_STATE,
    AllocationRecord,
    FleetAllocations,
    JobObserver,
)
from .sim_errors import ShardDispatchClosed
from .sim_set_stall import (
    RetrySignal,
    ShardSnapshot,
    _Stall,
    _unallocated_pending,
    first_failed,
    first_stalled,
    launch_unconfirmed,
    replaceable,
)

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


class _ShardTracker:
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
        self._retired_jobs: set[str] = set()
        self._retries_spent = 0
        self._stall_request: tuple[str, float] | None = None
        self._expired: str | None = None
        self._outstanding: list[str] = []
        self._closed = False
        self._settled = False

    def observer(
        self,
        path: str,
        record_job: Callable[[str], None],
        capacity_retries: int,
        launch_budget_s: float | None,
    ) -> JobObserver:
        return JobObserver(
            path,
            record_job,
            self.on_state,
            self.on_failure,
            self.on_awaiting_retry,
            on_launch_error=self.on_launch_error,
            on_launch_timeout=self.on_launch_timeout,
            on_launch_queued=self.on_launch_queued,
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
            retired_job=self.retired_job,
        )

    def on_job(self, job_id: str) -> None:
        with self._lock:
            self._register(job_id)

    def _register(self, job_id: str, state: str = "pending") -> dict[str, Any]:
        new = {"last_state": state, "interrupted_observations": 0}
        return self._jobs.setdefault(job_id, {**new, "since": self._clock()})

    def on_launched(
        self, job_id: str, allocated: bool, *, defer_unconfirmed: bool = True
    ) -> None:
        """Clear a prior refusal even if the retry is still booting (#9725)."""
        with self._lock:
            job = self._register(job_id)
            self._historical_jobs.discard(job_id)
            job.pop("launch_error", None)
            job.pop("launch_timed_out", None)
            job.update(launch_acknowledged=True, defer_unconfirmed=defer_unconfirmed)
            if allocated:
                job["allocation_confirmed"] = True

    def on_launch_error(self, job_id: str, code: str | None) -> None:
        with self._lock:
            if job := self._jobs.get(job_id):
                job["launch_error"] = code
                job.pop("launch_timed_out", None)

    def on_launch_timeout(self, job_id: str, state: str | None = None) -> None:
        """The launch may still start the job, so no retry may replace it. Its
        budget keeps running while the fleet is read (#12638). ``state`` is what
        that read found. A started job keeps the slot of a closed member."""
        if state is not None:
            held = self._closed and state not in BATCH_TERMINAL_STATES
            (self.on_held_state if held else self.on_state)(job_id, state)
            return
        with self._lock:
            if job := self._jobs.get(job_id):
                job.pop("launch_error", None)  # a refusal of an earlier attempt
                job["launch_timed_out"] = True

    def bind_allocation_record(
        self, config: BatchConfig, job_id: str, record: AllocationRecord
    ) -> None:
        with self._lock:
            self._fleet = config
            self._allocation_records[job_id] = record

    def finish_allocation_records(self) -> None:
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
        with self._lock:
            fleet = self._fleet
        return fleet is not None and self.on_inventory(fleet, set())

    def _confirm_listed(
        self, seen: set[str] | frozenset[str], listed: set[str]
    ) -> bool:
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
            job = self._register(job_id, "")
            if job["last_state"] == state:
                return  # a launch probe or an earlier poll already saw it
            if state == "interrupted" and job.get("held_state") != state:
                job["interrupted_observations"] += 1
            job.update(last_state=state, since=self._clock())
            job.pop("error", None)
            job.pop("held_state", None)
            self._historical_jobs.discard(job_id)

    def on_held_state(self, job_id: str, state: str) -> None:
        """A job seen started after its member ended: reported, slot kept (#12638)."""
        with self._lock:
            job = self._jobs[job_id]
            if ShardSnapshot.latest(job)["last_state"] != state:
                job["interrupted_observations"] += state == "interrupted"
            job["held_state"] = state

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
        """Pause the stall clock during an in-request capacity retry (#9725)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.get("awaiting_retry", False) == awaiting:
                return
            job["awaiting_retry"] = awaiting
            if not awaiting:
                job["since"] = self._clock()

    def on_launch_queued(self, job_id: str, queued: bool) -> None:
        """A job queued behind this process's other launches has not asked the
        fleet yet: before a first refusal its pending budget waits (#11975)."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None and "launch_error" not in job:
                job.update(launch_queued=queued, since=self._clock())

    def stalled_job(self, budget_s: float) -> str | None:
        with self._lock:
            return first_stalled(self._active_jobs(), self._clock(), budget_s)

    def expired_pending_job(self, budget_s: float) -> str | None:
        """A worker can verify a pending job after an unconfirmed launch."""
        with self._lock:
            if first_failed(self._active_jobs()) is not None:
                return None
            self._expired = first_stalled(
                self._active_jobs(), self._clock(), budget_s, acknowledged=True
            )
            return self._expired

    def pending_job(self) -> str | None:
        """First job last seen pending, even after its worker returns (#5849)."""
        with self._lock:
            for job_id, job in self._active_jobs():
                if job["last_state"] == "pending":
                    return job_id
        return None

    def scan_stall(self, budget_s: float, grace_s: float, limit: int) -> _Stall | None:
        """Decide whether to hold or close a member at one instant under the lock."""
        with self._lock:
            now = self._clock()
            job_id = first_stalled(self._active_jobs(), now, budget_s)
            if job_id is None or self._settled:
                self._stall_request = None
                return None
            failure = first_failed(self._active_jobs())
            if failure is None and self._retries_spent < limit and not self._closed:
                if self._stall_request is None or self._stall_request[0] != job_id:
                    self._stall_request = (job_id, now)
                if now - self._stall_request[1] <= grace_s:
                    return _Stall(job_id, True, None)
            self._closed = True
            return _Stall(job_id, False, failure)

    def settle(self, *, hold_unknown: bool = False) -> list[str]:
        """The worker has its outcome: no later scan may end it as stalled.
        Return the job IDs its entry must keep for recovery.

        After an unconfirmed paid launch those are all its current jobs, as in a
        late result. With ``hold_unknown`` they also keep the slot (#12638)."""
        with self._lock:
            self._settled = True
            active = dict(self._active_jobs())
            if not any(map(launch_unconfirmed, active.values())):
                return list(self._outstanding)
            jobs = [job_id for job_id in active if job_id not in self._retired_jobs]
            if hold_unknown:
                self._outstanding = jobs
            return list(jobs)

    def capacity_retry(
        self, limit: int, signal: RetrySignal, budget_s: float | None = None
    ) -> tuple[list[str], int | None]:
        """Plan a replacement without spending the pass, even before a scan."""
        with self._lock:
            if self._closed or not limit:
                return [], None
            pending = [
                j for j, job in self._active_jobs() if job["last_state"] == "pending"
            ]
            refused = signal != "poll_timeout"
            if self._retries_spent >= limit or not self._can_retry(refused, budget_s):
                if signal != "reported_refusal" or not pending:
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
        jobs = dict(self._active_jobs())
        if not replaceable(jobs.values()):
            return False
        if refused or (
            budget_s is not None
            and first_stalled(jobs.items(), self._clock(), budget_s, acknowledged=True)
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
        """A job holding this slot, optionally past the queue's grace window.

        The same holds count for both checks. Even a paid launch with an
        unknown outcome can outlast grace. That ends the wait for the slot
        without authorizing a replacement or a retry (#12638).
        """
        with self._lock:
            for job_id, job in self._active_jobs():
                state = job["last_state"]
                held = (
                    state not in BATCH_TERMINAL_STATES
                    if self._outstanding
                    else state == "pending"
                )
                if held and (
                    budget_s is None
                    or self._clock() - max(since_floor, job["since"]) > budget_s
                ):
                    return job_id
        return None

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

    def retire_for_retry(self, job_ids: list[str], *, queued: bool = False) -> None:
        """Exclude replaced attempts from resume, keeping their last observed state."""
        with self._lock:
            self._retired_jobs.update(job_ids)
            if queued:
                self._historical_jobs.update(job_ids)
                for job_id in job_ids:
                    self._jobs[job_id]["awaiting_retry"] = True

    def retired_job(self, job_id: str) -> bool:
        with self._lock:
            return job_id in self._retired_jobs

    def _active_jobs(self) -> Iterator[tuple[str, dict[str, Any]]]:
        """Jobs relevant to dispatch (lock held). A new state can revive history."""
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
            self._check_dispatch()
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
        """Forbid late dispatch after the scheduler finishes this member."""
        with self._lock:
            self._closed = True
            for job_id in sorted(self._publishing):
                self._register(job_id)

    @property
    def retries_spent(self) -> int:
        """How many ``--capacity-retries`` passes the member has used."""
        with self._lock:
            return self._retries_spent

    def unfinished_snapshot(
        self,
    ) -> tuple[BatchConfig | None, dict[str, dict[str, Any]]]:
        """Active nonterminal jobs with their launch evidence and fleet."""
        with self._lock:
            return self._fleet, {
                job_id: dict(job)
                for job_id, job in self._active_jobs()
                if job["last_state"] not in BATCH_TERMINAL_STATES
            }

    def snapshot(self) -> ShardSnapshot:
        """Copy the observations and retry history under one lock (#12638)."""
        with self._lock:
            jobs = {key: ShardSnapshot.latest(job) for key, job in self._jobs.items()}
            # A sibling may have listed a job whose own worker is blocked.
            seen = (
                self._inventory.sightings(self._fleet)
                if self._fleet is not None
                else ()
            )
            for job_id in jobs.keys() & seen:
                jobs[job_id]["allocation_confirmed"] = True
            return ShardSnapshot(
                jobs,
                self._retired_jobs | self._historical_jobs,
                bool(self._outstanding),
                self._expired,
            )

    def summary(self, report: dict[str, Any] | None) -> list[dict[str, Any]]:
        return self.snapshot().summary(report)
