"""Run a paid batch launch and reconcile an uncertain outcome."""

from __future__ import annotations

import contextlib
import re
import subprocess
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING

from . import sim_batch_launch_bounds, sim_batch_observer
from .sim_batch_contract import SIM_IMAGE_PROFILES, BatchError
from .sim_batch_launch import _classify_launch_failure, hold_launch, is_refusal
from .sim_batch_launch_record import ALLOCATION_STATES
from .sim_batch_refusal import BatchLaunchUnknown
from .sim_batch_transport import _read_status, _run_checked
from .sim_errors import SimError

if TYPE_CHECKING:
    from . import remote_transport
    from .sim_batch import BatchConfig
    from .sim_batch_launch_bounds import LaunchBounds


def _launch_evidence(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    within_s: float | None,
    *,
    require_allocation: bool,
) -> bool:
    """For sim, require a listed instance or a state only a launched job reports.
    Other batch verbs resume their normal poll on any readable status, including
    a terminal cancellation.

    Check each independent source once, including when the other is unreadable.

    The inventory is transient and the status object persists, so it is read
    first: a job that finishes in between is then seen by its status. Under a
    recovery bound (``within_s``, issue #12243) the inventory leaves the status
    read some of it: 10 s, or half of a shorter bound.
    """
    from .sim_batch_fleet_status import read_fleet_inventory

    inventory_s = None if within_s is None else max(within_s - 10.0, within_s / 2)
    try:
        jobs = read_fleet_inventory(config, runner=run, within_s=inventory_s)["jobs"]
    except SimError:
        jobs = []
    listed = any(job["job_id"] == job_id for job in jobs)
    try:
        status = _read_status(config, job_id, run)
    except (BatchError, UnicodeError):
        status = None
    return listed or (
        status is not None
        and (not require_allocation or status.get("state") in ALLOCATION_STATES)
    )


def _timeout_of(exc: BaseException) -> subprocess.TimeoutExpired | None:
    cause = exc.__cause__ if isinstance(exc, BatchError) else None
    return cause if isinstance(cause, subprocess.TimeoutExpired) else None


def _timeout_hint(
    config: BatchConfig,
    bounds: LaunchBounds | None,
    cause: subprocess.TimeoutExpired,
    limit_s: float,
) -> str | None:
    """Name the knob that set the limit a timed-out launch was stopped at."""
    if bounds is not None and bounds.budget_bounded(cause, limit_s):
        return (
            "Raise --wait-for-capacity or batch.capacity_wait_s to give a "
            "launch longer."
        )
    if config.image_profile in SIM_IMAGE_PROFILES:
        return (
            "Set the per-launch limit with batch.launch_timeout_s "
            "in the testbench JSON."
        )
    return None


def run_paid_launch(
    config: BatchConfig,
    job_id: str,
    argv: list[str],
    run: remote_transport.CommandRunner,
    *,
    on_phase: Callable[[str], None],
    abort: Callable[[], None] | None,
    bounds: LaunchBounds | None = None,
) -> bool:
    """Run the paid command once and report whether allocation is confirmed.

    The command holds the launch gate (issues #11274, #11975), not the reads
    that reconcile its timeout: the gate is taken before ``launching`` is
    recorded and released before them. With ``bounds`` (a ``klt sim`` launch,
    issue #12243) the command is sent only before the deadline and cut off at
    it, and the reads after a timeout are bounded too.
    """
    limit_s = config.launch_timeout_s
    sent_at = 0.0
    dispatching = False  # a timeout ahead of the command is an admission read's
    try:
        with (
            hold_launch(job_id, abort, bounds=bounds),
            sim_batch_launch_bounds.admitting(bounds),
            sim_batch_observer.launch_phase(on_phase),
        ):
            watching: AbstractContextManager[float] = contextlib.nullcontext(limit_s)
            if bounds is not None:
                sent_at = bounds.monotonic()
                bounds.attempt += 1
                phase = f"launch attempt {bounds.attempt}"
                watching = bounds.watching(phase, limit_s, paid=True)
            try:
                with watching as timeout_s:
                    dispatching = True
                    result = _run_checked(
                        run,
                        argv,
                        timeout_s,
                        "batch-fleet-provision.sh launch",
                        classify=_classify_launch_failure,
                        launch_profile=config.image_profile,
                        redact=config.bucket,
                    )
            except (BatchError, KeyboardInterrupt) as exc:
                if bounds is not None and is_refusal(exc):
                    bounds.refused(bounds.monotonic() - sent_at)
                # Anything else stopped the command before it started, and the
                # phase that follows settles the doubt.
                if not (
                    _timeout_of(exc)
                    or is_refusal(exc)
                    or getattr(exc, "not_launched", False)
                ):
                    # A failed write keeps the outcome unknown, the safe side.
                    with contextlib.suppress(SimError, OSError):
                        on_phase("launch_ended")
                raise
    except (BatchError, UnicodeError) as exc:
        cause = _timeout_of(exc)
        if not dispatching or (cause is None and not isinstance(exc, UnicodeError)):
            raise
        # Record the doubt first: the reads below can be interrupted.
        on_phase("launch_unknown")
        detail = (
            str(exc)
            if cause is not None
            else "The paid launch returned unreadable output"
        )
        reads, within_s = run, None
        if bounds is not None:
            reads, within_s = bounds.recovery_runner(run, timed_out=cause is not None)
            if cause is not None:
                detail = f"{detail}. {bounds.timeout_note(cause, limit_s)}"
        if _launch_evidence(
            config, job_id, reads, within_s, require_allocation=bounds is not None
        ):
            return True
        hint = (
            _timeout_hint(config, bounds, cause, limit_s) if cause is not None else None
        )
        raise BatchLaunchUnknown(job_id, detail, recovery_hint=hint) from exc
    return (
        re.search(
            r"(?m)^launched [1-9][0-9]* instance\(s\) for job "
            rf"{re.escape(job_id)}\s*$",
            result.stdout or "",
        )
        is not None
    )
