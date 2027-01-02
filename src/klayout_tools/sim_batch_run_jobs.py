"""Per-job records of one ``batch`` run across its dispatch rounds (issue
#12137).

``environment.remote.fleet[]`` describes the invocation that wrote the report.
So that a ``--resume`` report can also describe earlier rounds' jobs, each
job's record is kept on its run-history row when it is observed
(:func:`retain`) and listed from there as ``environment.remote.run.jobs[]``
(:func:`listing`). Nothing is reconstructed: a job with no kept record says so.

Split out of :mod:`klayout_tools.sim_batch_history`."""

from __future__ import annotations

import copy
from collections import Counter
from typing import Any

from .sim_batch_corner_jobs import JOB_ID_FIELD
from .sim_batch_features import REMOTE_DIAGNOSTIC_KEYS
from .sim_batch_fleet_rollups import (
    RECORD_OBSERVED,
    RECORD_STATUS,
    RECORD_UNKNOWN,
    job_records,
)
from .sim_batch_instance_records import FIELD, better_reading, reading_of
from .sim_batch_resume import _corner_ran

#: A history row's retained job record.
RECORD = "record"

#: Keys of a single job's ``environment.remote`` that are about the run or the
#: report, not about that job.
_NOT_JOB_FIELDS = frozenset(
    {"run", "fleet", "job_ids", "unrun_units", "resumable", "shard_map"}
    | set(REMOTE_DIAGNOSTIC_KEYS)
)

#: What :func:`listing` adds to a job's record.
_LISTED_ONLY = frozenset(
    {RECORD_STATUS, "contributed_units", "launched_at", "terminal_states"}
)

#: What a job with no retained record reports: every value unknown.
_UNKNOWN_RECORD: dict[str, Any] = {
    "state": None,
    "runner_klt_version": None,
    "runner_compatibility": "unknown",
    "client_submitted_at": None,
    "client_launched_at": None,
    "client_status_terminal_at": None,
    "client_collected_at": None,
    "corner_ids": None,
    "worker_environment": None,
}


def retain(row: dict[str, Any], observed: dict[str, Any]) -> None:
    """Keep ``observed`` -- a job's ``fleet[]`` entry, or a single job's block
    -- on its history ``row``. Call it before the report's comparisons are
    written onto the block.

    The round that collected a job's outputs is its record; a later look adds
    nothing. Until then a newer observation replaces an older one, except
    where it knows less: a re-attach never sees the submit or launch time.

    The instance time is the exception (issue #12524). The fleet may write
    it after the collection, so a later reading counts at any time. Only the
    job's own is kept, never a roll-up a single job's block carries."""
    record = {k: v for k, v in observed.items() if k not in _NOT_JOB_FIELDS}
    prior = row.get(RECORD)
    record.pop(FIELD, None)
    kept = reading_of(prior) or reading_of(row)
    reading = better_reading(reading_of(observed), kept)
    if reading is not None:
        record[FIELD] = copy.deepcopy(reading)
    if isinstance(prior, dict):
        if prior.get("client_collected_at"):
            if reading is not None:
                prior[FIELD] = record[FIELD]
            return
        # Re-reading the same state later is the same observation.
        if prior.get("state") == record.get("state"):
            if prior.get("client_status_terminal_at"):
                record.pop("client_status_terminal_at", None)
        record = {**prior, **{k: v for k, v in record.items() if v is not None}}
    row[RECORD] = copy.deepcopy(record)


def keep_reading(row: dict[str, Any], reading: dict[str, Any]) -> None:
    """Keep a later instance-time ``reading`` of ``row``'s job (issue #12613).
    A reading is no record of the job: one without a record keeps it beside,
    and stays ``record_status: "unknown"``."""
    record = row.get(RECORD)
    target = record if isinstance(record, dict) else row
    target[FIELD] = copy.deepcopy(reading)


def restored(listed: dict[str, Any]) -> dict[str, Any]:
    """The history row a ``run.jobs[]`` entry was listed from, for a run whose
    history no longer has it (issue #12613): the inverse of :func:`listing`."""
    row: dict[str, Any] = {
        "job_id": listed["job_id"],
        "launched_at": listed.get("launched_at"),
        "terminal_states": listed.get("terminal_states"),
        # A job no unit names is listed for its launch alone.
        "launched": not listed.get("contributed_units"),
    }
    if listed.get(RECORD_STATUS) == RECORD_OBSERVED:
        row[RECORD] = {k: v for k, v in listed.items() if k not in _LISTED_ONLY}
    elif (reading := reading_of(listed)) is not None:
        row[FIELD] = reading
    return row


def _named_units(corners: list[dict[str, Any]]) -> tuple[Counter[str], int]:
    """``(units each job ran, units that ran under no named job)``."""
    ran = [corner for corner in corners if _corner_ran(corner)]
    named = Counter(
        corner[JOB_ID_FIELD]
        for corner in ran
        if isinstance(corner.get(JOB_ID_FIELD), str)
    )
    return named, len(ran) - sum(named.values())


def names_unobserved_job(corners: list[dict[str, Any]], remote: dict[str, Any]) -> bool:
    """Whether a unit ran under a job this invocation has no record of."""
    observed = {job.get("job_id") for job in job_records(remote) if job}
    return bool(_named_units(corners)[0].keys() - observed)


def listing(
    rows: dict[str, dict[str, Any]], corners: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int]:
    """``(run.jobs, run.unattributed_units)``: every job with launch evidence
    or named by a unit that ran, once each, in the order first observed."""
    named, unattributed = _named_units(corners)
    ids = [j for j, row in rows.items() if row.get("launched") is True or j in named]
    ids += [job_id for job_id in named if job_id not in rows]
    jobs = []
    for job_id in ids:
        row = rows.get(job_id, {})
        record, status = row.get(RECORD), RECORD_OBSERVED
        if not isinstance(record, dict):
            reading = reading_of(row)
            record = _UNKNOWN_RECORD | ({FIELD: reading} if reading else {})
            status = RECORD_UNKNOWN
        jobs.append(
            {
                **copy.deepcopy(record),
                "job_id": job_id,
                RECORD_STATUS: status,
                # With unnamed units about, "none" cannot be said of a job.
                "contributed_units": named[job_id] or (None if unattributed else 0),
                "launched_at": row.get("launched_at"),
                "terminal_states": dict(row.get("terminal_states", {})),
            }
        )
    return jobs, unattributed
