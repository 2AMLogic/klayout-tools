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

import re
from datetime import datetime
from typing import Any

from ._jsonnum import is_int
from .sim_batch_contract import BATCH_TERMINAL_STATES, BATCH_WAITING_STATES
from .sim_batch_service_errors import BAD_RESPONSE_CODE, ServiceError, service_word

REQUEST_TERMINAL = ("done", "failed", "cancelled", "expired", "refused")
#: How a released attempt ends when no instance was ever started for it.
_UNPAID_ENDINGS = (None, "not_sent", "not_launched")
#: The guest states the shared collector knows. The contract leaves the
#: mirrored one free-form, so any other is replaced before it is repeated.
_GUEST_STATES = (*BATCH_WAITING_STATES, *BATCH_TERMINAL_STATES)
_UNKNOWN_GUEST_STATE = "unrecognized"
_TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,9})?Z")
_RESERVATION = re.compile(r"r-[0-9A-HJKMNP-TV-Z]{26}")
_INSTANCE = re.compile(r"i-[0-9a-f]{8,17}")
_ATTEMPT_STATES = (
    "granted",
    "launching",
    "running",
    "releasing",
    "released",
    "rejected",
    "uncertain",
)
_ATTEMPT_ENDINGS = (
    *_UNPAID_ENDINGS,
    "done",
    "failed",
    "timeout",
    "spot_reclaim",
    "cancelled",
    "lost",
)


def _matches(value: Any, pattern: re.Pattern[str]) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _valid_attempt(attempt: Any) -> bool:
    """Missing evidence is not proof that no instance was paid for. Even
    nullable fields in the request schema must be present."""
    if not isinstance(attempt, dict):
        return False
    try:
        number, instances = attempt["n"], attempt["instance_ids"]
        cost = attempt["cost_usd_micros"]
        return (
            is_int(number)
            and number > 0
            and _matches(attempt["reservation_id"], _RESERVATION)
            and attempt["state"] in _ATTEMPT_STATES
            and attempt["end_reason"] in _ATTEMPT_ENDINGS
            and attempt["refusal_class"]
            in (None, "quota", "capacity", "auth", "other", "uncertain")
            and isinstance(instances, list)
            and all(_matches(item, _INSTANCE) for item in instances)
            and all(
                value is None or _matches(value, _TIMESTAMP_RE)
                for value in (attempt["started_at"], attempt["ended_at"])
            )
            and (cost is None or (is_int(cost) and cost >= 0))
        )
    except KeyError:
        return False


def attempts(document: dict[str, Any]) -> list[dict[str, Any]]:
    """The request's attempts by number, lowest first. The contract gives the
    list no order, and which attempt was the last decides whose outputs are
    the result, so a history that does not say is refused."""
    listed = document.get("attempts")
    if not isinstance(listed, list) or not all(map(_valid_attempt, listed)):
        raise ServiceError(
            "the launch service returned an invalid attempt history",
            code=BAD_RESPONSE_CODE,
        )
    if len({a["n"] for a in listed}) != len(listed):
        raise ServiceError(
            "the launch service's list of attempts does not say which came last",
            code=BAD_RESPONSE_CODE,
        )
    return sorted(listed, key=lambda attempt: attempt["n"])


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


def released(document: dict[str, Any]) -> bool:
    """Whether the request ended unrun and holds no budget. An expired one may
    still hold it: the service closes the request first and releases its hold
    after, and shows the same expired request until it has."""
    return ended_unrun(document) and document.get("state") != "expired"


def replaceable(document: dict[str, Any]) -> bool:
    """Whether a run may submit a new job in place of the request without
    saying how it ended. Holding no budget is not enough: after the fleet's own
    verdict that it will not launch the job, a new one would buy the launch
    attempts the caller limited, so that verdict is reported first."""
    return released(document) and document.get("end_reason") not in (
        "attempts_exhausted",
        "launch_refused",
    )


def past_deadline(document: dict[str, Any]) -> bool:
    """Whether the service read the request after its queue deadline, by the
    service's own clock."""
    try:
        observed, deadline = (
            datetime.fromisoformat(str(document.get(key)).replace("Z", "+00:00"))
            for key in ("observed_at", "deadline")
        )
        return observed >= deadline
    except (ValueError, TypeError):
        return False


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


def _guest_status(mirrored: Any) -> dict[str, Any] | None:
    """The mirrored job status, limited to what the contract admits. The
    collector repeats the state in messages and reports, so free-form text --
    a signed URL above all -- must not pass for one."""
    if not isinstance(mirrored, dict):
        return None
    state, updated = mirrored.get("state"), mirrored.get("updated_at")
    status: dict[str, Any] = {
        "state": state if state in _GUEST_STATES else _UNKNOWN_GUEST_STATE
    }
    if isinstance(updated, str) and _TIMESTAMP_RE.fullmatch(updated):
        status["updated_at"] = updated
    return status


def status_document(document: dict[str, Any]) -> dict[str, Any] | None:
    """The request as the fleet's ``status.json``, for the shared collector.
    ``None`` while there is no status to read yet."""
    status = _guest_status(document.get("job_status"))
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
