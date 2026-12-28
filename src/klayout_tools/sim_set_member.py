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
job left queued (the fleet must confirm a queued-only withdrawal), then submits
the unfinished units again, up to N more times with doubling backoff. A member
that stops waiting for good names on stderr the job it leaves on the fleet
(:mod:`klayout_tools.sim_batch_staged`, issue #11334).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from ._broken_pipe import print_diagnostic
from .output_lock import OutputLockError
from .sim_batch import BATCH_JOB_INTERRUPTED_CODE, BATCH_SHARDS_FILENAME
from .sim_batch_contract import (
    BATCH_CONCURRENCY_CAP_CODE,
    BATCH_NO_CAPACITY_CODE,
    BATCH_POLL_TIMEOUT_CODE,
    CANCELLED_STATE,
)
from .sim_batch_observer import retained_retry_units
from .sim_batch_receipt import COLLECTED_NETLIST_MISMATCH
from .sim_batch_refusal import shell_arg, sim_launch_error
from .sim_batch_staged import _escaped, _ids, announce_staged_jobs
from .sim_errors import SimError
from .sim_set_runtime import NOT_LAUNCHED_CODE, REPORT_FILENAME, not_launched_message
from .sim_set_tracker import RetrySignal, _ShardTracker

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


def job_ids(report: dict[str, Any], shards: list[dict[str, Any]]) -> list[str]:
    """The job ids a member's report names (several for a sharded request)."""
    remote = (report.get("environment") or {}).get("remote") or {}
    if remote.get("split") and isinstance(remote.get("shards"), list):
        observed = {shard["job_id"] for shard in shards}
        return [
            row["job_id"]
            for row in remote["shards"]
            if isinstance(row, dict) and row.get("job_id") in observed
        ]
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
    outstanding: list[str],
) -> dict[str, Any]:
    """The fields of an entry whose member's ``run`` returned ``report``:
    its status and exit code, the job ids it names and any outstanding jobs,
    the path of the report
    written for it (relative to ``portable_base`` under ``--portable-paths``),
    and -- only when true -- ``interrupted``, for a member the client
    stopped."""
    ids = list(dict.fromkeys([*job_ids(report, shards), *outstanding]))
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


def raised_fields(
    exc: BaseException,
    outstanding: list[str],
    directory: str,
    request_path: str,
    run_kwargs: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Record an attempt failure, including any jobs still needing recovery."""
    if isinstance(exc, (SimError, OutputLockError)):
        code = exc.code
        recovery, details = sim_launch_error(
            exc, request_path, {**(run_kwargs or {}), "artifacts_dir": directory}
        )
        message = f"{exc}{recovery}"
    else:
        code, message, details = None, f"{type(exc).__name__}: {exc}", {}
    fields: dict[str, Any] = {
        "exit_code": 4
        if code in (COLLECTED_NETLIST_MISMATCH, NOT_LAUNCHED_CODE)
        else 1,
        "error": {"message": message, "code": code, **details},
    }
    if outstanding:
        fields.update(
            job_ids=outstanding,
            job_id=outstanding[0] if len(outstanding) == 1 else None,
        )
    if code == NOT_LAUNCHED_CODE and outstanding:
        fields["expected_report"] = os.path.join(directory, REPORT_FILENAME)
    return fields


def resume_due(report: dict[str, Any], used: int, limit: int) -> bool:
    """Whether a member whose ``run`` returned ``report`` is owed a
    ``--retry-interrupted`` resume (issue #9310): the fleet reclaimed its
    Spot instance and the client waited the grace out -- every unobserved
    unit carries a ``batch_job_interrupted`` diagnostic, in ``corners[]`` of a
    corner report or ``units[]`` of a deck or command report -- the client
    itself was not interrupted, and fewer than ``limit`` retries have been
    used."""
    return (
        used < limit
        and BATCH_JOB_INTERRUPTED_CODE in _diagnostic_codes(report)
        and not client_interrupted(report)
    )


def _diagnostic_codes(report: dict[str, Any]) -> set[str | None]:
    return {
        diagnostic.get(field)
        for key in ("corners", "units")
        if isinstance(report.get(key), list)
        for row in report[key]
        if isinstance(row, dict) and isinstance(row.get("diagnostics"), list)
        for diagnostic in row["diagnostics"]
        if isinstance(diagnostic, dict)
        for field in ("code", "cause_code")
    }


def announce_resume(path: str, used: int, limit: int, backoff_s: float) -> None:
    """One stderr line per resume (stdout carries the JSON report)."""
    print_diagnostic(
        f"klt sim: {_escaped(path)}: job interrupted (Spot reclaimed); resuming member "
        f"(retry {used} of {limit}) in {backoff_s:g}s"
    )


def cancel_stalled_job(path: str, job_id: str) -> None:
    """Withdraw a queued job through the member's provisioner, before a retry."""
    from .sim import load_request
    from .sim_batch_cancel import withdraw_queued_job

    withdraw_queued_job(load_request(path), job_id)


def _withdrawal_probe(path: str, tracker: _ShardTracker) -> Callable[[str], str | None]:
    """Resolve the member's fleet once for all pre-cancellation status reads."""
    from . import sim_batch
    from .sim import load_request
    from .sim_batch_cancel import withdrawal_state

    try:
        config = sim_batch.resolve_batch_config(
            load_request(path),
            corner_count=0,
            timeout_s=0.0,
            check_runner=False,
            check_budget_ceiling=False,
        )
    except (OSError, ValueError, SimError, sim_batch.BatchError):
        return lambda _job_id: None

    tracker.on_inventory(config, set())

    def probe(job_id: str) -> str | None:
        state = withdrawal_state(
            config, job_id, sim_batch._run_subprocess, tracker.on_inventory
        )
        if state is not None and state != "pending":
            tracker.on_state(job_id, state)
        return state

    return probe


def _reported_stall_code(report: dict[str, Any]) -> str | None:
    """Unit reports can carry the launch refusal directly or a poll timeout."""
    codes = _diagnostic_codes(report)
    for code in (
        BATCH_NO_CAPACITY_CODE,
        BATCH_CONCURRENCY_CAP_CODE,
        BATCH_POLL_TIMEOUT_CODE,
    ):
        if code in codes:
            return code
    return None


def _partial_report(report: dict[str, Any]) -> dict[str, Any] | None:
    """Keep a partial result for the next attempt only when it has reusable units."""
    return (
        report
        if any(retained_retry_units(report, key) for key in ("corners", "units"))
        else None
    )


def run_with_capacity_retries(
    attempt: Callable[[bool, dict[str, Any] | None], dict[str, Any]],
    tracker: _ShardTracker,
    limit: int,
    path: str,
    budget_s: float | None,
    cancel: Callable[[str, str], Any],
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    """Retry a launch refusal or a report that confirms the scheduler's stall.

    A member that ends here on a capacity code, raised or reported, names on
    stderr the job it leaves on the fleet (issue #11334): the final one it
    staged and did not withdraw, as far as this client observed still queued.
    The line prints when the member ends, whatever its siblings are doing."""
    capacity_retry = False
    previous_report = None
    while True:
        try:
            report = attempt(capacity_retry, previous_report)
        except SimError as exc:
            if exc.code not in CAPACITY_CODES:
                raise
            pending, number = _withdraw_for_retry(
                path, tracker, limit, "launch_refusal", cancel, budget_s
            )
            if number is None:
                _announce_staged_jobs(path, tracker, exc.code)
                raise
            code = exc.code
        else:
            report_code = _reported_stall_code(report)
            if not limit or client_interrupted(report) or report_code is None:
                _announce_staged_jobs(path, tracker, report_code)
                return report
            code = report_code
            signal: RetrySignal = (
                "reported_refusal" if code in CAPACITY_CODES else "poll_timeout"
            )
            pending, number = _withdraw_for_retry(
                path, tracker, limit, signal, cancel, budget_s
            )
            if number is None or not pending:
                if signal == "poll_timeout":
                    _raise_exhausted_stall(path, tracker, limit, budget_s)
                _announce_staged_jobs(path, tracker, code)
                return report
            previous_report = _partial_report(report)

        backoff = CAPACITY_RETRY_BACKOFF_S * 2 ** (number - 1)
        _announce_capacity_retry(path, pending, code, budget_s, number, limit, backoff)
        sleep(backoff)
        capacity_retry = True


def _announce_staged_jobs(path: str, tracker: _ShardTracker, code: str | None) -> None:
    """Name the jobs a member ending on a capacity ``code`` leaves on the fleet."""
    if code in CAPACITY_CODES:
        tracker.refresh_allocations()
        _, jobs = tracker.unfinished_snapshot()
        announce_staged_jobs(path, jobs, code=code)


def _raise_exhausted_stall(
    path: str, tracker: _ShardTracker, limit: int, budget_s: float | None
) -> None:
    """Match the scheduler's refusal when the final pending poll returns first."""
    if budget_s is None or tracker.retries_spent < limit:
        return
    job_id = tracker.expired_pending_job(budget_s)
    if job_id is not None and _withdrawal_probe(path, tracker)(job_id) == "pending":
        raise SimError(not_launched_message(job_id, budget_s), code=NOT_LAUNCHED_CODE)


def _withdraw_for_retry(
    path: str,
    tracker: _ShardTracker,
    limit: int,
    signal: RetrySignal,
    cancel: Callable[[str, str], Any],
    budget_s: float | None,
) -> tuple[list[str], int | None]:
    pending, number = tracker.capacity_retry(limit, signal, budget_s)
    if number is None or not pending:
        return pending, number
    # A refusal describes one launch attempt. Read the fleet before any cancel,
    # including the single-job direct refusal path.
    probe = _withdrawal_probe(path, tracker)
    if not all(probe(job_id) == "pending" for job_id in reversed(pending)):
        tracker.hold_pending(pending)
        return pending, None
    if tracker.capacity_retry(limit, signal, budget_s) != (pending, number):
        return pending, None

    for index, job_id in enumerate(pending):
        try:
            if index:
                state = probe(job_id)
                if state != "pending":
                    raise SimError(f"fleet state is {state or 'unknown'}")
            if tracker.refresh_allocations():
                tracker.hold_pending(pending[index:])
                return pending[index:], None
            tracker.admit_dispatch()
            cancel(path, job_id)
        except Exception as cause:
            if getattr(cause, "code", None) == _cancel_unsupported_code():
                return _without_withdrawal(
                    path, tracker, signal, pending, index, number
                )
            tracker.hold_pending(pending[index:])
            raise SimError(
                f"could not withdraw batch job {job_id} ({cause}); "
                f"check it with klt sim --job-status {job_id} before submitting again",
                code=getattr(cause, "code", None) or "batch_cancel_failed",
            ) from cause
        tracker.on_state(job_id, CANCELLED_STATE)
        tracker.retire_for_retry([job_id])
    return pending, number


def _cancel_unsupported_code() -> str:
    from .sim_batch_cancel import CANCEL_UNSUPPORTED_CODE

    return CANCEL_UNSUPPORTED_CODE


def _without_withdrawal(
    path: str,
    tracker: _ShardTracker,
    signal: RetrySignal,
    pending: list[str],
    index: int,
    number: int,
) -> tuple[list[str], int | None]:
    """No queued-only withdrawal on this provisioner (#10053, #11029).

    A raised launch refusal keeps its retry and leaves the refused job
    queued: manual ``cancel`` would also terminate one that had started.
    Later scans ignore it. A returned report (reported refusal or poll
    timeout) was never retried before the stall retry, so it ends the pass
    and keeps the outstanding IDs."""
    left = pending[index:]
    refused = signal == "launch_refusal"
    action = "re-submitting without withdrawing" if refused else "not re-submitting"
    print_diagnostic(
        f"klt sim: notice: {_escaped(path)}: the fleet's provisioner does not support "
        f"cancel-queued (2AMLogic/klayout-tools#10053); {action} {_ids(left)}"
    )
    for job_id in left:
        print_diagnostic(
            f"klt sim: notice: {_escaped(path)}: batch job {_escaped(job_id)} is still "
            "queued (pending) and may still hold a launch reservation -- clear "
            f"it with klt sim {shell_arg(path)} --cancel {shell_arg(job_id)}"
        )
    if not refused:
        tracker.hold_pending(left)
        return left, None
    tracker.retire_for_retry(left, queued=True)
    return pending[:index], number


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
            f"batch job {_ids(job_ids)} did not launch within "
            f"{budget_s:g}s (still pending)"
        )
    else:
        reason = f"launch refused ({code})"
    cancel = f"cancelled {_ids(job_ids)} and " if job_ids else ""
    print_diagnostic(
        f"klt sim: {_escaped(path)}: {reason}; {cancel}re-submitting the member "
        f"(retry {used} of {limit}) in {backoff_s:g}s"
    )


def shard_text_lines(entry: dict[str, Any]) -> list[str]:
    """Text-mode per-shard summary lines for one request entry."""
    return [
        f"    shard {_escaped(sh['job_id'])}: {_escaped(sh['last_state'])}  "
        f"interrupted_observations={sh['interrupted_observations']}"
        + (f" ({_escaped(sh['error']['message'])})" if "error" in sh else "")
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
        line = f"  {_escaped(entry['request'])}  [{entry['status']}]"
        if entry["job_ids"]:
            line += f"  job={_escaped(','.join(entry['job_ids']))}"
        error = entry["error"]
        if error:
            code, message = error["code"] or "error", error["message"]
            line += f"  {_escaped(code)}: {_escaped(message)}"
        if entry.get("interrupted_retries"):
            line += f"  interrupted_retries={entry['interrupted_retries']}"
        if entry.get("capacity_retries"):
            line += f"  capacity_retries={entry['capacity_retries']}"
        print("\n".join([line, *shard_text_lines(entry)]))
        if plan := entry.get("plan"):
            print(f"    {plan['unit_count']} unit(s) in {plan['shard_count']} shard(s)")
            for warning in plan["warnings"]:
                print(f"    warning: {_escaped(warning)}")
