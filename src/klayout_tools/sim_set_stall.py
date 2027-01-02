"""Detect and report a stalled ``klt sim --batch-set`` job (#5324, #9993, #12638)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal, NamedTuple

from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_refusal import LAUNCH_UNKNOWN, RETRYABLE_LAUNCH_CODES
from .sim_batch_staged import launch_evidence

#: Issue #5324: a member whose job was accepted but never left ``pending``
#: within the ``capacity_wait_s`` budget is reported, not waited on forever.
NOT_LAUNCHED_CODE = "not_launched"

RetrySignal = Literal["launch_refusal", "reported_refusal", "poll_timeout"]


def _launch_budget(capacity_wait_s: Any) -> float | None:
    """The pending-job budget (issue #5324): ``capacity_wait_s`` when it is a
    positive number, else ``None`` (no bound -- the pre-existing behaviour)."""
    if isinstance(capacity_wait_s, bool) or not isinstance(
        capacity_wait_s, int | float
    ):
        return None
    return float(capacity_wait_s) if capacity_wait_s > 0 else None


class _Stall(NamedTuple):
    job_id: str
    held: bool
    failure: tuple[str, dict[str, Any]] | None


class ShardSnapshot(NamedTuple):
    """One member's shard history, including evidence omitted from public rows."""

    jobs: dict[str, dict[str, Any]]
    superseded: set[str]
    outstanding: bool
    expired: str | None  # the job a worker's own ``not_launched`` error names

    @staticmethod
    def latest(job: dict[str, Any]) -> dict[str, Any]:
        """A copy of a tracked job for reporting. The tracker's ``last_state``
        also charges the member's slot, so it keeps the state of a started job
        that the slot watcher saw apart."""
        return {**job, "last_state": job.get("held_state", job["last_state"])}

    def summary(self, report: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Public rows in first-seen order, including unfinished partial reads."""
        jobs: dict[str, dict[str, Any]] = {
            job_id: {
                key: job[key]
                for key in ("last_state", "interrupted_observations", "error")
                if key in job
            }
            for job_id, job in self.jobs.items()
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

    def refresh(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """A worker's ``rows`` with the latest states. A row known only from its
        report stays as it was."""
        latest = {row["job_id"]: row for row in (*rows, *self.summary(None))}
        return list(latest.values())

    def evidence(self, job_id: str) -> str | None:
        job = self.jobs[job_id]
        return launch_evidence(job, job.get("launch_error"))

    def uncollected_message(self, job_id: str) -> str | None:
        """A job that may have launched needs a status check before any action."""
        if evidence := self.evidence(job_id):
            return (
                f"batch job {job_id} exceeded the launch wait budget and its report "
                f"has not been collected ({evidence}) -- "
                f"check it with klt sim --job-status {job_id}"
            )
        return None

    def refusals(self) -> frozenset[str]:
        """Capacity refusals of the current jobs that never finished."""
        return RETRYABLE_LAUNCH_CODES & {
            job.get("launch_error")
            for job_id, job in self.jobs.items()
            if job_id not in self.superseded
            and job["last_state"] not in BATCH_TERMINAL_STATES
        }


def _unallocated_pending(job: dict[str, Any]) -> bool:
    """Whether a retry may replace this job. A timed-out paid launch can still
    start despite a missing status."""
    return _awaiting_launch(job) and not job.get("launch_timed_out")


def _awaiting_launch(job: dict[str, Any]) -> bool:
    """Whether the launch budget applies to this job. It still does while the
    reads that settle a timed-out launch are blocked (#12638)."""
    return (
        job["last_state"] == "pending"
        and not job.get("allocation_confirmed")
        and job.get("launch_error") != LAUNCH_UNKNOWN
    )


def first_stalled(
    jobs: Iterable[tuple[str, dict[str, Any]]],
    now: float,
    budget_s: float,
    *,
    acknowledged: bool = False,
) -> str | None:
    """First active job past its launch budget. With ``acknowledged``, also one
    whose launch the fleet accepted without confirming an instance."""
    for job_id, job in jobs:
        if (
            _awaiting_launch(job)
            and not job.get("awaiting_retry")
            and not job.get("launch_queued")
            and (acknowledged or not job.get("defer_unconfirmed"))
            and now - job["since"] > budget_s
        ):
            return job_id
    return None


def replaceable(jobs: Iterable[dict[str, Any]]) -> bool:
    """Whether a retry may replace every unfinished job of a member."""
    return all(
        job["last_state"] in ("cancelled", "done") or _unallocated_pending(job)
        for job in jobs
    )


def launch_unconfirmed(job: dict[str, Any]) -> bool:
    """Whether this job's paid launch timed out and no read has settled it."""
    return job["last_state"] == "pending" and job.get("launch_error") == LAUNCH_UNKNOWN


def first_failed(
    jobs: Iterable[tuple[str, dict[str, Any]]],
) -> tuple[str, dict[str, Any]] | None:
    """First failed active job, preferring one with a structured error."""
    failed = [(key, job) for key, job in jobs if job["last_state"] == "failed"]
    for job_id, job in failed:
        if job.get("error"):
            return job_id, job["error"]
    return (failed[0][0], {}) if failed else None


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


class HeldSlot(NamedTuple):
    """The one job cited by all members left in the queue at set exit."""

    holder: int
    job_id: str
    budget: float | None
    blocked: tuple[int, ...]

    def reason(self) -> str:
        grace = (
            f" past its {self.budget:g}s grace window"
            if self.budget is not None
            else ""
        )
        return (
            f"batch job {self.job_id} of abandoned member {self.holder} held fleet "
            f"capacity{grace}. The remaining members were not submitted"
        )

    def finalize(
        self, results: list[dict[str, Any] | None], snapshot: ShardSnapshot
    ) -> None:
        """Use the stalled member's final evidence for every blocked row."""
        message = f"{self.reason()} -- {self._advice(snapshot)}"
        for index in self.blocked:
            row = results[index]
            if row and row["error"]["code"] == NOT_LAUNCHED_CODE:
                row["error"]["message"] = message

    def _advice(self, snapshot: ShardSnapshot) -> str:
        job_id = self.job_id
        if evidence := snapshot.evidence(job_id):
            return f"{evidence} -- check it with klt sim --job-status {job_id}"
        if snapshot.outstanding:
            return (
                f"check it with klt sim --job-status {job_id}. If it is still "
                f"pending, cancel it with klt sim --cancel {job_id}, then "
                "submit the request again"
            )
        return _pending_job_advice(job_id)


def _job_fields(ids: Iterable[str]) -> dict[str, Any]:
    unique = list(dict.fromkeys(ids))
    return {"job_ids": unique, "job_id": unique[0] if len(unique) == 1 else None}


def reconcile_stall(
    job_id: str,
    stalled: dict[str, Any],
    returned: dict[str, Any] | None,
    snapshot: ShardSnapshot,
) -> dict[str, Any]:
    """Prefer the worker's own result, never a file left by another run.

    A dispatch stopped by this very stall is still a refusal. A report can omit
    the job of a shard it lost, which may even finish after the worker returned,
    so every current job stays named whatever its state. Replaced attempts belong
    only in the shard history (#12160).
    """
    seen = [*stalled["job_ids"], *snapshot.jobs]
    if returned is None or (returned["error"] or {}).get("code") == NOT_LAUNCHED_CODE:
        entry = {**stalled, **_job_fields(seen), "shards": snapshot.summary(None)}
        if message := snapshot.uncollected_message(job_id):
            entry["error"] = {"code": NOT_LAUNCHED_CODE, "message": message}
        return entry

    named = returned["job_ids"]
    if returned["report"] is None:
        named, seen = [], [*named, *seen]
    current = (key for key in seen if key not in snapshot.superseded)
    entry = {
        **returned,
        **_job_fields([*named, *current]),
        "shards": snapshot.refresh(returned["shards"]),
    }
    if returned["report"] is None:
        return entry
    # The closure can replace the refusal as the reason a shard was lost.
    if codes := sorted(snapshot.refusals().union(returned.get("refused_codes", ()))):
        entry["refused_codes"] = codes
    return entry


def refresh_held(entry: dict[str, Any], snapshot: ShardSnapshot) -> dict[str, Any]:
    """Show what the slot watcher read after this member's own result."""
    entry = {**entry, "shards": snapshot.refresh(entry["shards"])}
    if (entry["error"] or {}).get("code") == NOT_LAUNCHED_CODE and snapshot.expired:
        if message := snapshot.uncollected_message(snapshot.expired):
            entry["error"] = {**entry["error"], "message": message}
    return entry
