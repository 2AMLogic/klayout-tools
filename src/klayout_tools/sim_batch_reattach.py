"""Interrupted-job and re-attach policy for ``klt sim`` (issues #2992, #3300,
#5371, #5459, #8518); split out of :mod:`sim_batch` to keep it under its
file-size ceiling."""

from __future__ import annotations

import contextlib
import contextvars
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any, TypeVar

from . import sim_batch_launch_process as launch_process
from . import (
    sim_batch_launch_receipt,
    sim_batch_launch_record,
    sim_batch_launch_seen,
    sim_batch_never_launched,
    sim_batch_observer,
    sim_batch_receipt,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_attach_probe import AllocationIdentified, UnlaunchedJob
from .sim_batch_capacity import CapacityWaitObserved
from .sim_batch_contract import (
    BATCH_RECEIPT_FILENAME,
    BATCH_TERMINAL_STATES,
    BatchError,
    BatchJobInterrupted,
)
from .sim_batch_corner_jobs import AttachEvidence
from .sim_batch_failure import UNUSABLE_OUTPUT_CODES
from .sim_batch_runner_version import newly_launched_version_refusal
from .sim_errors import SimError
from .sim_netlist_scope import UNVERIFIED_CLOSURE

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

_ConfigT = TypeVar("_ConfigT", bound="BatchConfig")

_JobResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


@dataclass
class Followed:
    """The recorded job a ``--resume`` is following (issue #10663)."""

    job_id: str
    #: The ``request_sha256`` the job was submitted under. The resume may have
    #: regrouped the request since; the worker's records still carry this one.
    submitted_sha256: str | None
    #: A shard or partial dispatch must join these rows to units by ID.
    require_corner_ids: bool
    #: Why completed units may exist that this run could not read or install.
    collection_error: str | None = None


# Collection runs synchronously. A future thread-pool handoff for this job
# must propagate its context; fresh capacity-retry shards have their own jobs.
_FOLLOWED: contextvars.ContextVar[Followed | None] = contextvars.ContextVar(
    "klt_followed_batch_job", default=None
)


@contextlib.contextmanager
def following(
    job_id: str, receipt: dict[str, Any], *, require_corner_ids: bool
) -> Iterator[Followed]:
    """Collect ``job_id`` as the submission its ``receipt`` recorded."""
    digest = receipt.get("request_sha256")
    followed = Followed(
        job_id, digest if isinstance(digest, str) else None, require_corner_ids
    )
    token = _FOLLOWED.set(followed)
    try:
        yield followed
    finally:
        _FOLLOWED.reset(token)


def followed_job(job_id: str) -> Followed | None:
    followed = _FOLLOWED.get()
    return followed if followed and followed.job_id == job_id else None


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
    manifest: _ShardManifest | None, index: int | None, job_id: str
) -> Callable[[str], None] | None:
    """The poller's ``on_state`` for shard ``index``: stamp ``interrupted_at``
    into the shard map the first time the job is seen ``interrupted`` (issue
    #8518), so the stall is visible in the map without reading stderr, and
    move a shard still ``launching`` to ``launched`` once any state of its
    job has been read (issue #10670): the launch went through, so no later
    ``--resume`` may wait it out as never started and pay for it twice. A
    shard already ``launched`` is not advanced -- it stays under its job id
    until its outputs collect, and ``--resume`` harvests it as before.
    ``None`` when there is no shard map to stamp."""
    if manifest is None or index is None:
        return None

    def _on_state(state: str) -> None:
        if state:  # a status.json with no state says nothing about the job
            sim_batch_launch_seen.record_observed_launch(manifest, index, job_id, state)
        if state == "interrupted":
            manifest.mark_interrupted(index)

    return _on_state


def _launch_attached_if_unlaunched(
    config: BatchConfig,
    job_id: str,
    *,
    runner: remote_transport.CommandRunner | None,
    now: Callable[[], str],
    notify: Callable[[str], None],
    record: tuple[str, tuple[_ShardManifest, int] | None],
    admit_dispatch: Callable[..., None] | None = None,
    confirm_queued: bool = False,
    launch_kwargs: dict[str, Any] | None = None,
    launch_receipt: dict[str, Any] | None = None,
) -> tuple[str | None, CapacityWaitObserved | None]:
    """Launch a re-attached job the shard map says was never launched (issue
    #3896). A harness status or positive evidence of an allocation already
    identifies a launched job. Returns the launch timestamp and capacity wait
    (issue #9729), or ``(None, None)`` when no launch was needed.

    A launch here completes and writes ``launch_receipt`` (issue #11678)."""
    from .sim_batch import _run_subprocess, launch_single_job

    kwargs = dict(launch_kwargs or {})
    job = UnlaunchedJob(
        config,
        job_id,
        runner if runner is not None else _run_subprocess,
        confirm_queued=confirm_queued,
        record=record,
        notify=notify,
        client_abort=kwargs.pop("abort", None),
    )
    try:
        with launch_process.stoppable_transfers(job_id):  # its probes too
            job.confirm_unstarted()
            if admit_dispatch is not None:
                admit_dispatch(job.confirm_unstarted)
            with sim_batch_observer.guard_attached_launch(job.check_allocation):
                observed = launch_single_job(
                    config,
                    job_id,
                    runner=runner,
                    on_phase=job.on_phase,
                    abort=job.queued,
                    **kwargs,
                )
    except AllocationIdentified:
        notify("launched")  # keep polling the original job; never launch it again
        return None, None
    launched_at = now()
    sim_batch_launch_receipt.record_launch(record, launch_receipt, observed)
    notify("launched")
    print_diagnostic(
        f"klt sim: batch job {job_id} had been submitted but never "
        "launched; launched it"
    )
    return launched_at, observed


def _try_reattach_job(
    attach: Callable[[], _JobResult],
    *,
    job_id: str,
    resubmit_what: str = "the request",
    admit_replacement: Callable[[bool], None] | None = None,
) -> _JobResult | None:
    """Re-attach to a recorded job (issue #3300), or ``None`` when the caller
    should submit it afresh: the job was never submitted, its outputs cannot
    be collected, it failed, it was cancelled before launch, or it stayed
    ``interrupted`` past its grace. Client interrupts, an inconclusive lookup
    (:mod:`~.sim_batch_job_lookup`), an unknown launch outcome
    (``batch_launch_unknown``, issue #10665) and an unconfirmed launch
    reservation propagate, so the caller keeps the recorded job ID, as does a
    failure beside a job last seen at work (issue #10670).
    A poll-budget overrun is returned as is because the job may still be running.

    ``resubmit_what`` names what gets submitted again in the stderr notice
    (``"that shard"`` for a fleet shard, ``"the request"`` for the single-job
    path, issue #5459).

    ``admit_replacement`` may refuse a fresh submission that needs replanning.
    """
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE

    message: str | None
    grace_expired = False
    try:
        result = attach()
    except BatchError as exc:
        replaceable = (BATCH_UNKNOWN_JOB_CODE, *UNUSABLE_OUTPUT_CODES)
        if not isinstance(exc, sim_batch_launch_seen.UnlaunchedJobUnusable) and (
            isinstance(exc, sim_batch_launch_seen.JobStillAtWork)
            or exc.code not in replaceable
        ):
            raise
        message = f"cannot re-attach batch job {job_id} ({exc.detail})"
    else:
        message = _reattach_replacement_reason(result, job_id)
        if message is None:
            return result
        # Only a poll that waited out the interrupted grace reports interrupted_s.
        grace_expired = bool(result[2] and "interrupted_s" in result[2])
    if admit_replacement is not None:
        admit_replacement(grace_expired)
    sim_batch_observer.report_replaced_job(job_id)
    print_diagnostic(f"klt sim: notice: {message}; submitting {resubmit_what} again")
    return None


def _reattach_replacement_reason(
    result: tuple[list[dict[str, Any]], str | None, dict[str, Any] | None], job_id: str
) -> str | None:
    # A job launched during this attach has already tried the current runner.
    if newly_launched_version_refusal(result) is not None:
        return None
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
            return f"batch job {job_id} {what}"
    return None


def _refuse_beside_unfinished_job(
    config: BatchConfig, job: sim_batch_receipt.ResumableJob
) -> None:
    """Refuse ``--resume`` while a recorded job it cannot attach to may still
    be running. Only a terminal status lets the caller submit afresh."""
    from .sim_batch import (
        BATCH_SHARD_MANIFEST_CODE,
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
        f"{job.reuse_blocker}. To get that job's files, wait until "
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
    **job_kwargs: Any,
) -> _JobResult:
    """Follow the receipt if possible, otherwise submit one fresh job."""
    from .sim_batch import _run_batch_job, new_job_id

    if resume_job is not None:
        with following(
            resume_job.job_id,
            resume_job.receipt,
            require_corner_ids=job_kwargs.get("explicit_points") is not None,
        ):
            result = _resume_one_job(
                config=config,
                resume_job=resume_job,
                resume_grace_s=resume_grace_s,
                **job_kwargs,
            )
        if result is not None:
            return result
    return _run_batch_job(
        config=config, job_id=new_job_id(), attach=False, **job_kwargs
    )


def _resume_one_job(
    *,
    config: BatchConfig,
    resume_job: sim_batch_receipt.ResumableJob,
    resume_grace_s: float,
    **job_kwargs: Any,
) -> _JobResult | None:
    """Follow the recorded job. Return None when the caller can replace it.

    An uncertain launch is recovered under its original ID. A previously
    launched job gets the short interrupted grace since the first run already
    waited. The caller owns any fresh dispatch, whether one job or shards.
    """
    from .sim_batch import _run_batch_job

    if resume_job.reuse_blocker:
        _refuse_beside_unfinished_job(config, resume_job)
        return None

    def attach(job_config: BatchConfig, **launch: Any) -> _JobResult:
        return _run_batch_job(
            config=job_config,
            job_id=resume_job.job_id,
            attach=True,
            **launch,
            **job_kwargs,
        )

    if sim_batch_never_launched.never_launched(config, resume_job):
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
    if result is not None and resume_job.closure_verified:
        sim_batch_receipt.note_closure_verification(result[2], "receipt")
    return result


def attach_recorded_job(
    *,
    config: _ConfigT,
    job_id: str,
    attach_evidence: AttachEvidence,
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
    """``--attach <job_id>`` on a job or shard (issue #2978): verify the
    request against the local submit receipt -- its request digest, top-deck
    digest and, since issue #8400, include-closure key, each before any poll,
    collection or launch -- then collect the job without submitting it.
    A closure that only the nonces of worker-read includes keep from the
    receipt's is collected too, and the report names those entries as
    unverified (issue #11346).
    ``BatchError`` becomes the ``SimError`` every backend entry point raises.
    """
    from .sim_batch import _run_batch_job
    from .sim_batch_submit_contract import mapped_submission

    checked = sim_batch_receipt.check_attach_receipt(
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
            attach_evidence=attach_evidence,
            batch_netlist=batch_netlist,
            recorded_submission=mapped_submission(artifacts_dir, job_id),
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if checked.closure_verified:
        sim_batch_receipt.note_closure_verification(environment, "receipt")
    elif checked.unverified and environment is not None:
        environment[UNVERIFIED_CLOSURE] = list(checked.unverified)
    return corners, engine_version, environment
