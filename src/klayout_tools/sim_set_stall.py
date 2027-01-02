"""Detect and report a stalled ``klt sim --batch-set`` job (#5324, #9993, #12638)."""

from __future__ import annotations

from typing import Any, Literal, NamedTuple

from .sim_batch_refusal import LAUNCH_UNKNOWN

#: Issue #5324: a member whose job was accepted but never left ``pending``
#: within the ``capacity_wait_s`` budget is reported, not waited on forever.
NOT_LAUNCHED_CODE = "not_launched"

RetrySignal = Literal["launch_refusal", "reported_refusal", "poll_timeout"]


class _Stall(NamedTuple):
    job_id: str
    held: bool
    failure: tuple[str, dict[str, Any]] | None


def _unallocated_pending(job: dict[str, Any]) -> bool:
    """A timed-out paid launch can still start despite a missing status."""
    return (
        job["last_state"] == "pending"
        and not job.get("allocation_confirmed")
        and job.get("launch_error") != LAUNCH_UNKNOWN
    )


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


def held_slot_message(
    job_id: str, index: int, budget: float | None, *, outstanding: bool
) -> str:
    """Explain why the set could not submit the remaining members."""
    grace = f" past its {budget:g}s grace window" if budget is not None else ""
    state = "still pending"
    advice = _pending_job_advice(job_id)
    if outstanding:
        state = "still outstanding"
        advice = (
            f"check it with klt sim --job-status {job_id}. If it is still "
            f"pending, cancel it with klt sim --cancel {job_id}, then "
            "submit the request again"
        )
    return (
        f"batch job {job_id} of abandoned member {index} is {state}{grace}; "
        "not submitting the remaining members while it holds fleet "
        f"capacity -- {advice}"
    )


def reconcile_stall(
    job_id: str,
    stalled: dict[str, Any],
    returned: dict[str, Any] | None,
    shards: list[dict[str, Any]],
) -> dict[str, Any]:
    """Prefer the worker's own result, never a file left by another run.

    A dispatch stopped by this very stall is still a refusal. For a worker
    that raised without naming outstanding jobs, keep the recovery IDs.
    """
    states = {shard["job_id"]: shard["last_state"] for shard in shards}
    ids = list(dict.fromkeys([*stalled["job_ids"], *states]))
    job_fields = {"job_ids": ids, "job_id": ids[0] if len(ids) == 1 else None}
    if (
        returned is not None
        and (returned["error"] or {}).get("code") != NOT_LAUNCHED_CODE
    ):
        if returned["report"] is None and not returned["job_ids"]:
            return {**returned, **job_fields}
        return returned

    entry = {**stalled, **job_fields, "shards": shards}
    state = states[job_id]
    if state != "pending":
        message = (
            f"batch job {job_id} exceeded the launch wait budget and its report "
            f"has not been collected (last state: {state}) -- "
            f"check it with klt sim --job-status {job_id}"
        )
        entry["error"] = {"code": NOT_LAUNCHED_CODE, "message": message}
    return entry
