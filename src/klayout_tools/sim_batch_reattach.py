"""Interrupted-job and re-attach policy for ``klt sim`` (issues #2992, #3300,
#5371, #5459, #8518); split out of :mod:`sim_batch` to keep it under its
file-size ceiling."""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any, TypeVar

from . import sim_batch_receipt
from .sim_batch_contract import (
    BatchClientInterrupted,
    BatchError,
    BatchJobInterrupted,
)
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig, _ShardManifest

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
    past its grace. A client interrupt is never swallowed, and a poll-budget
    overrun is returned as is -- that job may still be running, so
    resubmitting would bill it twice.

    ``resubmit_what`` names what gets submitted again in the stderr notice
    (``"that shard"`` for a fleet shard, ``"the request"`` for the single-job
    path, issue #5459).
    """
    try:
        result = attach()
    except BatchClientInterrupted:
        raise
    except BatchError as exc:
        print(
            f"klt sim: notice: cannot re-attach batch job {job_id} ({exc}); "
            f"submitting {resubmit_what} again",
            file=sys.stderr,
        )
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
            print(
                f"klt sim: notice: batch job {job_id} {what}; submitting "
                f"{resubmit_what} again",
                file=sys.stderr,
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


def _resume_or_submit_one_job(
    *,
    config: BatchConfig,
    resume_job_id: str | None,
    resume_grace_s: float,
    **job_kwargs: Any,
) -> tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]:
    """Run the single-job (unsharded) batch path, re-attaching to
    ``resume_job_id`` when ``--resume`` recorded one and submitting afresh
    otherwise (issue #5459).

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
    """
    from .sim_batch import _run_batch_job, new_job_id

    if resume_job_id is not None:
        result = _try_reattach_job(
            lambda: _run_batch_job(
                config=_resume_attach_config(config, resume_grace_s),
                job_id=resume_job_id,
                attach=True,
                **job_kwargs,
            ),
            job_id=resume_job_id,
        )
        if result is not None:
            _note_receipt_verification(result[2], job_kwargs)
            return result
    return _run_batch_job(
        config=config, job_id=new_job_id(), attach=False, **job_kwargs
    )


def attach_recorded_job(
    *,
    config: _ConfigT,
    job_id: str,
    corner_points: list[Any],
    netlist_path: str,
    netlist_sha256: str | None,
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
        netlist_sha256,
        sim_batch_receipt.closure_identity(request, netlist_path),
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
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if receipt_verified:
        sim_batch_receipt.note_closure_verification(environment, "receipt")
    return corners, engine_version, environment


def _note_receipt_verification(
    environment: dict[str, Any] | None, job_kwargs: dict[str, Any]
) -> None:
    """Stamp a re-attached job's environment when the submit receipt recorded
    the include-closure key the resumed request carries (issue #8400): that
    is what binds the report's closure to the submitted inputs when the
    runner itself reported none. A fresh submit never reaches this."""
    closure = job_kwargs.get("netlist_closure")
    if sim_batch_receipt.receipt_closure_verified(job_kwargs["artifacts_dir"], closure):
        sim_batch_receipt.note_closure_verification(environment, "receipt")
