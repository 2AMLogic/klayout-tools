"""``klt sim --batch-set``: submit a set of independent requests to the fleet.

A campaign of N independent ``backend: batch`` requests used to need N ``klt
sim`` invocations, each backing off on its own with no shared view of how
much the fleet could take (issue #2869). This module is only the **set
scheduler**: it decides *when* each request starts (a bounded number are in
flight at once, the rest queue) and aggregates the outcomes. Everything
else is unchanged and reused -- each request runs through
:func:`klayout_tools.sim.run_sim` with ``backend="batch"``, so the
capacity-refusal backoff/jitter is :func:`klayout_tools.sim_batch.launch_job`'s
own (``request.batch.capacity_wait_s``). The only retries here are opt-in
and bounded, with doubling backoff -- ``capacity_retries`` (issue #3520)
re-submits a request refused for capacity, as the run's capacity code or as a
job the set's scan sees stay ``pending`` past the wait budget (issue #9993,
the stuck job cancelled first), ``retry_interrupted`` (issue #9310)
resumes one the fleet's Spot reclaim interrupted -- and any other failure is
never retried.

While the set runs, ``<dir>/set-manifest.json`` maps every request to its
output directory, status and (once known) job id, rewritten on each
transition, so a client killed mid-set can re-associate what it started.

Set mode **never falls back to local ngspice**: the backend is forced to
``batch``, and a request that fails is reported as an ``error`` entry, not
re-run locally.

The aggregate payload is a versioned envelope (``schema_version`` 1,
``docs/schemas/sim-set-report.schema.json``); see ``docs/cli/sim.md``'s
"Submitting a set of requests" section.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import replace
from functools import partial
from typing import Any

from . import _warn
from .output_lock import OutputLockError, hold_output_dir, owns_run
from .sim import SimError, run_sim
from .sim_batch_errored_retry import refuse_set_member
from .sim_batch_observer import RetryCheckpoint, RetryInputs, observe_batch_jobs
from .sim_batch_plan import preflight_batch_request
from .sim_set_dry_run import dry_run_report
from .sim_set_member import (
    CAPACITY_CODES,  # noqa: F401  (re-exported)
    CAPACITY_RETRY_BACKOFF_S,
    _with_member_capacity_retries,
    admit_resume,
    attempt_kwargs,
    cancel_stalled_job,
    collect_partial_attach,
    collected_fields,
    raised_fields,
    resume_due,
    run_with_capacity_retries,
)
from .sim_set_runtime import (
    NOT_LAUNCHED_CODE,  # noqa: F401  (re-exported)
    REPORT_FILENAME,
    SET_INTERRUPTED_CODE,  # noqa: F401  (re-exported)
    _check_aggregate_destination,
    _Manifest,
    _MemberScheduler,
    _record_job,
    _ShardTracker,
    write_member_report,
)
from .sim_set_stall import _launch_budget
from .sim_set_text import (
    print_set_text,  # noqa: F401  (re-exported for the CLI)
    shard_text_lines,  # noqa: F401  (re-exported)
)

SET_SCHEMA_VERSION = 1

#: Default bound on requests in flight at once (``--max-in-flight``).
DEFAULT_MAX_IN_FLIGHT = 4

#: Name of the incrementally-updated request -> directory/job map (issue #3520).
MANIFEST_FILENAME = "set-manifest.json"

#: Seconds between the set's checks for a stalled / interrupted member.
SET_POLL_INTERVAL_S = 1.0


def _manifest_lock(path: str) -> AbstractContextManager[str]:
    # The lock follows symlinks, but the first flush replaces the link itself.
    if os.path.islink(path):
        raise SimError(
            f"--batch-set cannot replace a symbolic link at {path}. "
            "Pass a distinct -o/--outdir",
            carried=(path,),
        )
    hint = "when starting a different set, pass a distinct -o/--outdir"
    return hold_output_dir(os.path.realpath(path), hint=hint)


def _request_dirs(paths: list[str], outdir: str | None) -> list[str]:
    """One distinct artifacts directory per request.

    The member directory stem strips a trailing ``.request.json`` from the
    request basename (the repo's own request naming convention, so
    ``foo.request.json`` -> ``foo``) before falling back to
    :func:`os.path.splitext` (``foo.sim.json`` -> ``foo.sim``); an empty stem
    (a request literally named ``.request.json``) becomes ``request-<index>``.

    ``outdir`` given: ``<outdir>/<stem>``; else the single-request default
    (``.klt/sim/`` next to the request file) with ``<stem>`` appended, so
    requests sharing a directory never contend for one output lock. A repeated
    stem gets its index appended. Each member's ``report.json`` sits in its
    directory, so ``requests[].report`` is the authoritative path to it.
    """
    dirs: list[str] = []
    seen: set[str] = set()
    for index, path in enumerate(paths):
        name = os.path.basename(path)
        if name.endswith(".request.json"):
            stem = name[: -len(".request.json")]
        else:
            stem = os.path.splitext(name)[0]
        stem = stem or f"request-{index}"
        base = (
            outdir
            if outdir is not None
            else os.path.join(os.path.dirname(os.path.abspath(path)), ".klt", "sim")
        )
        candidate = os.path.join(base, stem)
        suffix = index
        while os.path.realpath(candidate) in seen:
            candidate = os.path.join(base, f"{stem}-{suffix}")
            suffix += 1
        seen.add(os.path.realpath(candidate))
        dirs.append(candidate)
    return dirs


@owns_run
@_warn.record()
def _run_one(
    index: int,
    path: str,
    directory: str,
    run: Callable[..., dict[str, Any]],
    run_kwargs: dict[str, Any],
    manifest: _Manifest | None = None,
    capacity_retries: int = 0,
    sleep: Callable[[float], None] = time.sleep,
    attach: dict[str, Any] | None = None,
    tracker: _ShardTracker | None = None,
    portable_base: str | None = None,
    retry_interrupted: int = 0,
    launch_budget_s: float | None = None,
    cancel: Callable[[str, str], Any] = cancel_stalled_job,
    *,
    _ownership: ExitStack,
) -> dict[str, Any]:
    retry_inputs = RetryInputs() if run is run_sim and capacity_retries else None
    retry_checkpoint = (
        RetryCheckpoint() if capacity_retries or retry_interrupted else None
    )
    # Keep the output lock through backoff and through the final report write.
    member_run = (
        partial(run_sim, _ownership=_ownership)
        if run is run_sim and retry_checkpoint is not None
        else run
    )
    tracker = tracker if tracker is not None else _ShardTracker()
    entry: dict[str, Any] = {
        "index": index,
        "request": path,
        "status": "error",
        "exit_code": 1,
        "job_id": None,
        "job_ids": [],
        "report": None,
        "error": None,
        "shards": [],
    }
    attempt = 0
    interrupted_retries = 0
    resuming = False
    record = _record_job(manifest, index)
    planned_jobs: set[str] = set()

    def _on_job(job_id: str) -> None:
        record(job_id)
        tracker.on_job(job_id)

    def run_attempt(
        capacity_retry: bool, previous_report: dict[str, Any] | None
    ) -> dict[str, Any]:
        nonlocal attempt
        if capacity_retry:
            entry["capacity_retries"] = tracker.start_attempt(capacity_retry=True)
        attempt += 1
        if manifest:
            manifest.update(index, status="running", attempts=attempt)
        observer = tracker.observer(path, _on_job, capacity_retries, launch_budget_s)
        observer = replace(
            observer,
            retry_inputs=retry_inputs,
            retry_report=previous_report if retry_inputs else None,
            on_job_planned=planned_jobs.add,
            retry_jobs=frozenset(planned_jobs),
            retry_checkpoint=retry_checkpoint,
        )
        resume = resuming or observer.retry_report is not None
        with observe_batch_jobs(observer):
            return member_run(
                path,
                artifacts_dir=directory,
                backend="batch",
                **attempt_kwargs(attach or {}, run_kwargs, resume),
            )

    try:
        tracker.start_attempt(capacity_retry=False)
        while True:  # each resume is started by ``admit_resume``
            report = run_with_capacity_retries(
                run_attempt,
                tracker,
                capacity_retries,
                path,
                launch_budget_s,
                cancel,
                sleep,
            )
            used = interrupted_retries + 1
            backoff = CAPACITY_RETRY_BACKOFF_S * 2**interrupted_retries
            if not (
                resume_due(report, interrupted_retries, retry_interrupted)
                and admit_resume(path, tracker, used, retry_interrupted, backoff, sleep)
            ):
                break
            entry["interrupted_retries"] = interrupted_retries = used
            resuming = True
    except Exception as exc:  # one request must never sink its siblings
        # Before the manifest records it (#12160).
        jobs = tracker.settle(hold_unknown=launch_budget_s is not None)
        entry.update(raised_fields(exc, jobs, directory, path, run_kwargs))
        entry["shards"] = tracker.summary(None)
        if manifest:
            manifest.record_error(index, entry)
        return entry

    jobs = tracker.settle(hold_unknown=launch_budget_s is not None)
    report_path = os.path.join(directory, REPORT_FILENAME)
    write_member_report(
        report_path, report, request=path, portable=portable_base is not None
    )
    entry.update(
        collected_fields(
            report,
            tracker.summary(report),
            report_path,
            portable_base,
            jobs,
        )
    )
    if manifest:
        manifest.update(
            index,
            status=entry["status"],
            job_id=entry["job_id"],
            job_ids=entry["job_ids"],
        )
    return entry


#: Code of the all-or-nothing preflight refusal (issue #4972).
SET_PREFLIGHT_CODE = "batch_set_preflight_failed"


def _preflight_set(
    paths: list[str],
    preflight: Callable[..., Any],
    run_kwargs: dict[str, Any],
    attaches: list[dict[str, Any]],
    *,
    dry_run: bool,
    dirs: list[str],
) -> dict[int, dict[str, Any]]:
    """Collect built-in dry-run plans in order and report all preflight failures."""
    plans: dict[int, dict[str, Any]] = {}
    failures: list[str] = []
    carried: list[str] = []  # the callers' strings the refusal names (#10741)
    for i, (path, attach) in enumerate(zip(paths, attaches, strict=True)):
        options = run_kwargs
        if preflight is preflight_batch_request:
            options = {**attempt_kwargs(attach, run_kwargs, False), "dry_run": dry_run}
            if dry_run:
                plans[i] = {}
                options["plan_out"] = plans[i]
        try:
            preflight(path, **options)
            refuse_set_member(path, {**attach, **run_kwargs}, dirs[i])
        except (SimError, OutputLockError) as exc:
            code = getattr(exc, "code", None)
            failures.append(f"{path}: {code + ': ' if code else ''}{exc}")
            carried += [path, *getattr(exc, "carried", ())]
    if failures:
        raise SimError(
            f"--batch-set refused before submitting anything: {len(failures)} of "
            f"{len(paths)} request(s) failed validation:\n  " + "\n  ".join(failures),
            code=SET_PREFLIGHT_CODE,
            carried=carried,
        )
    return plans


def _execute_members(
    paths: list[str],
    manifest: _Manifest,
    workers: int,
    launch_budget: float | None,
    run_member: Callable[[int, _ShardTracker], dict[str, Any]],
    capacity_retries: int = 0,
) -> list[dict[str, Any]]:
    """Run every member on at most ``workers`` daemon threads and return one
    entry per member, always (issue #5324).

    A member whose job sits ``pending`` past ``launch_budget`` becomes a
    ``not_launched`` entry and its blocked thread is abandoned (daemon, so it
    cannot hold the process open) while a replacement worker keeps the
    concurrency; an interrupt (``KeyboardInterrupt``/``SystemExit``) turns every
    unfinished member into a ``set_interrupted`` entry instead of exiting
    silently.

    Issue #5849: a vacated slot is re-filled only once its abandoned member
    holds no ``pending`` job, slot by slot (#11334) -- the set then holds no
    more fleet capacity than it has member threads. A job that never launches
    cannot starve the set: past one more ``launch_budget`` the unstarted
    members become ``not_launched`` entries instead of being submitted -- but,
    once no live member remains to run them (#6278); while another member is
    still running, its worker keeps draining the unstarted members at the
    reduced concurrency.

    Issue #9993: with ``capacity_retries`` a stalled member whose worker can
    still re-submit it is held live instead of being abandoned, until
    ``scan_stall`` in :mod:`klayout_tools.sim_set_tracker` gives up."""
    return _MemberScheduler(
        paths,
        manifest,
        launch_budget,
        SET_POLL_INTERVAL_S,
        run_member,
        capacity_retries,
    ).run(workers)


def run_sim_set(
    request_paths: list[str],
    *,
    outdir: str | None = None,
    max_in_flight: int = DEFAULT_MAX_IN_FLIGHT,
    run: Callable[..., dict[str, Any]] = run_sim,
    capacity_retries: int = 0,
    member_capacity_retries: int | None = None,
    retry_interrupted: int = 0,
    sleep: Callable[[float], None] = time.sleep,
    cancel: Callable[[str, str], Any] = cancel_stalled_job,
    preflight: Callable[..., Any] | None = None,
    dry_run: bool = False,
    collect_partial: bool = False,
    portable_paths: bool = False,
    aggregate_path: str | None = None,
    **run_kwargs: Any,
) -> dict[str, Any]:
    """Run ``request_paths`` with at most ``max_in_flight`` in flight; return
    the aggregate envelope. Per-request failures are entries, never raised.

    ``capacity_retries`` (default 0: off) re-submits a request refused with a
    capacity code up to that many more times, with doubling backoff. A member
    whose job stays ``pending`` past ``capacity_wait_s`` is the same refusal
    seen by the set (issue #9993): with a pass to spend it is not ended
    ``not_launched`` but handed back to its own worker, which cancels the
    job left queued through ``cancel(path, job_id)`` (the provisioner's
    queued-only withdrawal) and submits again. Each re-submit is announced on
    stderr and counted in the entry's additive ``capacity_retries``.
    ``member_capacity_retries`` (issue #9725) is the caller's *explicit*
    ``--capacity-retries`` for each sharded member's own capacity-retry
    passes, which default on in the request; ``None`` leaves each request's
    own value or that default, and an explicit ``0`` turns the passes off.

    ``retry_interrupted`` (default 0: off; issue #9310) resumes a request
    whose units came back ``batch_job_interrupted`` -- the fleet reclaimed its
    Spot instance and the grace was waited out -- up to that many more times
    with doubling backoff: its own ``run`` again with ``resume=True`` and the
    same directory, so finished units are reused and the other members are
    untouched. The entry carries ``interrupted_retries`` when any were used.
    Only that diagnostic triggers it, never another code or a client
    interrupt (see :mod:`klayout_tools.sim_set_member`).

    ``collect_partial`` (issue #5014) attaches to members with a
    ``batch-shards.json`` and collects available results without relaunching.
    Other members run as usual. ``resume=True`` lets each member resume from
    its own directory (issue #4005).

    Preflight (issue #4972) applies the submit path's ceiling / split check to
    every member with its overrides. One :class:`SimError` names all failures
    before any submission or write. ``preflight`` replaces the default check,
    which runs with the real ``run_sim``.

    ``dry_run`` stops after preflight and returns a ``dry_run`` entry for each
    member without contacting the fleet or writing any artifacts."""
    if not request_paths:
        raise SimError("--batch-set needs at least one request file")
    if isinstance(max_in_flight, bool) or max_in_flight < 1:
        raise SimError(f"--max-in-flight must be >= 1 (got {max_in_flight!r})")
    if isinstance(capacity_retries, bool) or capacity_retries < 0:
        raise SimError(f"--capacity-retries must be >= 0 (got {capacity_retries!r})")
    if isinstance(retry_interrupted, bool) or retry_interrupted < 0:
        raise SimError(f"--retry-interrupted must be >= 0 (got {retry_interrupted!r})")

    run_kwargs = _with_member_capacity_retries(run_kwargs, member_capacity_retries)

    dirs = _request_dirs(request_paths, outdir)
    _check_aggregate_destination(aggregate_path, dirs, reports=portable_paths)

    # Use the same shard-map decision in preflight and execution.
    attaches = [
        collect_partial_attach(d, collect_partial and not dry_run) for d in dirs
    ]
    if preflight is None and run is run_sim:
        preflight = preflight_batch_request
    plans = {}
    if preflight is not None:
        plans = _preflight_set(
            request_paths, preflight, run_kwargs, attaches, dry_run=dry_run, dirs=dirs
        )

    if dry_run:
        return dry_run_report(request_paths, max_in_flight, plans, SET_SCHEMA_VERSION)

    manifest_dir = outdir if outdir is not None else os.path.dirname(dirs[0])
    reference_dir = (
        os.path.dirname(os.path.abspath(aggregate_path))
        if aggregate_path
        else manifest_dir
    )
    workers = min(max_in_flight, len(request_paths))
    launch_budget = _launch_budget(run_kwargs.get("capacity_wait_s"))
    manifest_path = os.path.join(manifest_dir, MANIFEST_FILENAME)
    # Members can live outside this directory, so their locks do not suffice.
    with _manifest_lock(manifest_path):
        manifest = _Manifest(manifest_path, request_paths, dirs)
        requests = _execute_members(
            request_paths,
            manifest,
            workers,
            launch_budget,
            lambda i, tracker: _run_one(
                i,
                request_paths[i],
                dirs[i],
                run,
                run_kwargs,
                manifest,
                capacity_retries,
                sleep,
                attaches[i],
                tracker,
                reference_dir if portable_paths else None,
                retry_interrupted,
                launch_budget_s=launch_budget,
                cancel=cancel,
            ),
            capacity_retries,
        )

    # A previously absent file can now resolve through a filesystem case alias.
    _check_aggregate_destination(aggregate_path, dirs, reports=portable_paths)
    errored = sum(1 for r in requests if r["status"] == "error")
    failed = sum(1 for r in requests if r["status"] == "fail")
    worst = max((r["exit_code"] for r in requests), default=0)
    if errored or worst >= 4:
        status = "error"
    elif failed:
        status = "fail"
    else:
        status = "pass"
    return {
        "schema_version": SET_SCHEMA_VERSION,
        "status": status,
        "request_count": len(requests),
        "max_in_flight": workers,
        "submitted": sum(1 for r in requests if r["job_ids"]),
        "refused": errored,
        "refused_codes": sorted(
            {r["error"]["code"] for r in requests if r["error"] and r["error"]["code"]}
            | {code for r in requests for code in r.get("refused_codes", ())}
        ),
        "requests": requests,
    }
