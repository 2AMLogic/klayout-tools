"""Status and contract probes before a resumed fleet is planned.

The harvest probes a shard's ``status.json`` to learn whether the job is
terminal, then collects a terminal one through the attach machinery -- whose
poll opens by reading the same ``status.json`` again. :func:`reusing_status`
answers that first poll read from the status the probe already holds, so each
launched shard costs one remote read, not two. Done through the command-runner
seam rather than a new parameter threaded down the poll path: ``sim_batch`` is
at its file-size ceiling and cannot take the plumbing."""

from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from typing import Any

from . import remote_transport, sim_batch, sim_batch_observer, sim_batch_shard_map
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BATCH_JOB_CANCELLED_CODE, CANCELLED_STATE
from .sim_batch_launch_record import instance_listed, shard_launch_unconfirmed
from .sim_batch_launch_seen import observed_state
from .sim_batch_resume_map import _entry_index, observe_resume_state


def reusing_status(
    status: dict[str, Any] | None, job_id: str
) -> remote_transport.CommandRunner:
    """A command runner that serves ``job_id``'s *first* ``status.json`` read
    from ``status`` and sends every other call -- later status reads, the job
    and output transfers -- to the live transport. Without a ``status`` (the
    probe read nothing) it serves nothing and is the live transport.

    The live transport is looked up per call, so a patched
    ``sim_batch._run_subprocess`` is honoured exactly as for the default
    runner. A read that does not match (a different job, or an argv shape this
    does not recognise) is simply not served: the cost is the extra read this
    exists to save, never a wrong answer."""
    suffix = f"/{job_id}/status.json"
    pending = [status is not None]

    def run(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        if (
            pending[0]
            and len(argv) >= 2
            and argv[-1] == "-"
            and argv[-2].endswith(suffix)
        ):
            pending[0] = False
            return subprocess.CompletedProcess(argv, 0, json.dumps(status), "")
        return sim_batch._run_subprocess(argv, timeout_s)

    return run


def _skip_notice(entry: dict[str, Any], reason: str) -> None:
    """One stderr line for a shard the harvest leaves for the dispatch
    (issue #7115): a silent skip is indistinguishable from no probe."""
    print_diagnostic(
        f"klt sim: notice: --resume did not harvest shard "
        f"{_entry_index(entry)} (job {entry.get('job_id')}): {reason}"
    )


def _reattach_notice(job_id: str, exc: Exception) -> None:
    """Report the job and cause of a failed re-attach."""
    print_diagnostic(
        f"klt sim: notice: --resume could not re-attach to shard job {job_id} ({exc})"
    )


def expired_interruption(config: sim_batch.BatchConfig, entry: dict[str, Any]) -> bool:
    return config.interrupted_grace_s > 0 and bool(
        entry.get(sim_batch_shard_map.INTERRUPTED_GRACE_EXPIRED)
    )


def _replace_cancelled(
    config: sim_batch.BatchConfig, entry: dict[str, Any], replacement_jobs: set[str]
) -> bool:
    """Clear a shard job read ``cancelled`` for replacement; the fleet never
    launches it again. ``cancelled`` is only a marker on ``status.json``
    (#9375), so ``False`` -- nothing cleared -- while the inventory lists an
    instance for the job, or cannot show that it does not."""
    job_id = str(entry["job_id"])
    if instance_listed(config, job_id, sim_batch._run_subprocess) is not False:
        return False
    replacement_jobs.add(job_id)
    _skip_notice(entry, "cancelled; planning a replacement")
    return True


def _wait_out_interruption(
    config: sim_batch.BatchConfig, entry: dict[str, Any]
) -> None:
    """Give an interrupted job the resume grace before it is read again: about
    one poll, as a re-attach waits (issue #5371)."""
    wait_s = max(config.poll_interval_s, sim_batch._RESUME_INTERRUPTED_GRACE_S)
    print_diagnostic(
        f"klt sim: notice: --resume found shard {_entry_index(entry)} "
        f"(job {entry.get('job_id')}) interrupted; reading it again in {wait_s:g}s"
    )
    time.sleep(wait_s)


def _settled_status(
    config: sim_batch.BatchConfig,
    entry: dict[str, Any],
    probed: dict[str, str | None],
    publish_map: Callable[[str], None],
    read_status: Callable[[sim_batch.BatchConfig, str], dict[str, Any] | None],
) -> tuple[dict[str, Any] | None, str, bool]:
    """The job's last status and state, and whether its interrupted grace has
    expired. An interrupted job is settled here, before the dispatch is grouped,
    so a replacement can be re-split under the current limits (issue #12247)."""
    job_id = str(entry["job_id"])

    def probe() -> tuple[dict[str, Any] | None, str]:
        status = read_status(config, job_id)
        state = observed_state(status)
        observe_resume_state(entry, state, probed, publish_map)
        return status, state

    if not expired_interruption(config, entry):
        status, state = probe()
        if state != "interrupted" or config.interrupted_grace_s <= 0:
            return status, state, False
        _wait_out_interruption(config, entry)
        status, state = probe()
        if state != "interrupted":
            return status, state, False
    # Check the contract first so the subsequent status read can catch a
    # fleet relaunch or completion before admitting a replacement.
    sim_batch.require_recorded_job(config, job_id)
    status, state = probe()
    return status, state, True


def terminal_resume_status(
    config: sim_batch.BatchConfig,
    entry: dict[str, Any],
    probed: dict[str, str | None],
    publish_map: Callable[[str], None],
    replacement_jobs: set[str],
    read_status: Callable[[sim_batch.BatchConfig, str], dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Return a status to collect, or leave the outstanding job for dispatch.
    A job still interrupted after its grace joins ``replacement_jobs``. Raises
    for a cancelled job that cannot be replaced yet."""
    job_id = str(entry["job_id"])
    status, state, recheck = _settled_status(
        config, entry, probed, publish_map, read_status
    )
    if state == CANCELLED_STATE:
        if not _replace_cancelled(config, entry, replacement_jobs):
            raise sim_batch.BatchError(
                f"job {job_id} was cancelled, but the fleet inventory still lists "
                "an instance for it or could not be read, so it was not replaced. "
                "Repeat --resume once `klt sim <request> --list-jobs` shows none",
                code=BATCH_JOB_CANCELLED_CODE,
            )
    elif state in sim_batch.BATCH_TERMINAL_STATES:
        return status
    elif recheck and state == "interrupted":
        replacement_jobs.add(job_id)
        sim_batch_observer.report_replaced_job(job_id)
        _skip_notice(entry, "still interrupted after its grace; planning a replacement")
    elif status is None:
        # An unconfirmed paid launch is never replaced: dispatch waits for it.
        # Any other ``launching`` shard is checked against its ``job.json``
        # here; dispatch then polls it, or launches the recorded job again
        # once nothing shows it ever got an instance (#11574).
        if not (recheck or shard_launch_unconfirmed(entry)):
            sim_batch.require_recorded_job(config, job_id)
        _skip_notice(entry, "status unreadable")
    else:
        _skip_notice(entry, f"remote state {state}")
    return None
