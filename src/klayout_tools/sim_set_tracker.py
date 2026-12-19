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
from collections.abc import Callable
from typing import Any


class _ShardTracker:
    """Issue #5014: what this client observed of each batch job (shard) of one
    member -- last state and how many times it saw ``interrupted``. Observed
    only; relaunches by the fleet's ``reconcile`` are never inferred.

    Issue #5324: also when each job was first seen / last changed state, so the
    set can tell a job that was accepted but never launched (still ``pending``).

    Issue #9993: also the member's ``--capacity-retries`` bookkeeping its
    worker thread and the set's scheduler thread share -- how many re-submits
    are spent, a stall retry asked of the worker and not yet taken, and
    whether the set has closed the member -- each read and written under the
    one lock."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._jobs: dict[str, dict[str, Any]] = {}
        self._retries_spent = 0
        self._stall_requested_at: float | None = None
        self._closed = False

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
        self, budget_s: float, since_floor: float | None = None, *, live: bool = False
    ) -> str | None:
        """A job id that has sat in ``pending`` for more than ``budget_s`` --
        since its last state change, floored at ``since_floor`` when that is
        later (issue #6324: the admission gate floors the window at the
        member's abandonment, so a job already held then keeps a full window
        measured from the abandonment while a shard accepted later gets its
        own).

        ``live`` (issue #9993: the scan of a member still running) skips a
        job an earlier ``--capacity-retries`` re-submit withdrew, so a cancel
        the fleet refused cannot end the member a second time; the admission
        gate, reading an abandoned member, still counts it as held."""
        now = self._clock()
        with self._lock:
            for job_id, job in self._jobs.items():
                since = job["since"]
                if since_floor is not None and since_floor > since:
                    since = since_floor
                if (
                    job["last_state"] == "pending"
                    and not job.get("awaiting_retry")
                    and not (live and job.get("withdrawn"))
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

    def hold_for_retry(self, budget_s: float, grace_s: float, limit: int) -> bool:
        """Issue #9993 (the set's scan of a member still running; one lock
        with :meth:`capacity_retry` on the member's worker): whether to keep
        the member live for a ``--capacity-retries`` re-submit instead of
        ending it ``not_launched`` for a job ``pending`` past ``budget_s``.
        The first such scan asks the worker for the retry when a pass is
        unspent; each later one keeps holding it while the worker can still
        take that request. ``False`` when the member is closed, no pass is
        left, or the request has outlived ``grace_s`` with the job still
        pending -- its ``run`` never returned -- and for a request whose jobs
        have all left ``pending`` (one launched after all): it is dropped,
        nothing being left to re-submit."""
        with self._lock:
            if self._closed or not self._stalled(budget_s):
                self._stall_requested_at = None
                return False
            if self._stall_requested_at is None:
                if self._retries_spent >= limit:
                    return False
                self._stall_requested_at = self._clock()
            return self._clock() - self._stall_requested_at <= grace_s

    def capacity_retry(self, limit: int, refused: bool) -> tuple[list[str], int | None]:
        """Issue #9993 (the member's worker, once its ``run`` has ended):
        ``(stalled, spent)``. ``stalled`` names the jobs still ``pending`` --
        those the re-submit cancels before it submits again -- and ``spent``
        is how many passes are used after this one. ``None`` in its place
        means the member is not re-submitted: the set closed it, no pass is
        left, or ``refused`` is false (the ``run`` did not raise a capacity
        code, so some other failure ends it, as before). A job taken is
        marked withdrawn, so one a cancel the fleet refuses can neither stall
        the member again nor be taken twice; a stall retry asked of the
        worker is cleared either way."""
        with self._lock:
            self._stall_requested_at = None
            if self._closed or not refused or self._retries_spent >= limit:
                return [], None
            stalled = [
                job_id
                for job_id, job in self._jobs.items()
                if job["last_state"] == "pending" and not job.get("withdrawn")
            ]
            for job_id in stalled:
                self._jobs[job_id]["withdrawn"] = True
            self._retries_spent += 1
            return stalled, self._retries_spent

    def clear_stall_retry(self) -> None:
        """Issue #9993: drop any stall retry asked of this member before its
        next ``run``: a request is only meaningful while the ``run`` it was
        made against is in flight."""
        with self._lock:
            self._stall_requested_at = None

    def close(self) -> None:
        """Issue #9993 (the set, finishing a member whose worker is still
        running): the worker's late outcome is discarded, so it must never
        re-submit the member, whatever its ``run`` ends with."""
        with self._lock:
            self._closed = True

    @property
    def retries_spent(self) -> int:
        """How many ``--capacity-retries`` passes the member has used."""
        with self._lock:
            return self._retries_spent

    def _stalled(self, budget_s: float) -> bool:
        """(caller holds ``_lock``) a job is ``pending`` past ``budget_s``
        that no re-submit has withdrawn."""
        now = self._clock()
        return any(
            job["last_state"] == "pending"
            and not job.get("awaiting_retry")
            and not job.get("withdrawn")
            and now - job["since"] > budget_s
            for job in self._jobs.values()
        )

    def summary(self, report: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Per-shard rows (job id order of first sight); shards a
        ``--collect-partial`` read left unfinished carry the state it read."""
        with self._lock:
            jobs = {
                k: {
                    x: y
                    for x, y in v.items()
                    if x not in ("since", "awaiting_retry", "withdrawn")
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
