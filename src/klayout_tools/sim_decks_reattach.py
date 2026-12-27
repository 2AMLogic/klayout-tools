"""Following the batch jobs a deck list already has (issue #10669).

``--resume`` used to submit every deck without a completion record, even while
a job from an earlier run was still running it. :mod:`sim_decks_jobs` reads
what each recorded job runs. A deck stays with a job only when its digest
matches, so an edited deck never picks up the result of the old one.

:func:`plan` splits the decks left to run into those a recorded job may still
answer for and those to submit. :func:`collect_job` and
:func:`sim_decks_split.run_split` then collect the recorded jobs through
:func:`attach_shard`, the function behind ``--attach <shard map>``. It
launches nothing.

Imports :mod:`sim_decks` at load time; :mod:`sim_decks` imports this module
lazily, inside the functions that use it.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial
from typing import Any

from . import (
    sim_batch,
    sim_batch_async,
    sim_batch_observer,
    sim_batch_plan,
    sim_decks,
    sim_decks_collect,
    sim_decks_inputs,
    sim_decks_jobs,
    sim_decks_resume,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE, CANCELLED_STATE
from .sim_batch_launch_record import shard_launch_unconfirmed, wait_for_unknown_launch
from .sim_batch_refusal import BatchLaunchUnknown
from .sim_decks_jobs import RecordedJob, settle_receipt
from .sim_decks_shard_map import DeckShardManifest, launch_facts, slice_request
from .sim_decks_split_failure import (
    failure_report,
    held_back_report,
    unfinished_report,
)
from .sim_errors import SimError

#: Per-unit diagnostic code of a shard whose job is gone / never submitted.
SHARD_LOST_CODE = "lost_shard"
#: Per-unit code of a deck not submitted because ``batch.max_concurrent_jobs``
#: is taken by earlier jobs that may still be running.
CONCURRENCY_HELD_CODE = "batch_concurrency_held"

#: Map entry states of a job no launch was accepted for. ``failed`` is a shard
#: held back after a runner version refusal.
_NEVER_LAUNCHED = ("pending", "submitted", "failed")
#: :func:`_state_to_follow`'s answer for a job to give up on.
_REPLACE_INTERRUPTED = "replace-interrupted"


class JobSlots:
    """``batch.max_concurrent_jobs`` over a split run. A followed job holds a
    slot from the start. It, like a job this run launches, keeps its slot when
    the client stops waiting while the job may still be running. ``occupied``
    counts earlier jobs this run does not collect (:func:`occupied_slots`)."""

    def __init__(self, cap: int | None, followed: int, occupied: int = 0) -> None:
        self._free = math.inf if cap is None else cap - followed - occupied
        self._releasable = followed
        self._changed = threading.Condition()

    def acquire(self) -> bool:
        """Wait for a slot. ``False`` when every slot is held by a job that
        will not release it in this run."""
        with self._changed:
            while self._free <= 0:
                if not self._releasable:
                    return False
                self._changed.wait()
            self._free -= 1
            self._releasable += 1
            return True

    def release(self, keep: Callable[[], bool] = lambda: False) -> None:
        """Give the slot back unless ``keep()`` says its job may still run. A
        ``keep`` that raises holds it, and never leaves a waiter blocked."""
        held = True
        try:
            held = keep()
        finally:
            with self._changed:
                self._releasable -= 1
                if not held:
                    self._free += 1
                self._changed.notify_all()


def cap_held_report(
    worker: dict[str, Any], config: sim_batch.BatchConfig, outdir: str
) -> dict[str, Any]:
    """The report of a slice :class:`JobSlots` had no slot for."""
    message = (
        f"not submitted: batch.max_concurrent_jobs = {config.max_concurrent_jobs} "
        "is taken by job(s) that may still be running; run --resume again "
        "once they have ended"
    )
    return held_back_report(worker, message, outdir, code=CONCURRENCY_HELD_CODE)


def may_still_run(config: sim_batch.BatchConfig, job_id: str) -> bool:
    """Whether nothing shows that ``job_id`` has ended or is gone."""
    try:
        status = sim_batch._read_status(config, job_id, sim_batch._run_subprocess)
        if status is None:
            return sim_batch.job_exists(config, job_id)
    except sim_batch.BatchError:
        return True
    return status.get("state") not in sim_batch.BATCH_TERMINAL_STATES


def keeps_slot(
    config: sim_batch.BatchConfig,
    manifest: sim_batch._ShardManifest | DeckShardManifest,
    index: int,
    followed: bool,
    settled: bool,
    error: BaseException | None,
) -> bool:
    """Whether shard ``index`` still takes a slot: its outcome is not in, it is a
    followed job or one whose launch may have succeeded, and nothing shows that
    it has ended. A launch command that failed, timed out or was killed may
    have been taken by the fleet."""
    if settled or config.max_concurrent_jobs is None:
        return False  # no slot to keep, so no status to read
    with manifest._lock:
        entry = manifest._entries.get(str(index), manifest.prior[str(index)])
    if shard_launch_unconfirmed(entry):
        return True
    if not followed:
        # A refused or skipped launch is back at "submitted". A launch command
        # that could not be started (OSError) never reached the fleet.
        state = entry.get("state")
        unstarted = isinstance(getattr(error, "__cause__", None), OSError)
        if state in _NEVER_LAUNCHED or (state == "launching" and unstarted):
            return False
    return may_still_run(config, entry["job_id"])


def is_settled(report: dict[str, Any], state: str) -> bool:
    """Whether a shard's job ended and its outcome is in ``report``. One the
    client stopped polling is not: it may still be running."""
    remote = report["environment"]["remote"]
    return (
        state == "collected" or remote.get("state") in sim_batch.BATCH_TERMINAL_STATES
    )


def _never_started(config: sim_batch.BatchConfig, job: RecordedJob) -> bool:
    """An unknown launch outcome, and no status for as long as a poll waits
    for a first one (issue #9100)."""
    started = job.entry.get("launch_started_at")
    if job.entry.get("allocation_confirmed") is True:
        return False  # it got an instance, however late that was seen
    if job.entry["state"] != "launching" or not isinstance(started, str):
        return False
    age = datetime.now(timezone.utc) - datetime.fromisoformat(started)
    return (
        age.total_seconds() >= sim_batch._BATCH_PROVISION_SLACK_S
        and sim_batch_async._job_head(
            config, job.job_id, sim_batch._run_subprocess, "status.json"
        )
        is None
    )


def _outlast_interruption(config: sim_batch.BatchConfig, job_id: str) -> str | None:
    """The state a Spot-reclaimed job reaches. The fleet may relaunch it, so it
    is polled as any job is. ``None`` when it stayed ``interrupted`` for
    ``batch.interrupted_grace_s``."""
    try:
        status = sim_batch.poll_status(config, job_id)
    except sim_batch.BatchJobInterrupted:
        return None
    except sim_batch.BatchPollTimeout as exc:
        return exc.last_state or "unknown"
    except sim_batch.BatchError as exc:
        if exc.code != BATCH_JOB_CANCELLED_CODE:
            raise
        return CANCELLED_STATE
    return str(status.get("state") or "unknown")


def _state_to_follow(config: sim_batch.BatchConfig, job: RecordedJob) -> str | None:
    """The state of a job that may still answer for its decks, ``None`` when
    they have to be submitted. Only evidence that the job cannot return them
    gives ``None``: an unreadable status is ``unknown``, not absence."""
    if job.entry["state"] in _NEVER_LAUNCHED:
        return None
    if job.reported and None not in job.inputs.values():
        return None  # older maps also say "collected" after a poll timeout
    sim_decks_jobs.verify_location(config, job)
    if job.unconfirmed:
        # Keep following even if job.json is missing or the ordinary grace elapsed.
        return "unknown"
    status = sim_batch._read_status(config, job.job_id, sim_batch._run_subprocess)
    if status is None:
        gone = not sim_batch.job_exists(config, job.job_id)
        return None if gone or _never_started(config, job) else "unknown"
    state = str(status.get("state") or "unknown")
    if state == "interrupted":
        reached = _outlast_interruption(config, job.job_id)
        if reached is None:
            return _REPLACE_INTERRUPTED
        state = reached
    if state == CANCELLED_STATE:
        return None
    if state in sim_batch.BATCH_TERMINAL_STATES and job.reported:
        return None
    return state


def _occupies_slot(config: sim_batch.BatchConfig, job: RecordedJob) -> bool:
    """Whether a recorded job may still be running, whatever its results are
    worth. A location that cannot be checked counts as running."""
    if job.entry["state"] in _NEVER_LAUNCHED:
        return False
    if job.reported and None not in job.inputs.values():
        return False
    try:
        sim_decks_jobs.verify_location(config, job)
        if _never_started(config, job):
            return False
    except sim_batch.BatchError:
        return True
    return may_still_run(config, job.job_id)


def occupied_slots(
    request: dict[str, Any],
    pending: list[dict[str, Any]],
    follow: list[RecordedJob],
    *,
    outdir: str,
) -> int:
    """The ``batch.max_concurrent_jobs`` slots held by recorded jobs that are
    not in ``follow`` and may still be running, such as the job of a deck that
    was edited since. Zero without a cap or anything to submit."""
    if not pending:
        return 0
    skip = {job.job_id for job in follow}
    others = [
        job
        for job in sim_decks_jobs.recorded_jobs(request, outdir).values()
        if job.job_id not in skip and not sim_batch_observer.is_retired_job(job.job_id)
    ]
    if not others:
        return 0
    try:
        config = _collect_config(request, pending)
    except sim_batch.BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if config.max_concurrent_jobs is None:
        return 0
    held = [job.job_id for job in others if _occupies_slot(config, job)]
    if held:
        print_diagnostic(
            f"klt sim: notice: {len(held)} earlier batch job(s) that may still "
            "be running count toward batch.max_concurrent_jobs = "
            f"{config.max_concurrent_jobs}: {', '.join(held)}. To give one up, "
            "--cancel it",
        )
    return len(held)


def _replace_interrupted(request: dict[str, Any], outdir: str, job_id: str) -> None:
    """The documented recovery of a Spot-reclaimed job, as for corners."""
    sim_decks_jobs.abandon(request, outdir, job_id)
    sim_batch_observer.report_replaced_job(job_id)
    print_diagnostic(
        f"klt sim: notice: batch job {job_id} is still interrupted (Spot "
        "reclaimed); submitting its unfinished decks again",
    )


def plan(
    request: dict[str, Any],
    pending: list[dict[str, Any]],
    *,
    request_dir: str,
    outdir: str,
) -> tuple[list[RecordedJob], list[dict[str, Any]]]:
    """Split ``pending`` into the recorded jobs to collect, each limited to
    the decks it is collected for, and the decks to submit. The newest job
    that may still return a deck gets it. A job whose state cannot be
    established refuses the resume before anything is submitted."""
    jobs = sim_decks_jobs.recorded_jobs(request, outdir)
    if not jobs or sim_batch_observer.capacity_retry_report() is not None:
        return [], pending
    left = sim_decks_inputs.input_digests(request, pending, request_dir)
    follow: list[RecordedJob] = []
    config = None
    for job in sorted(jobs.values(), key=lambda j: j.launched_at, reverse=True):
        inputs = job.shared_with(left)
        if not inputs or sim_batch_observer.is_retired_job(job.job_id):
            continue
        try:
            config = config or _collect_config(request, pending)
            state = _state_to_follow(config, job)
            if state == _REPLACE_INTERRUPTED:
                _replace_interrupted(request, outdir, job.job_id)
                state = None
            if state is not None:
                ended = state in sim_batch.BATCH_TERMINAL_STATES
                if not ended:
                    # Issue #10357: waiting on a job counts as a dispatch.
                    _collect_config(request, pending, check_budget_ceiling=True)
                job = job.identified(config, left, ended=ended)
                inputs = job.shared_with(left)
        except sim_batch.BatchError as exc:
            raise SimError(
                f"--resume: cannot tell whether batch job {job.job_id} may still "
                f"return {len(inputs)} of the unfinished deck(s), so nothing was "
                f"submitted: {exc}. To collect it, --attach "
                f"{job.manifest.path if job.manifest else job.job_id} with the "
                f"original request; to give it up, --cancel {job.job_id}, or drop "
                "--resume to submit every deck again",
                code=exc.code,
            ) from exc
        if state is None or not inputs:
            continue
        print_diagnostic(
            f"klt sim: notice: --resume found {len(inputs)} unfinished deck(s) in "
            f"batch job {job.job_id} (state: {state}); collecting that job instead "
            "of submitting them again. To give up on a running job, --cancel it",
        )
        follow.append(job.limited_to(list(inputs)))
        for deck_id in inputs:
            del left[deck_id]
    return follow, [unit for unit in pending if unit["id"] in left]


def _collect_config(
    request: dict[str, Any],
    units: list[dict[str, Any]],
    *,
    check_budget_ceiling: bool = False,
) -> sim_batch.BatchConfig:
    return sim_batch.resolve_batch_config(
        request,
        corner_count=1,
        timeout_s=sim_batch_plan.deck_serial_worst_s(units),
        check_runner=False,
        check_budget_ceiling=check_budget_ceiling,
    )


def prepare_job(
    request: dict[str, Any], job: RecordedJob, request_dir: str
) -> tuple[sim_batch.BatchConfig, dict[str, Any]]:
    """The config and worker request a recorded job is collected with."""
    sub = slice_request(request, job.ids)
    _files, worker = sim_decks.stage_deck_job(sub, request_dir=request_dir)
    return _collect_config(sub, worker[sim_decks.DECKS_FIELD]), worker


def follow_job(
    config: sim_batch.BatchConfig,
    manifest: DeckShardManifest | sim_batch._ShardManifest | None,
    job: RecordedJob,
    worker: dict[str, Any],
    outdir: str,
    policy: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """Wait for a recorded job and collect it, telling a batch set about it."""
    if job.unconfirmed:
        wait_for_unknown_launch(config, job.job_id, sim_batch._run_subprocess)
        if manifest is not None:
            manifest.mark(job.entry["index"], "allocated", job_id=job.job_id)
    sim_batch_observer.notify_attached(
        config,
        job.job_id,
        allocated=job.unconfirmed or job.entry.get("allocation_confirmed") is True,
    )
    report, state = attach_shard(config, manifest, job.entry, worker, outdir, policy)
    report["environment"]["remote"].update(launch_facts(job.entry))
    return report, state


def collect_job(
    request: dict[str, Any], job: RecordedJob, *, request_dir: str, outdir: str
) -> dict[str, Any]:
    """The report of the one job that has every deck left to run."""
    try:
        config, worker = prepare_job(request, job, request_dir)
        report, state = follow_job(config, None, job, worker, outdir, request)
    except sim_batch.BatchError as exc:
        if isinstance(exc, BatchLaunchUnknown) and len(job.inputs) < len(
            request[sim_decks.DECKS_FIELD]
        ):
            exc.deck_ids = tuple(job.inputs)
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if job.manifest is not None and is_settled(report, state):
        job.manifest.mark(job.entry["index"], "collected")
    return report


def _read_units(ids: list[str], local_dir: str) -> dict[str, Any]:
    """The collected report, limited to the decks it is collected for: a
    resume can leave out decks of the job that finished or changed since."""
    report = sim_decks_collect.read_deck_report(local_dir)
    kept = [unit for unit in report["units"] if unit.get("id") in ids]
    got = [unit["id"] for unit in kept]
    if wrong := [deck_id for deck_id in ids if got.count(deck_id) != 1]:
        raise sim_batch.BatchError(
            "the collected report does not have exactly one result for deck(s) "
            f"{', '.join(wrong)}, so nothing was taken from it. Run without "
            "--resume to submit every deck again"
        )
    if len(kept) != len(report["units"]):
        report["units"] = kept
        report["status"] = "pass"  # recounted from the units that are left
        sim_decks_resume._recount(report)
    return report


def attach_shard(
    config: Any,
    manifest: DeckShardManifest | sim_batch._ShardManifest | None,
    entry: dict[str, Any],
    worker: dict[str, Any],
    outdir: str,
    policy: dict[str, Any] | None,
    *,
    collect_partial: bool = False,
) -> tuple[dict[str, Any], str]:
    """Collect one recorded shard; returns its report and its state
    (``collected`` / ``failed`` / the non-terminal state that was found).
    ``policy`` is the submitter's request, whose PDK policy grades the shard
    (issue #9399). A run's only job has no ``manifest``. A cancelled job is one
    failed shard, with ``batch_job_cancelled`` on its decks (issue #9906)."""
    # Imported here: sim_decks_attach imports this module.
    from . import sim_decks_attach, sim_decks_batch

    job_id = str(entry["job_id"])
    if entry.get("state") == "failed" and (
        message := entry.get("runner_version_refusal")
    ):
        return held_back_report(worker, message, outdir), "failed"
    timestamps = sim_decks_batch.ClientTimestamps()
    try:
        if collect_partial and manifest is not None:
            state, status = sim_decks_attach.partial_state(
                config, manifest, entry, timestamps
            )
            if state not in sim_batch.BATCH_TERMINAL_STATES:
                report = unfinished_report(
                    config, job_id, worker, state, status, outdir=outdir
                )
                if state != "unlaunched":
                    timestamps.add_to(report)
                return report, state
        if not sim_batch.job_exists(config, job_id):
            message = (
                f"no batch job {job_id!r} for this shard (expired or wrong bucket)"
            )
            lost = failure_report(
                worker, code=SHARD_LOST_CODE, message=message, outdir=outdir
            )
            if timestamps.client_status_terminal_at is not None:
                timestamps.add_to(lost)
            return lost, "failed"
        submitted = sim_batch._submitted_job_config(config, job_id)
        report = sim_decks_collect.collect(
            submitted,
            job_id,
            worker,
            outdir=outdir,
            read_report=partial(
                _read_units, [unit["id"] for unit in worker[sim_decks.DECKS_FIELD]]
            ),
            policy=policy,
            timestamps=timestamps,
            shard_map=manifest.path if manifest is not None else None,
        )
    except sim_batch.BatchError as exc:
        if exc.code != BATCH_JOB_CANCELLED_CODE:
            raise
        sim_decks._install_unit_trees(
            worker[sim_decks.DECKS_FIELD], outdir=outdir, source_root=None
        )
        report = failure_report(worker, code=exc.code, message=str(exc), outdir=outdir)
        report["environment"]["remote"]["state"] = "cancelled"
        timestamps.add_to(report)
    settle_receipt(outdir, job_id, report)
    return report, ("collected" if report.get("status") == "pass" else "failed")
