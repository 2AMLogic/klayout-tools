"""The fleet's launch and completion records of a batch job, read as
estimated instance time (issue #12524).

Every launch of a job opens ``<records>/<job-id>/start-<stamp>.json`` and the
fleet's reconciliation closes it with ``end-start-<stamp>.json``, whose
``wall_clock_sec`` is the span from that launch request to the worker's last
status write and whose optional ``estimated_cost_usd`` prices it
(``2AMLogic/2am``, ``infra/aws/batch-fleet.md`` §"Which side emits the
completion record"). This module turns a downloaded ledger into attempts,
a job's attempts into its block, and several jobs' blocks into a roll-up.
:mod:`klayout_tools.sim_batch_instance_time` reads the ledger and writes the
result onto a report.

- **One attempt is one launch record.** A Spot relaunch is a second
  ``start``; a job's time is the sum over its attempts, a run's the sum over
  its jobs, each job counted once however often a report names it.
- **Unknown is never zero.** An attempt without a valid completion record
  of its own -- not written yet, unreadable, malformed, or naming another
  job -- has an unknown time. A total that misses one is ``null``, and the
  subtotal beside it says ``partial``.
- **Nothing identifying.** Only durations, amounts, the launch request time
  and the fleet's outcome label are copied: no instance, image or bucket.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from ._jsonnum import is_finite_number
from .sim_batch_contract import BATCH_TERMINAL_STATES

#: The report field, on a job's block and on the roll-up over several.
FIELD = "instance_time"
#: Where every reported second comes from.
SOURCE = "fleet_completion_record"
#: What the fleet measures: launch request to the worker's last status write.
BASIS = "launch_request_to_last_worker_status"
#: The currency of the fleet's ``estimated_cost_usd``.
CURRENCY = "USD"

COMPLETE, PARTIAL, UNKNOWN = "complete", "partial", "unknown"
#: An attempt's status: a valid completion record, one that says no instance
#: ever existed, or neither.
RECORDED, NO_INSTANCE = "recorded", "no_instance"

#: Outcomes the fleet closes a launch with when it failed before any instance
#: existed: the pairs it keeps out of a job's paid-launch count.
_NO_INSTANCE_OUTCOMES = frozenset({"no_capacity", "launch_failed", "iam_refused"})

#: A ledger is a handful of small objects; more is not one this reads.
_MAX_ATTEMPTS = 64
_MAX_RECORD_BYTES = 64 * 1024
_MAX_SECONDS = 10**8
_MAX_INSTANCES = 10**4
_MAX_COST = 10**9

_STAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
_START_NAME = re.compile(rf"start-({_STAMP})\.json")
_END_NAME = re.compile(rf"end-start-({_STAMP})\.json")
_OUTCOME = re.compile(r"[A-Za-z0-9._-]{1,64}")


# --- one record ---


def _number(value: Decimal) -> int | float:
    return int(value) if value == value.to_integral_value() else float(value)


def _finite(value: Any, limit: int) -> Decimal | None:
    """``value`` as a decimal when it is a JSON number in ``[0, limit]``."""
    if not is_finite_number(value):
        return None
    number = Decimal(repr(value))
    return number if 0 <= number <= limit else None


def _total(amounts: Sequence[Any]) -> int | float | None:
    """The exact sum of ``amounts``; ``None`` when there are none."""
    if not amounts:
        return None
    return _number(sum((Decimal(repr(a)) for a in amounts), Decimal(0)))


def _load(path: str, event: str) -> dict[str, Any] | None:
    """The record at ``path`` when it is a JSON object of ``event``."""
    try:
        with open(path, "rb") as handle:
            raw = handle.read(_MAX_RECORD_BYTES + 1)
        if len(raw) > _MAX_RECORD_BYTES:
            return None
        record = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict) or record.get("event") != event:
        return None
    return record


def _unknown_attempt(stamp: str, reason: str) -> dict[str, Any]:
    return {
        "launch_requested_at": stamp,
        "status": UNKNOWN,
        "reason": reason,
        "estimated_instance_seconds": None,
        "instances": None,
        "outcome": None,
        "estimated_cost_usd": None,
    }


def _launch_count(job_id: str, start_path: str | None) -> int | str:
    """The instances ``job_id``'s launch record counts, or the reason the
    record cannot be used."""
    if start_path is None:
        return "launch_record_missing"
    start = _load(start_path, "start")
    if start is None:
        return "launch_record_malformed"
    if start.get("job_id") != job_id:
        return "record_names_another_job"
    count = start.get("instances", 1)
    if type(count) is not int or not 1 <= count <= _MAX_INSTANCES:
        return "launch_record_malformed"
    return count


def _completion(job_id: str, end_path: str | None) -> dict[str, Any] | str:
    """``job_id``'s completion record, or the reason there is none to use."""
    if end_path is None:
        return "completion_record_pending"
    end = _load(end_path, "end")
    if end is None:
        return "completion_record_malformed"
    if end.get("job_id") != job_id:
        return "record_names_another_job"
    return end


def _measured(end: dict[str, Any], outcome: str | None, count: int) -> dict[str, Any]:
    """What a completion record says of its launch's time and cost."""
    if outcome in _NO_INSTANCE_OUTCOMES:
        # The fleet's own verdict that nothing launched: a known zero.
        return {
            "status": NO_INSTANCE,
            "reason": None,
            "estimated_instance_seconds": 0,
            "estimated_cost_usd": 0,
        }
    if "wall_clock_sec" not in end:
        return {"reason": "completion_record_without_duration"}
    # A zero span is what the fleet omits: it is no measurement.
    span = _finite(end["wall_clock_sec"], _MAX_SECONDS)
    if not span:
        return {"reason": "completion_record_malformed"}
    cost = _finite(end.get("estimated_cost_usd"), _MAX_COST)
    return {
        "status": RECORDED,
        "reason": None,
        "estimated_instance_seconds": _number(span * count),
        "estimated_cost_usd": None if cost is None else _number(cost),
    }


def _attempt(
    job_id: str, stamp: str, start_path: str | None, end_path: str | None
) -> dict[str, Any]:
    """One launch of ``job_id``: its time when both of its records are valid
    and its own, unknown -- with the reason -- otherwise."""
    count = _launch_count(job_id, start_path)
    if isinstance(count, str):
        return _unknown_attempt(stamp, count)
    end = _completion(job_id, end_path)
    if isinstance(end, str):
        return _unknown_attempt(stamp, end)
    outcome = end.get("outcome")
    if not isinstance(outcome, str) or not _OUTCOME.fullmatch(outcome):
        outcome = None
    return {
        **_unknown_attempt(stamp, ""),
        "instances": count,
        "outcome": outcome,
        **_measured(end, outcome, count),
    }


# --- one job ---


def _cost(status: str, priced: Sequence[Any], every: bool) -> dict[str, Any]:
    """The ``estimated_cost`` block over ``priced`` amounts: ``complete``
    only when the time is and ``every`` counted amount is known."""
    total = _total([amount for amount in priced if amount is not None])
    if status == COMPLETE and every:
        cost_status = COMPLETE
    else:
        cost_status = UNKNOWN if total is None else PARTIAL
    return {
        "status": cost_status,
        "amount": total if cost_status == COMPLETE else None,
        "known_amount": total,
        "currency": CURRENCY,
    }


def unknown_job(reason: str) -> dict[str, Any]:
    """A job's block when its ledger could not be read at all."""
    return {
        "status": UNKNOWN,
        "reason": reason,
        "estimated_instance_seconds": None,
        "known_instance_seconds": None,
        "source": SOURCE,
        "basis": BASIS,
        "attempt_count": None,
        "unknown_attempts": None,
        "attempts": None,
        "estimated_cost": _cost(UNKNOWN, (), False),
    }


def summarize_job(attempts: list[dict[str, Any]], state: Any) -> dict[str, Any]:
    """A job's block from the attempts its ledger lists. ``state`` is the
    job's last observed state: a job that is not terminal can be launched
    again, so its recorded attempts are a subtotal."""
    if not attempts:
        return {
            **unknown_job("no_launch_record"),
            "attempt_count": 0,
            "unknown_attempts": 0,
            "attempts": [],
        }
    counted = [a for a in attempts if a["status"] != UNKNOWN]
    missing = [a for a in attempts if a["status"] == UNKNOWN]
    reason = missing[0]["reason"] if missing else None
    if not counted:
        status = UNKNOWN
    elif missing:
        status = PARTIAL
    elif state not in BATCH_TERMINAL_STATES:
        status, reason = PARTIAL, "job_not_terminal"
    else:
        status = COMPLETE
    known = _total([a["estimated_instance_seconds"] for a in counted])
    return {
        "status": status,
        "reason": reason,
        "estimated_instance_seconds": known if status == COMPLETE else None,
        "known_instance_seconds": known,
        "source": SOURCE,
        "basis": BASIS,
        "attempt_count": len(attempts),
        "unknown_attempts": len(missing),
        "attempts": attempts,
        "estimated_cost": _cost(
            status,
            [a["estimated_cost_usd"] for a in counted],
            all(a["estimated_cost_usd"] is not None for a in counted),
        ),
    }


def ledger_attempts(job_id: str, directory: str) -> list[dict[str, Any]] | None:
    """The attempts the downloaded ledger under ``directory`` lists, oldest
    first; ``None`` when it holds more than a ledger this reads."""
    starts: dict[str, str] = {}
    ends: dict[str, str] = {}
    for name in os.listdir(directory):
        for pattern, found in ((_START_NAME, starts), (_END_NAME, ends)):
            match = pattern.fullmatch(name)
            if match:
                found[match.group(1)] = os.path.join(directory, name)
    stamps = sorted(starts.keys() | ends.keys())
    if len(stamps) > _MAX_ATTEMPTS:
        return None
    return [
        _attempt(job_id, stamp, starts.get(stamp), ends.get(stamp)) for stamp in stamps
    ]


# --- one job's reading, kept between invocations ---


def reading_of(block: Any) -> dict[str, Any] | None:
    """The job's own reading on ``block``, a reported or a retained one;
    ``None`` when it has none, when what it has is a roll-up over several
    jobs, or when it is not a reading this can sum."""
    reading = block.get(FIELD) if isinstance(block, dict) else None
    if not isinstance(reading, dict) or not unknown_job("").keys() <= reading.keys():
        return None
    cost = reading["estimated_cost"]
    if (
        not isinstance(cost, dict)
        or not _cost(UNKNOWN, (), False).keys() <= cost.keys()
    ):
        return None
    for status, amount in (
        (reading["status"], reading["known_instance_seconds"]),
        (cost["status"], cost["known_amount"]),
    ):
        if not (status != COMPLETE if amount is None else is_finite_number(amount)):
            return None
    return reading


def better_reading(
    new: dict[str, Any] | None, kept: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The one of two readings of a job to go by: the newer, unless it knows
    nothing and the kept one does. A record the ledger held stays true."""
    if new is None or kept is None:
        return new or kept
    return kept if new["status"] == UNKNOWN != kept["status"] else new


# --- several jobs ---


def summed_readings(total: Any) -> dict[str, dict[str, Any] | None]:
    """The reading of each job a roll-up lists (:func:`summarize_jobs`), by job
    id; ``None`` for one whose entry is not a reading. Empty for anything else."""
    jobs = total.get("jobs") if isinstance(total, dict) else None
    shared = {"source": SOURCE, "basis": BASIS}
    return {
        job["job_id"]: reading_of(
            {FIELD: {**shared, **{k: v for k, v in job.items() if k != "job_id"}}}
        )
        for job in (jobs if isinstance(jobs, list) else [])
        if isinstance(job, dict) and isinstance(job.get("job_id"), str)
    }


def summarize_jobs(
    jobs: Sequence[tuple[str, dict[str, Any]] | None], *, covered: bool = True
) -> dict[str, Any]:
    """The roll-up over ``jobs`` -- ``(job_id, block)`` in report order, a
    position without a job ``None`` and kept. Each job id counts once.
    ``covered`` is false when a job may be missing from the list: the sum is
    then no total, whatever the listed jobs say."""
    unique = dict(job for job in jobs if job is not None)
    whole = (
        covered
        and bool(jobs)
        and all(job is not None and job[1]["status"] == COMPLETE for job in jobs)
    )
    known = _total(
        [
            block["known_instance_seconds"]
            for block in unique.values()
            if block["known_instance_seconds"] is not None
        ]
    )
    status = COMPLETE if whole else UNKNOWN if known is None else PARTIAL
    costs = [block["estimated_cost"] for block in unique.values()]
    return {
        "status": status,
        "estimated_instance_seconds": known if whole else None,
        "known_instance_seconds": known,
        "source": SOURCE,
        "basis": BASIS,
        "job_count": len(jobs),
        "incomplete_jobs": sum(
            job is None or job[1]["status"] != COMPLETE for job in jobs
        ),
        "jobs": [
            None
            if job is None
            else {
                "job_id": job[0],
                **{k: v for k, v in job[1].items() if k not in ("source", "basis")},
            }
            for job in jobs
        ],
        "estimated_cost": _cost(
            status,
            [cost["known_amount"] for cost in costs],
            all(cost["status"] == COMPLETE for cost in costs),
        ),
    }
