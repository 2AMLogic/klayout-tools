"""Run a paid batch launch and reconcile a local provisioning timeout."""

from __future__ import annotations

import re
import subprocess
from typing import TYPE_CHECKING

from .sim_batch_contract import _BATCH_LAUNCH_TIMEOUT_S, BatchError
from .sim_batch_launch import _classify_launch_failure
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
    first: a job that finishes in between is then seen by its status.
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
    return listed or status is not None


def run_paid_launch(
    config: BatchConfig,
    job_id: str,
    argv: list[str],
    run: remote_transport.CommandRunner,
) -> bool:
    """Run the paid command once and report whether allocation is confirmed."""
    try:
        result = _run_checked(
            run,
            argv,
            _BATCH_LAUNCH_TIMEOUT_S,
            "batch-fleet-provision.sh launch",
            classify=_classify_launch_failure,
            launch_profile=config.image_profile,
            redact=config.bucket,
        )
    except BatchError as exc:
        if not isinstance(exc.__cause__, subprocess.TimeoutExpired):
            raise
        if _launch_evidence(config, job_id, run):
            return True
        raise BatchLaunchUnknown(job_id, str(exc)) from exc
    return (
        re.search(
            r"(?m)^launched [1-9][0-9]* instance\(s\) for job "
            rf"{re.escape(job_id)}\s*$",
            result.stdout or "",
        )
        is not None
    )
