"""The failure of one place-and-route batch unit, on the client (issue #11572).

``place_and_route_batch._job_failure`` builds its error from here: the
runner's own klt envelope when one was collected, else a stderr tail
(:func:`klayout_tools._batch_common.job_failure_parts`), closed by saying
where the job's files are. What the runner had written is installed first,
under the unit's directory and apart from any earlier run's artifacts, so a
crashed stage or a job ended at its ceiling can be diagnosed from what
``klt`` returns. A module of its own because ``place_and_route_batch`` is at
its file-size ceiling; it imports nothing from that module.
"""

from __future__ import annotations

import os
import shutil
from typing import Any

from . import _batch_common, sim_batch
from ._batch_collect import remote_stderr_tail, runner_error
from .place_and_route_batch_job import BATCH_THREADS_EXCEED_VCPUS_CODE

#: Directory, under a failed unit's ``output_dir``, that holds the runner's
#: stage tree as far as its job got; see :func:`failed_artifacts_dir`.
FAILED_ARTIFACTS_DIRNAME = "failed-{job_id}"


def failed_artifacts_dir(unit_dir: str, job_id: str) -> str:
    """Where a failed job's stage tree is installed: a directory of its own
    under the unit's.

    A successful job's artifacts land in ``unit_dir`` itself, where
    ``--check``/``--rerun`` and ``--resume`` read a run. A failed job's are
    partial: placed there they would merge with whatever an earlier run left
    -- its later ``*.commit.json`` records reading as stages this job
    finished -- so they go beside them instead, named for the job, and
    nothing reads the two together.
    """
    return os.path.join(unit_dir, FAILED_ARTIFACTS_DIRNAME.format(job_id=job_id))


def install_partial_artifacts(artifacts: str, unit_dir: str, job_id: str) -> str | None:
    """Copy a failed job's collected ``artifacts/`` into
    :func:`failed_artifacts_dir` and return that directory, or ``None`` when
    nothing was collected (the job died before its stage tree existed, or
    its ``outputs/`` never arrived)."""
    try:
        with os.scandir(artifacts) as entries:
            if next(entries, None) is None:
                return None
    except OSError:
        return None
    target = failed_artifacts_dir(unit_dir, job_id)
    shutil.copytree(artifacts, target, dirs_exist_ok=True)
    return target


def failure_message(
    config: sim_batch.BatchConfig,
    job_id: str,
    status: dict[str, Any],
    collected: str,
    note: str,
    unit_dir: str,
) -> tuple[str, str | None]:
    """``(message, code)`` for a job that did not finish ``done``: the
    runner's own klt error when one can be recovered from the collected
    outputs, else a stderr tail under the full log's location.

    The runner's stage tree as far as the job got is installed under
    ``unit_dir`` first, and the message closes by saying where the files
    are: that directory, and the job's ``outputs/`` on S3 either way -- the
    bucket elided as for ``harness.log``. The message has no trailing
    no-local-fallback clause; the caller appends its own.
    """
    error, error_note = runner_error(collected)
    job_uri = sim_batch.report_job_uri(config, job_id).rstrip("/")
    outputs_uri = job_uri + "/outputs/"
    installed = install_partial_artifacts(
        os.path.join(collected, sim_batch.BATCH_ARTIFACTS_DIRNAME), unit_dir, job_id
    )
    message, code, _ = _batch_common.job_failure_parts(
        job_id=job_id,
        state=str(status.get("state") or ""),
        exit_code=sim_batch.status_exit_code(status),
        detail="",
        runner_error=error,
        note="; ".join(item for item in (note, error_note) if item),
        stderr_tail=remote_stderr_tail(collected),
        harness_log=job_uri + "/harness.log",
    )
    if code == BATCH_THREADS_EXCEED_VCPUS_CODE:
        message += f" (instance type: {status.get('instance_type') or 'unknown'})"
    message += (
        f" -- stage files written so far: {installed} (collected from {outputs_uri})"
        if installed is not None
        else f" -- the job's outputs: {outputs_uri}"
    )
    return message, code


__all__ = [
    "FAILED_ARTIFACTS_DIRNAME",
    "failure_message",
    "failed_artifacts_dir",
    "install_partial_artifacts",
]
