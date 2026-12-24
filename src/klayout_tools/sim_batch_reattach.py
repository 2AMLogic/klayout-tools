"""Interrupted-job and re-attach policy for ``klt sim`` (issues #2992, #3300,
#5371, #5459, #8518); split out of :mod:`sim_batch` to keep it under its
file-size ceiling."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar

from . import sim_batch_launch_record, sim_batch_observer, sim_batch_receipt
from ._broken_pipe import print_diagnostic
from .sim_batch_capacity import CapacityWaitObserved
from .sim_batch_contract import (
    BATCH_RECEIPT_FILENAME,
    BatchClientInterrupted,
    BatchError,
    BatchJobInterrupted,
)
from .sim_batch_refusal import LAUNCH_UNKNOWN
from .sim_batch_runner_version import newly_launched_version_refusal
from .sim_batch_transport import (
    BATCH_COLLECT_CREDENTIALS_CODE,
    BATCH_LAUNCH_CREDENTIALS_CODE,
    BATCH_RESERVATION_UNCONFIRMED_CODE,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig, _ShardManifest
    from .sim_batch_netlist import BatchNetlist

#: Grace applied to a resumed re-attach (issue #5371): the prior run already
#: waited out ``interrupted_grace_s``, so a job still ``interrupted`` is
#: reported after about one poll interval instead of another full window.
_RESUME_INTERRUPTED_GRACE_S = 1.0

#: Default interrupted grace for a shard of a run capped by
#: ``batch.max_concurrent_jobs`` (issue #8518, a recurrence of #5010). Under
#: a cap a Spot-interrupted shard holds its member's dispatch slot for the
#: whole grace while its unlaunched shards wait, so the client reports it
#: sooner and moves on; the fleet's own relaunch is harvested by id by a later
#: ``--resume``. A starting point, not a measurement of the fleet's
#: ``reconcile`` latency; an explicit ``batch.interrupted_grace_s`` (including
#: ``0``) is never overridden.
_CAPPED_INTERRUPTED_GRACE_S = 300.0

#: ``BatchError.code`` when the lookup of a recorded job's ``job.json`` failed
#: for a reason other than a missing object or credentials (issue #10605).
BATCH_JOB_LOOKUP_FAILED_CODE = "batch_job_lookup_failed"

#: Failures that do not say what became of a recorded job. It may be running or
#: finished, so a resume must not pay for another one in its place.
JOB_UNKNOWN_CODES = frozenset(
    {
        BATCH_LAUNCH_CREDENTIALS_CODE,
        BATCH_COLLECT_CREDENTIALS_CODE,
        BATCH_JOB_LOOKUP_FAILED_CODE,
    }
)

#: Failures of a re-attach that say nothing against the recorded job itself,
#: so they propagate instead of submitting a replacement (issue #10485 added
#: the unconfirmed reservation: its launch requested no instance; issue #10665
#: the unknown launch: its job may still start).
_KEEP_JOB_CODES = JOB_UNKNOWN_CODES | {
    BATCH_RESERVATION_UNCONFIRMED_CODE,
    LAUNCH_UNKNOWN,
}

_ConfigT = TypeVar("_ConfigT", bound="BatchConfig")

_JobResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


class _AllocationIdentified(Exception):
    """An instance for the re-attached job was identified before a paid launch."""


def _resume_attach_config(config: _ConfigT, grace_s: float) -> _ConfigT:
    """``config`` with the interrupted grace shortened to ``grace_s`` for a
    resumed re-attach (issues #5371, #5459). A job still ``interrupted``
    already waited out the full window in the prior run, so surface it after
    ~one poll and let the caller submit afresh. ``0`` (grace disabled by the
    request) is left unbounded, exactly as today.

    ``grace_s`` is passed in rather than read from
    :data:`_RESUME_INTERRUPTED_GRACE_S` here so each caller resolves it from
    its own module namespace at call time (which is what the tests patch).
    """
    if config.interrupted_grace_s <= 0:
        return config
    return replace(config, interrupted_grace_s=grace_s)


def _capped_config(
    config: _ConfigT, request: dict[str, Any], attach_only: bool
) -> _ConfigT:
    """``config`` for a run capped by ``batch.max_concurrent_jobs`` (issue
    #8518): the *default* interrupted grace of its shards becomes
    :data:`_CAPPED_INTERRUPTED_GRACE_S`, since under a cap a Spot-interrupted
    shard otherwise holds its member's dispatch slot for the whole 1800 s
    while its unlaunched shards wait. Only the default moves: an explicit
    ``batch.interrupted_grace_s`` (including ``0``) is read as written -- the
    resolved config cannot tell it from the default, so the request is
    inspected. A run with no cap, and ``--attach <batch-shards.json>``
    (``attach_only``, which dispatches nothing), get their config back as is."""
    batch_spec = request.get("batch")
    if (
        config.max_concurrent_jobs is None
        or attach_only
        or (isinstance(batch_spec, dict) and "interrupted_grace_s" in batch_spec)
    ):
        return config
    return replace(config, interrupted_grace_s=_CAPPED_INTERRUPTED_GRACE_S)


def _advance_interrupted_clock(
    state: str, interrupted_since: float | None, now: float
) -> float | None:
    """Start the continuous-``interrupted`` clock on entry, reset it on any
    other state."""
    if state != "interrupted":
        return None
    return now if interrupted_since is None else interrupted_since


def _check_interrupted_grace(
    config: BatchConfig,
    job_id: str,
    interrupted_since: float | None,
    now: float,
) -> None:
    """Raise :class:`BatchJobInterrupted` after ``interrupted_grace_s`` (0 = off).

    Moved from :mod:`klayout_tools.sim_batch` (issue #8518) so its size
    ratchet stays green; re-imported there under the same name, unchanged."""
    if (
        interrupted_since is None
        or config.interrupted_grace_s <= 0
        or now - interrupted_since < config.interrupted_grace_s
    ):
        return
    from .sim_batch import report_job_uri  # deferred: it imports this module

    interrupted_s = now - interrupted_since
    raise BatchJobInterrupted(
        f"job {job_id} stayed 'interrupted' (Spot reclaimed) for {interrupted_s:.0f}s, "
        f"past batch.interrupted_grace_s={config.interrupted_grace_s:g}s, with no "
        "re-launch observed; it may still be recoverable on the fleet (check "
        f"{report_job_uri(config, job_id)}/status.json) -- the client does not "
        "re-launch it itself; to recover, re-run the same request/set with the same "
        "-o and --resume (shard map: --attach <batch-shards.json> --collect-partial, "
        "then --resume)",
        interrupted_s=interrupted_s,
    )


def _interrupted_state_hook(
    manifest: _ShardManifest | None, index: int | None
) -> Callable[[str], None] | None:
    """The poller's ``on_state`` for shard ``index``: stamp ``interrupted_at``
    into the shard map the first time the job is seen ``interrupted`` (issue
    #8518), so the stall is visible in the map without reading stderr.
    ``state`` is not advanced -- the shard stays ``launched`` under its job id
    until its outputs collect, and ``--resume`` harvests it as before.
    ``None`` when there is no shard map to stamp."""
    if manifest is None or index is None:
        return None

    def _on_state(state: str) -> None:
        if state == "interrupted":
            manifest.mark_interrupted(index)

    return _on_state


def require_recorded_job(
    config: BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> None:
    """Raise unless ``job_id`` has a ``job.json``. Only a confirmed missing
    object is ``batch_unknown_job``; a lookup that failed any other way keeps
    its credential code or gets :data:`BATCH_JOB_LOOKUP_FAILED_CODE`, and names
    the job so the caller can find it again (issue #10605)."""
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE, job_exists

    try:
        found = job_exists(config, job_id, runner=runner)
    except BatchError as exc:
        raise BatchError(
            f"cannot look up batch job {job_id!r} ({exc.detail}).",
            code=exc.code or BATCH_JOB_LOOKUP_FAILED_CODE,
            recovery_hint=(
                "The job may be running or finished, so nothing was launched in "
                "its place. Retry with --resume or --attach."
            ),
        ) from exc
    if not found:
        raise BatchError(
            f"no batch job {job_id!r} in the configured bucket under "
            f"prefix {config.jobs_prefix!r} (never submitted, wrong "
            "bucket/profile/region, or expired)",
            code=BATCH_UNKNOWN_JOB_CODE,
        )


def _hold_outstanding(
    corner_points: Sequence[Any],
    pre_completed: dict[str, dict[str, Any]],
    measurements_spec: list[dict[str, Any]],
    unreadable: Sequence[str],
) -> None:
    """Cover each unit still outstanding with a ``lost_shard`` report, so this
    resume launches nothing (issue #10605). The harvest could not read a
    finished job that may hold their results, and a dispatch would not find it
    again: it splits the remaining units anew, so its shards need not match the
    map. The map and the checkpoint keep the state for the next ``--resume``."""
    from .sim_remote import _lost_shard_corner

    reason = f"shard lost: --resume launched nothing: {'; '.join(unreadable)}"
    for point in corner_points:
        if point.corner_id not in pre_completed:
            pre_completed[point.corner_id] = _lost_shard_corner(
                point, measurements_spec, reason
            )


def _launch_attached_if_unlaunched(
    config: BatchConfig,
    job_id: str,
    *,
    runner: remote_transport.CommandRunner | None,
    now: Callable[[], str],
    notify: Callable[[str], None],
    record: tuple[str, tuple[_ShardManifest, int] | None],
    admit_dispatch: Callable[[], None] | None = None,
    launch_kwargs: dict[str, Any] | None = None,
) -> tuple[str | None, CapacityWaitObserved | None]:
    """Launch a re-attached job the shard map says was never launched (issue
    #3896). A harness status or positive evidence of an allocation already
    identifies a launched job. Returns the launch timestamp and capacity wait
    (issue #9729), or ``(None, None)`` when no launch was needed."""
    from .sim_batch import _read_status, _run_subprocess, launch_single_job

    def identified() -> bool:
        return sim_batch_receipt.attached_allocation_confirmed(config, job_id, *record)

    def check_allocation() -> None:
        if identified():
            raise _AllocationIdentified

    def gated(state: str) -> None:
        # Recheck before recording every launch phase, including after backoff.
        if state == "launching":
            check_allocation()
        notify(state)

    run = runner if runner is not None else _run_subprocess
    if record[1] is None:
        # Only the fleet can say: a status that cannot be read stops this launch.
        published = sim_batch_launch_record.status_published(config, job_id, run)
    else:  # the shard map records that no launch was attempted
        published = _read_status(config, job_id, run) is not None
    if published or identified():
        notify("launched")
        return None, None
    if admit_dispatch is not None:
        admit_dispatch()
    try:
        with sim_batch_observer.guard_attached_launch(check_allocation):
            observed = launch_single_job(
                config, job_id, runner=runner, on_phase=gated, **(launch_kwargs or {})
            )
    except _AllocationIdentified:
        notify("launched")  # keep polling the original job; never launch it again
        return None, None
    launched_at = now()
    notify("launched")
    print_diagnostic(
        f"klt sim: batch job {job_id} had been submitted but never "
        "launched; launched it"
    )
    return launched_at, observed


def _try_reattach_job(
    attach: Callable[
        [], tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]
    ],
    *,
    job_id: str,
    resubmit_what: str = "the request",
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None] | None:
    """Re-attach to a recorded job (issue #3300), or ``None`` when the caller
    should submit it afresh: the job was never submitted, its outputs cannot
    be collected, it ended in a terminal failure, or it stayed ``interrupted``
    past its grace. Client interrupts, :data:`JOB_UNKNOWN_CODES` and unknown
    launch outcomes propagate so the caller keeps the recorded job ID, as does an
    unconfirmed launch reservation: that job is intact and merely unlaunched.
    A poll-budget overrun is returned as is because the job may still be running.

    ``resubmit_what`` names what gets submitted again in the stderr notice
    (``"that shard"`` for a fleet shard, ``"the request"`` for the single-job
    path, issue #5459).
    """
    try:
        result = attach()
    except BatchClientInterrupted:
        raise
    except BatchError as exc:
        if exc.code in _KEEP_JOB_CODES:
            raise
        print_diagnostic(
            f"klt sim: notice: cannot re-attach batch job {job_id} ({exc.detail}); "
            f"submitting {resubmit_what} again"
        )
        return None
    # A job launched during this attach has already tried the current runner.
    if newly_launched_version_refusal(result) is not None:
        return result
    corners = result[0]
    for code, what in (
        ("batch_job_failed", "had failed"),
        (
            "batch_job_interrupted",
            "stayed interrupted (Spot reclaimed) past its grace",
        ),
    ):
        if corners and all(
            any(d.get("code") == code for d in corner.get("diagnostics") or [])
            for corner in corners
        ):
            sim_batch_observer.report_replaced_job(job_id)
            print_diagnostic(
                f"klt sim: notice: batch job {job_id} {what}; submitting "
                f"{resubmit_what} again"
            )
            return None
    return result


def _try_reattach_shard(
    attach: Callable[
        [], tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]
    ],
    *,
    job_id: str,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None] | None:
    """:func:`_try_reattach_job` for one shard of a fleet run (issue #3300)."""
    return _try_reattach_job(attach, job_id=job_id, resubmit_what="that shard")


def _refuse_beside_unfinished_job(
    config: BatchConfig, job: sim_batch_receipt.ResumableJob
) -> None:
    """Refuse ``--resume`` while a recorded job it cannot attach to may still
    be running (issue #10652). The worker reads one of the deck's includes
    from its own PDK, so the job's result cannot be matched to this deck, and
    a new job would be billed beside it. Only a terminal status lets the
    caller submit afresh; an unreadable one is no evidence that the job ended.
    The receipt is left alone, so repeating the command refuses again."""
    from .sim_batch import (
        BATCH_SHARD_MANIFEST_CODE,
        BATCH_TERMINAL_STATES,
        _read_status,
        _run_subprocess,
        report_job_uri,
    )

    status = _read_status(config, job.job_id, _run_subprocess)
    state = None if status is None else status.get("state")
    if state in BATCH_TERMINAL_STATES:
        return
    seen = "its status could not be read" if status is None else f"state {state!r}"
    raise SimError(
        f"--resume: batch job {job.job_id} may still be running ({seen}), so no "
        "new job was submitted. Its result cannot be reused for this deck, because "
        "the worker reads an include from its own PDK and this host cannot verify "
        f"it: {'; '.join(job.unverifiable)}. To get that job's files, wait until "
        f"`klt sim <request> --job-status {job.job_id}` reports it finished, then "
        f"run `aws s3 cp --recursive {report_job_uri(config, job.job_id)}/outputs/ "
        "<dir>` with the request's bucket and AWS profile. To submit a new job "
        "now, drop --resume",
        code=BATCH_SHARD_MANIFEST_CODE,
    )


def _resume_or_submit_one_job(
    *,
    config: BatchConfig,
    resume_job: sim_batch_receipt.ResumableJob | None,
    resume_grace_s: float,
    submit: Callable[[], _JobResult] | None = None,
    **job_kwargs: Any,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """Run the single-job (unsharded) batch path, re-attaching to
    the selected receipt's job when ``--resume`` recorded one and submitting afresh
    otherwise (issue #5459).

    ``submit`` replaces the fresh one-job submission when another dispatch
    owns it: the shard path follows a receipt's job by these same rules, but
    submits its shards itself (issue #10663).

    This gives the one-job path the policy :func:`_try_reattach_shard` already
    gives a fleet shard (issue #5371). The recorded job waited out the full
    ``batch.interrupted_grace_s`` in the prior run, so the re-attach uses the
    short ``resume_grace_s`` and a job that is *still* ``interrupted`` is
    reported after about one poll instead of burning another full window.
    :func:`_try_reattach_job` then returns ``None``, and the request is
    submitted once -- at most once per invocation -- under a fresh job id with
    the caller's original ``config``. A fresh launch rewrites
    ``batch-receipt.json``, so the spent receipt is replaced with no extra
    bookkeeping.

    A ``batch_poll_timeout`` result is returned as is: that job may still be
    running on the fleet, so resubmitting it would bill the same work twice.
    For the same reason a recorded job that cannot be attached to because the
    worker reads one of its includes is refused until it has finished.

    A receipt still in ``launching`` (issue #10567) does not say whether its
    job was launched. One that never got an instance is launched here under
    its own id and is a fresh job from then on.
    """
    from .sim_batch import _run_batch_job, new_job_id

    if resume_job is not None and resume_job.unverifiable:
        _refuse_beside_unfinished_job(config, resume_job)
    elif resume_job is not None:

        def attach(job_config: BatchConfig, **launch: Any) -> Any:
            return _run_batch_job(
                config=job_config,
                job_id=resume_job.job_id,
                attach=True,
                **launch,
                **job_kwargs,
            )

        if sim_batch_launch_record.never_launched(config, resume_job):
            result = sim_batch_launch_record.relaunch(
                os.path.join(job_kwargs["artifacts_dir"], BATCH_RECEIPT_FILENAME),
                resume_job,
                partial(attach, config, launch_if_unlaunched=True),
            )
        else:
            result = _try_reattach_job(
                lambda: attach(_resume_attach_config(config, resume_grace_s)),
                job_id=resume_job.job_id,
            )
        if result is not None:
            if resume_job.closure_verified:
                sim_batch_receipt.note_closure_verification(result[2], "receipt")
            return result
    if submit is not None:
        return submit()
    return _run_batch_job(
        config=config, job_id=new_job_id(), attach=False, **job_kwargs
    )


def attach_recorded_job(
    *,
    config: _ConfigT,
    job_id: str,
    corner_points: list[Any],
    netlist_path: str,
    batch_netlist: BatchNetlist,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    artifacts_dir: str,
    request: dict[str, Any],
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """``--attach <job_id>`` on an unsharded request (issue #2978): verify the
    request against the local submit receipt -- its request digest, top-deck
    digest and, since issue #8400, include-closure key, each before any poll,
    collection or launch -- then collect the job without submitting it.
    ``BatchError`` becomes the ``SimError`` every backend entry point raises.
    """
    from .sim_batch import _run_batch_job

    receipt_verified = sim_batch_receipt.check_attach_receipt(
        artifacts_dir,
        job_id,
        request,
        batch_netlist.sha256,
        batch_netlist.closure_key(),
    )
    try:
        corners, engine_version, environment = _run_batch_job(
            config=config,
            job_id=job_id,
            corner_points=corner_points,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            request=request,
            measurements_spec=measurements_spec,
            request_dir=request_dir,
            attach=True,
            batch_netlist=batch_netlist,
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if receipt_verified:
        sim_batch_receipt.note_closure_verification(environment, "receipt")
    return corners, engine_version, environment
