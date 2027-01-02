"""Run a paid batch launch and reconcile a local provisioning timeout."""

from __future__ import annotations

import contextlib
import re
import subprocess
from collections.abc import Callable
from typing import TYPE_CHECKING

from . import sim_batch_observer
from ._broken_pipe import print_best_effort
from .sim_batch_contract import (
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    SIM_IMAGE_PROFILES,
    BatchError,
)
from .sim_batch_launch import _classify_launch_failure, hold_launch, is_refusal
from .sim_batch_launch_process import LaunchCleanupTimeout
from .sim_batch_refusal import BatchLaunchUnknown
from .sim_batch_transport import _read_status, _run_checked
from .sim_errors import SimError

if TYPE_CHECKING:
    from . import remote_transport
    from .sim_batch import BatchConfig


def _launch_evidence(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> bool:
    """Check each independent source once, including when the other is unreadable.

    The inventory is transient and the status object persists, so it is read
    first: a job that finishes in between is then seen by its status. A batch
    set learns that state at once, since the next read can block (#12638).
    """
    from .sim_batch_fleet_status import read_fleet_inventory

    try:
        jobs = read_fleet_inventory(config, runner=run)["jobs"]
    except SimError:
        jobs = []
    listed = any(job["job_id"] == job_id for job in jobs)
    try:
        status = _read_status(config, job_id, run)
    except (BatchError, UnicodeError):
        status = None
    state = (status or {}).get("state")
    if state in (*BATCH_TERMINAL_STATES, *BATCH_WAITING_STATES):
        sim_batch_observer.report_launch_timeout(job_id, state)
    return listed or status is not None


def _timed_out(exc: BaseException) -> bool:
    return isinstance(exc, BatchError) and isinstance(
        exc.__cause__, subprocess.TimeoutExpired
    )


class IncompleteCleanup(str):
    """The usual ``launch_unknown`` phase, with local evidence for the shard map."""

    fields: dict[str, bool | int]

    def __new__(cls, pid: int) -> IncompleteCleanup:
        phase = super().__new__(cls, "launch_unknown")
        phase.fields = {"local_cleanup_incomplete": True, "local_launcher_pid": pid}
        return phase


def _timeout_phase(job_id: str, exc: BatchError) -> str:
    if not isinstance(exc.__cause__, LaunchCleanupTimeout):
        return "launch_unknown"
    pid = exc.__cause__.launcher_pid
    print_best_effort(
        f"klt sim: warning: local cleanup incomplete after launch timeout for job "
        f"{job_id}. The launcher (PID {pid}) or its children may still request "
        "a paid instance."
    )
    return IncompleteCleanup(pid)


def run_paid_launch(
    config: BatchConfig,
    job_id: str,
    argv: list[str],
    run: remote_transport.CommandRunner,
    *,
    on_phase: Callable[[str], None],
    abort: Callable[[], None] | None,
) -> bool:
    """Run the paid command once and report whether allocation is confirmed.

    The command holds the launch gate (issues #11274, #11975), not the reads
    that reconcile its timeout: the gate is taken before ``launching`` is
    recorded and released before them.
    """
    try:
        with hold_launch(job_id, abort), sim_batch_observer.launch_phase(on_phase):
            try:
                result = _run_checked(
                    run,
                    argv,
                    config.launch_timeout_s,
                    "batch-fleet-provision.sh launch",
                    classify=_classify_launch_failure,
                    launch_profile=config.image_profile,
                    redact=config.bucket,
                )
            except (BatchError, KeyboardInterrupt) as exc:
                # Anything else stopped the command before it started, and the
                # phase that follows settles the doubt.
                if not (_timed_out(exc) or is_refusal(exc)):
                    # A failed write keeps the outcome unknown, the safe side.
                    with contextlib.suppress(SimError, OSError):
                        on_phase("launch_ended")
                raise
    except BatchError as exc:
        if not _timed_out(exc):
            raise
        # Record the doubt first: the reads below can be interrupted, or still
        # be blocked when a batch set reports this job (#12638).
        sim_batch_observer.report_launch_timeout(job_id)
        on_phase(_timeout_phase(job_id, exc))
        if _launch_evidence(config, job_id, run):
            return True
        hint = None
        if config.image_profile in SIM_IMAGE_PROFILES:
            hint = (
                "Set the per-launch limit with batch.launch_timeout_s "
                "in the testbench JSON."
            )
        raise BatchLaunchUnknown(job_id, str(exc), recovery_hint=hint) from exc
    return (
        re.search(
            r"(?m)^launched [1-9][0-9]* instance\(s\) for job "
            rf"{re.escape(job_id)}\s*$",
            result.stdout or "",
        )
        is not None
    )
