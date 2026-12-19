"""One member of ``klt sim --batch-set``: how its report reads into its entry,
what each of its ``run`` calls is issued with, what its entry records when an
attempt raised, the member's two bounded retries, and the text rendering of
an entry and of the aggregate. Split out of :mod:`klayout_tools.sim_set` to
keep that module under the file-size ceiling, as
:mod:`klayout_tools.sim_set_runtime` is.

``--retry-interrupted`` (issue #9310) answers a member whose Spot instance
the fleet reclaimed mid-run: its poll gives up after ``batch.interrupted_grace_s``
and its unobserved units come back ``batch_job_interrupted``. The set then
re-runs that member only, through the single-request ``--resume`` path (it
re-polls the interrupted job briefly, then submits its replacement; finished
units are reused, nothing is re-billed), up to N more times with doubling
backoff. The finished members and their reports are untouched.

``--capacity-retries`` (issues #3520, #9993) answers a member the fleet
refused for capacity: one whose ``run`` raised ``batch_no_capacity`` /
``batch_concurrency_cap``, and one whose job stayed ``pending`` past the
``--wait-for-capacity`` budget -- the same refusal, seen by the set's scan
before the launch gave up. Either way the member's own worker cancels the
job left queued (the fleet's cancel verb reaches a queued job), then submits
the request again, up to N more times with doubling backoff.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import Any

from .output_lock import OutputLockError
from .sim_batch import BATCH_JOB_INTERRUPTED_CODE, BATCH_SHARDS_FILENAME
from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    CANCELLED_STATE,
)
from .sim_batch_receipt import COLLECTED_NETLIST_MISMATCH
from .sim_errors import SimError
from .sim_set_tracker import _ShardTracker

#: Refusal codes ``capacity_retries`` re-submits; every other code is terminal.
CAPACITY_CODES = frozenset({BATCH_NO_CAPACITY_CODE, BATCH_CONCURRENCY_CAP_CODE})

#: Base backoff (seconds) between capacity retries and between the
#: ``retry_interrupted`` resumes (issue #9310); doubles per attempt.
CAPACITY_RETRY_BACKOFF_S = 5.0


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


def _with_member_capacity_retries(
    run_kwargs: dict[str, Any], count: int | None
) -> dict[str, Any]:
    """``run_kwargs`` with each member's own capacity-retry pass count set to
    the caller's explicit ``count`` (issue #9725); unchanged when ``None``."""
    return run_kwargs if count is None else {**run_kwargs, "capacity_retries": count}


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


def cancel_stalled_job(path: str, job_id: str) -> None:
    """Withdraw ``job_id`` for the member at ``path`` the way ``klt sim
    <request> --cancel <job id>`` does (issue #9993): the fleet's cancel verb
    reaches a job that is still queued (2am#8954) and marks it
    ``cancelled``, so no later launch can create an instance. The member's
    own request supplies the bucket / region / profile resolution, so a job
    is cancelled against the store it was submitted to. Raises
    :class:`SimError` when the fleet refuses."""
    from .sim import load_request  # deferred: the orchestrator stays off this import
    from .sim_batch_cancel import cancel_job

    cancel_job(load_request(path), job_id)


def resubmit(
    tracker: _ShardTracker,
    exc: BaseException,
    limit: int,
    path: str,
    budget_s: float | None,
    cancel: Callable[[str, str], Any],
) -> float | None:
    """Issue #9993 (with #3520): spend one of ``limit``
    ``--capacity-retries`` passes on a member whose ``run`` raised ``exc``,
    and return the backoff to sleep before its fresh submit -- or ``None``
    when the member is not re-submitted (see
    :meth:`_ShardTracker.capacity_retry
    <klayout_tools.sim_set_tracker._ShardTracker.capacity_retry>`): another
    kind of failure ends it, no pass is left, or the set has closed it.

    ``budget_s`` is the set's launch budget, printed when the jobs the
    re-submit cancels are the ones that stayed ``pending`` past it."""
    code = getattr(exc, "code", None)
    stalled, spent = tracker.capacity_retry(limit, code in CAPACITY_CODES)
    if spent is None:
        return None
    backoff = CAPACITY_RETRY_BACKOFF_S * 2 ** (spent - 1)
    _announce_capacity_retry(path, stalled, code, budget_s, spent, limit, backoff)
    for job_id in stalled:
        try:
            cancel(path, job_id)
        except Exception as refusal:  # a refused cancel must not stop the re-submit
            print(
                f"klt sim: {path}: could not cancel batch job {job_id} ({refusal}); "
                f"it stays queued -- cancel it with klt sim --cancel {job_id}",
                file=sys.stderr,
                flush=True,
            )
        else:
            tracker.on_state(job_id, CANCELLED_STATE)
    return backoff


def _announce_capacity_retry(
    path: str,
    job_ids: list[str],
    code: str | None,
    budget_s: float | None,
    used: int,
    limit: int,
    backoff_s: float,
) -> None:
    """One stderr line per ``--capacity-retries`` re-submit (issues #3520,
    #9993; stdout carries the JSON report): why the member is re-submitted,
    the jobs cancelled first and the backoff before the fresh submit."""
    if job_ids and budget_s is not None:
        reason = (
            f"batch job {', '.join(job_ids)} did not launch within "
            f"{budget_s:g}s (still pending)"
        )
    else:
        reason = f"launch refused ({code})"
    cancel = f"cancelling {', '.join(job_ids)} and " if job_ids else ""
    print(
        f"klt sim: {path}: {reason}; {cancel}re-submitting the member "
        f"(retry {used} of {limit}) in {backoff_s:g}s",
        file=sys.stderr,
        flush=True,
    )


def shard_text_lines(entry: dict[str, Any]) -> list[str]:
    """Text-mode per-shard summary lines for one request entry."""
    return [
        f"    shard {sh['job_id']}: {sh['last_state']}  "
        f"interrupted_observations={sh['interrupted_observations']}"
        + (f" ({sh['error']['message']})" if "error" in sh else "")
        for sh in entry.get("shards") or ()
    ]


def print_set_text(report: dict) -> None:
    if report.get("dry_run"):
        print("dry run: every member passed preflight; nothing was submitted")
    print(
        f"status: {report['status']}  requests: {report['request_count']}  "
        f"submitted: {report['submitted']}  refused: {report['refused']}  "
        f"max_in_flight: {report['max_in_flight']}"
    )
    for entry in report["requests"]:
        line = f"  {entry['request']}  [{entry['status']}]"
        if entry["job_ids"]:
            line += f"  job={','.join(entry['job_ids'])}"
        error = entry["error"]
        if error:
            line += f"  {error['code'] or 'error'}: {error['message']}"
        if entry.get("interrupted_retries"):
            line += f"  interrupted_retries={entry['interrupted_retries']}"
        if entry.get("capacity_retries"):
            line += f"  capacity_retries={entry['capacity_retries']}"
        print("\n".join([line, *shard_text_lines(entry)]))
