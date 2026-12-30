"""Reading the job records of a ``klt sim`` batch report: the one rule that
finds them in either shape of ``environment.remote`` (issue #11403), and the
top-level roll-ups of a sharded report (issue #5522).

Split out of :mod:`klayout_tools.sim_batch_features` (size ratchet, #2766),
which re-exports the roll-ups and calls :func:`attach_fleet_rollups` from
its ``finalize_batch_remote``.
"""

from __future__ import annotations

from typing import Any

# --- the job records of either shape (issue #11403) ---


def job_records(remote: Any) -> list[dict[str, Any] | None]:
    """The job records of a batch report's ``environment.remote``, whichever
    shape it takes (issue #11403).

    A corner-grid ``batch`` report writes that block two ways. Unsplit, it
    *is* the job record: ``job_id``, ``state``, ``netlist_closure_verified_by``
    and the rest sit on it directly. Split -- ``remote.hosts > 1``,
    ``batch.max_units_per_job``, ``batch.job_ceiling_check: "split"`` -- it is
    a run-level object with no ``job_id`` of its own, and the records are its
    ``fleet[]`` entries. A reader written against ``fleet`` alone finds no job
    in the first shape, so it verifies nothing -- and reads as verified,
    because nothing failed.

    The rule: ``fleet`` is a list, its entries are the records, in shard
    order, a ``None`` slot kept as the shard that returned no record (a
    member that is not an object is no record either, and is ``None`` too).
    Otherwise a non-empty string ``job_id`` on the block makes it the one
    record. Otherwise there are none: an all-covered ``--resume`` reports
    ``run`` without ``fleet``, so does a collection in which no shard
    returned a block (its jobs may still be running), a deck-list split keeps
    its records under ``shards[i].remote``, and a ``local`` run has no remote
    block. No record is "nothing to verify", never "verified".

    The list is new; its entries are the report's own blocks, not copies, so
    a per-job field read from one is the report's. Read them; do not write
    them.
    """
    if not isinstance(remote, dict):
        return []
    fleet = remote.get("fleet")
    if isinstance(fleet, list):
        return [entry if isinstance(entry, dict) else None for entry in fleet]
    job_id = remote.get("job_id")
    return [remote] if isinstance(job_id, str) and job_id else []


#: ``environment.remote.run.jobs[].record_status`` (issue #12137).
RECORD_STATUS = "record_status"
RECORD_OBSERVED = "observed"
RECORD_UNKNOWN = "unknown"


def comparison_blocks(remote: dict[str, Any]) -> list[dict[str, Any]]:
    """The blocks of ``environment.remote`` a per-job comparison is written
    onto: this invocation's job records -- each ``fleet[]`` object, else the
    block itself -- and the retained records of ``run.jobs[]`` (issue #12137),
    so an earlier round's job reads as it did then. A job with no record gets
    none: there is nothing to compare."""
    fleet = remote.get("fleet")
    blocks = [remote]
    if isinstance(fleet, list):
        blocks = [entry for entry in fleet if isinstance(entry, dict)]
    run = remote.get("run")
    listed = run.get("jobs") if isinstance(run, dict) else None
    return blocks + [
        job for job in listed or () if job.get(RECORD_STATUS) == RECORD_OBSERVED
    ]


# --- sharded-report top-level roll-ups (issue #5522) ---

#: Worst-of precedence for the sharded ``runner_compatibility`` roll-up: a
#: proven skew outranks an unestablished one, which outranks an all-``match``
#: fleet. Anything a shard reports that is not one of these -- a lost
#: (``null``) shard, a block without the field, or a value a newer runner
#: invents -- folds into ``"unknown"``, so the roll-up can never read as
#: clean on evidence it does not have.
_COMPATIBILITY_RANK: tuple[str, ...] = ("mismatch", "unknown", "match")


def fleet_runner_compatibility(fleet: list[Any]) -> str:
    """Worst-of ``runner_compatibility`` across a sharded batch run's
    ``fleet[]`` (issue #5522): ``"mismatch"`` when any shard proved a skew,
    else ``"unknown"`` when any shard is lost / ``unknown`` / field-less (or
    the fleet is empty), else ``"match"``.

    Never ``None`` and never absent -- the point of the roll-up is that a
    consumer which cannot tell a missing value from ``"match"`` fails safe
    on a split run instead of recording a skewed runner as a clean one.
    """
    statuses = {
        (
            entry.get("runner_compatibility")
            if isinstance(entry, dict)
            and entry.get("runner_compatibility") in _COMPATIBILITY_RANK
            else "unknown"
        )
        for entry in fleet
    }
    if not statuses:
        return "unknown"
    return next(status for status in _COMPATIBILITY_RANK if status in statuses)


def attach_fleet_rollups(environment: dict[str, Any], backend: str) -> None:
    """Add the top-level roll-ups a sharded batch run's ``environment.remote``
    otherwise lacks (issue #5522), in place: ``job_ids`` (every non-``null``
    shard's ``job_id``, in shard order) and a worst-of
    ``runner_compatibility`` (:func:`fleet_runner_compatibility`).

    Splitting (``batch.max_units_per_job`` / ``batch.job_ceiling_check:
    "split"``, or ``remote.hosts > 1``) moves job identity *and* the
    runner-skew check inside ``fleet[]``, leaving nothing identity-bearing at
    the top level -- so a consumer written against the single-job shape read
    ``None`` for both rather than failing, on exactly the large grids where
    provenance matters most.

    Purely additive, and only on a sharded **batch** block: a single-job
    report's ``environment.remote`` is left byte-for-byte unchanged (no
    ``fleet``, no ``job_ids``), the ``fleet[]`` entries themselves are never
    touched, and the SSH ``remote`` backend -- whose ``fleet[]`` entries carry
    neither field -- is skipped. Call it where the batch
    ``environment.remote`` is finalised, beside
    :func:`~klayout_tools.sim_batch_features.attach_models_lib_comparison`.
    """
    remote_environment = environment.get("remote")
    if backend != "batch" or not isinstance(remote_environment, dict):
        return
    fleet = remote_environment.get("fleet")
    if not isinstance(fleet, list):
        return
    remote_environment["job_ids"] = [
        entry["job_id"]
        for entry in fleet
        if isinstance(entry, dict) and entry.get("job_id")
    ]
    remote_environment["runner_compatibility"] = fleet_runner_compatibility(fleet)
