"""What a launch-service request document says happened (Stage 1, sections
15.3, 15.7 and 15.8). Every decision the ``batch-service`` client takes from
one is made here, so that staging, replay, polling and collection agree:

* **was an attempt paid for?** An attempt is paid once an instance is known
  for it. ``attempts[]`` records that; the mirrored job status may be missing
  and the request's own state does not say. A paid request is not withdrawn
  when a wait runs out, and not replaced by a new one while it can still run;
* **is it over?** Only the request's state says so. The guest can finish while
  its instance still runs, and the launcher can give a queued request back;
* **how did it end?** The service decides, and its decision outranks whatever
  the guest last reported: an owner's cancel stands even if the job finished.
"""

from __future__ import annotations

from typing import Any

from .sim_batch_contract import BATCH_TERMINAL_STATES
from .sim_batch_service_errors import service_word

REQUEST_TERMINAL = ("done", "failed", "cancelled", "expired", "refused")
#: How a released attempt ends when no instance was ever started for it.
_UNPAID_ENDINGS = (None, "not_sent", "not_launched")


def attempts(document: dict[str, Any]) -> list[dict[str, Any]]:
    listed = document.get("attempts")
    if not isinstance(listed, list):
        return []
    return [attempt for attempt in listed if isinstance(attempt, dict)]


def paid_attempts(document: dict[str, Any]) -> list[dict[str, Any]]:
    """The attempts an instance was started for, oldest first."""
    return [
        attempt
        for attempt in attempts(document)
        if attempt.get("instance_ids")
        or (
            attempt.get("state") == "released"
            and attempt.get("end_reason") not in _UNPAID_ENDINGS
        )
    ]


def ended(document: dict[str, Any]) -> bool:
    return document.get("state") in REQUEST_TERMINAL


def launched(document: dict[str, Any]) -> bool:
    """Whether an instance was ever started for the request's job."""
    return (
        bool(paid_attempts(document))
        or isinstance(document.get("job_status"), dict)
        or document.get("state") == "done"
        or document.get("end_reason") in ("done", "failed", "timeout")
    )


def ended_unrun(document: dict[str, Any]) -> bool:
    return ended(document) and not launched(document)


def may_hide_an_admission(document: dict[str, Any]) -> bool:
    """Whether a newer admission of this id can hold budget although this
    document does not show it. The service admits an expired or refused
    request again when it is sent again, and the write that would show so can
    be lost. Only sending the same body again settles it."""
    return document.get("state") in ("expired", "refused") and not launched(document)


def failed_by_its_own_exit(document: dict[str, Any]) -> bool:
    """Whether the service closed the request on the job's own failure, which
    a ``klt sim`` that found a failing corner also causes."""
    return document.get("state") == "failed" and document.get("end_reason") == "failed"


def _decided_state(document: dict[str, Any]) -> str:
    """The ``status.json`` state an ended request stands for."""
    state = document.get("state")
    if state in ("done", "cancelled"):
        return str(state)
    return "timeout" if document.get("end_reason") == "timeout" else "failed"


def status_document(document: dict[str, Any]) -> dict[str, Any] | None:
    """The request as the fleet's ``status.json``, for the shared collector.
    ``None`` while there is no status to read yet."""
    mirrored = document.get("job_status")
    status = dict(mirrored) if isinstance(mirrored, dict) else None
    if ended(document):
        decided = _decided_state(document)
        if status is not None and status.get("state") == decided:
            return status
        reason = service_word(document.get("end_reason") or document.get("state"))
        return {
            **(status or {}),
            "state": decided,
            "detail": f"the launch service ended the request ({reason})",
        }
    if document.get("state") == "queued":
        # A reclaimed job waits for its next attempt as `batch`'s does, and
        # the last attempt's mirror says nothing about that.
        return {**(status or {}), "state": "interrupted"}
    if status is not None and status.get("state") in BATCH_TERMINAL_STATES:
        # A finished guest can still be awaiting termination. The service
        # cannot offer the final attempt's outputs until the request ends.
        status["state"] = "running"
    return status
