"""Detect and report a stalled ``klt sim --batch-set`` job (#5324, #9993, #12638)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal, NamedTuple

from .sim_batch_refusal import LAUNCH_UNKNOWN, RETRYABLE_LAUNCH_CODES
from .sim_batch_staged import launch_evidence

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


def _job_fields(ids: Iterable[str]) -> dict[str, Any]:
    unique = list(dict.fromkeys(ids))
    return {"job_ids": unique, "job_id": unique[0] if len(unique) == 1 else None}


def reconcile_stall(
    job_id: str,
    stalled: dict[str, Any],
    returned: dict[str, Any] | None,
    shards: list[dict[str, Any]],
    unfinished: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Prefer the worker's own result, never a file left by another run.

    A dispatch stopped by this very stall is still a refusal. A report can omit
    the job of a shard it lost, so each ``unfinished`` job (active, with its
    launch evidence) stays named; cancelled and superseded ones are not in it.
    For a worker that raised without naming outstanding jobs, keep every ID.
    """
    states = {shard["job_id"]: shard["last_state"] for shard in shards}
    seen = [*stalled["job_ids"], *states]
    if (
        returned is not None
        and (returned["error"] or {}).get("code") != NOT_LAUNCHED_CODE
    ):
        entry = dict(returned)
        if returned["report"] is not None or returned["job_ids"]:
            seen = [*returned["job_ids"], *unfinished]
        if returned["report"] is not None:
            # The closure can replace the refusal as the reason a shard was lost.
            refused = RETRYABLE_LAUNCH_CODES & {
                job.get("launch_error") for job in unfinished.values()
            }
            if codes := sorted(refused.union(returned.get("refused_codes", ()))):
                entry["refused_codes"] = codes
        return {**entry, **_job_fields(seen)}

    entry = {**stalled, **_job_fields(seen), "shards": shards}
    job = unfinished.get(job_id, {"last_state": states[job_id]})
    if evidence := launch_evidence(job, job.get("launch_error")):
        message = (
            f"batch job {job_id} exceeded the launch wait budget and its report "
            f"has not been collected ({evidence}) -- "
            f"check it with klt sim --job-status {job_id}"
        )
        entry["error"] = {"code": NOT_LAUNCHED_CODE, "message": message}
    return entry
