"""One member of ``klt sim --batch-set``: how its report reads into its entry,
what each of its ``run`` calls is issued with, what its entry records when an
attempt raised, and the ``--retry-interrupted`` resume (issue #9310). Split
out of :mod:`klayout_tools.sim_set` to keep that module under the file-size
ceiling, as :mod:`klayout_tools.sim_set_runtime` is.

``--retry-interrupted`` answers a member whose Spot instance the fleet
reclaimed mid-run: its poll gives up after ``batch.interrupted_grace_s`` and
its unobserved units come back ``batch_job_interrupted``. The set then re-runs
that member only, through the single-request ``--resume`` path (it re-polls
the interrupted job briefly, then submits its replacement; finished units are
reused, nothing is re-billed), up to N more times with doubling backoff. The
finished members and their reports are untouched.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from .output_lock import OutputLockError
from .sim_batch import BATCH_JOB_INTERRUPTED_CODE, BATCH_SHARDS_FILENAME
from .sim_batch_receipt import COLLECTED_NETLIST_MISMATCH
from .sim_errors import SimError


def client_interrupted(report: dict[str, Any]) -> bool:
    """Whether the *client* stopped this member (Ctrl-C/SIGTERM), as opposed
    to a shard that really failed."""
    env = report.get("environment") or {}
    remote = env.get("remote") or {}
    return bool(env.get("interrupted") or remote.get("interrupted"))


def job_ids(report: dict[str, Any]) -> list[str]:
    """The job ids a member's report names (several for a sharded request)."""
    remote = (report.get("environment") or {}).get("remote") or {}
    fleet = remote.get("fleet")
    blocks = fleet if isinstance(fleet, list) else [remote]
    return [b["job_id"] for b in blocks if isinstance(b, dict) and b.get("job_id")]


def entry_exit_code(status: str) -> int:
    """The exit code a single ``klt sim`` would have returned for ``status``."""
    if status in {"error", "not_checked", "inconclusive"}:
        return 4
    if status == "fail":
        return 3
    return 0


def collected_fields(
    report: dict[str, Any],
    shards: list[dict[str, Any]],
    report_path: str,
    portable_base: str | None,
) -> dict[str, Any]:
    """The fields of an entry whose member's ``run`` returned ``report``:
    its status and exit code, the job ids it names, the path of the report
    written for it (relative to ``portable_base`` under ``--portable-paths``),
    and -- only when true -- ``interrupted``, for a member the client
    stopped."""
    ids = job_ids(report)
    fields: dict[str, Any] = {
        "status": report["status"],
        "exit_code": entry_exit_code(report["status"]),
        "job_id": ids[0] if len(ids) == 1 else None,
        "job_ids": ids,
        "report": os.path.relpath(report_path, portable_base)
        if portable_base is not None
        else report_path,
        "shards": shards,
    }
    if client_interrupted(report):
        fields["interrupted"] = True
    return fields


def collect_partial_attach(directory: str, collect_partial: bool) -> dict[str, Any]:
    """Issue #5014: the ``--attach <batch-shards.json> --collect-partial``
    keyword arguments for a member whose directory already holds a shard map
    -- it is then collected, never relaunched; ``{}`` otherwise."""
    shard_map = os.path.join(directory, BATCH_SHARDS_FILENAME)
    if not (collect_partial and os.path.isfile(shard_map)):
        return {}
    return {"attach_job_id": shard_map, "collect_partial": True}


def attempt_kwargs(
    attach: dict[str, Any], run_kwargs: dict[str, Any], resuming: bool
) -> dict[str, Any]:
    """The keyword arguments of one ``run`` call: the set's own plus either
    the ``--collect-partial`` attach of a fresh member, or ``resume=True`` for
    the retry of an interrupted one (issue #9310) -- never both."""
    if resuming:
        return {**run_kwargs, "resume": True}
    return {**attach, **run_kwargs}


def raised_fields(exc: BaseException) -> tuple[int, dict[str, Any]]:
    """``(exit_code, error)`` for an entry whose attempt raised ``exc``."""
    if isinstance(exc, (SimError, OutputLockError)):
        code = getattr(exc, "code", None)
        return (4 if code == COLLECTED_NETLIST_MISMATCH else 1), {
            "message": str(exc),
            "code": code,
        }
    return 1, {"message": f"{type(exc).__name__}: {exc}", "code": None}


def resume_due(report: dict[str, Any], used: int, limit: int) -> bool:
    """Whether a member whose ``run`` returned ``report`` is owed a
    ``--retry-interrupted`` resume (issue #9310): the fleet reclaimed its
    Spot instance and the client waited the grace out -- every unobserved
    unit carries a ``batch_job_interrupted`` diagnostic, in ``corners[]`` of a
    corner report or ``units[]`` of a deck or command report -- the client
    itself was not interrupted, and fewer than ``limit`` retries have been
    used."""
    codes = {
        diagnostic.get("code")
        for key in ("corners", "units")
        if isinstance(report.get(key), list)
        for row in report[key]
        if isinstance(row, dict) and isinstance(row.get("diagnostics"), list)
        for diagnostic in row["diagnostics"]
        if isinstance(diagnostic, dict)
    }
    return (
        used < limit
        and BATCH_JOB_INTERRUPTED_CODE in codes
        and not client_interrupted(report)
    )


def announce_resume(path: str, used: int, limit: int, backoff_s: float) -> None:
    """One stderr line per resume (stdout carries the JSON report)."""
    print(
        f"klt sim: {path}: job interrupted (Spot reclaimed); resuming member "
        f"(retry {used} of {limit}) in {backoff_s:g}s",
        file=sys.stderr,
        flush=True,
    )
