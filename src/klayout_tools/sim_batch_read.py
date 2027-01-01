"""Read a submitted job's own objects by id, including its inputs for
``--attach`` (#11486) and its runner version for ``--job-status`` (#12412).
Submits and launches nothing.
"""

from __future__ import annotations

import json
import subprocess

from . import _warn, remote_transport, sim_batch, sim_batch_transport

# The small, optional identity read should not wait out a bulk transfer timeout.
_RUNNER_IDENTITY_TIMEOUT_S = 10.0


def read_job_object(
    config: sim_batch.BatchConfig,
    job_id: str,
    key: str,
    destination: str,
    *,
    runner: remote_transport.CommandRunner | None = None,
    label: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """``aws s3 cp s3://<prefix>/<job-id>/<key> <destination>``: one object of
    the job ``job_id``, ``key`` being its path under the job's prefix
    (``job.json``, ``inputs/<name>``). ``destination`` is a local path, or
    ``-`` for the object's body on stdout. Any non-zero exit is a
    :class:`~klayout_tools.sim_batch.BatchError` whose message carries the
    CLI's stderr with the bucket redacted, so a caller can tell a missing
    object (``An error occurred (404) ...``) from a transport failure.
    ``label`` names the read in that error."""
    return sim_batch_transport._run_checked(
        runner if runner is not None else sim_batch._run_subprocess,
        sim_batch._aws_argv(
            config,
            "s3",
            "cp",
            f"{sim_batch.job_uri(config, job_id)}/{key}",
            destination,
            "--only-show-errors",
        ),
        sim_batch._BATCH_AWS_TIMEOUT_S,
        label or f"aws s3 cp ({key})",
        aws_transfer=True,
        redact=config.bucket,
    )


def recorded_runner_version(document: object) -> str | None:
    """The runner's own version from its preflight, when recorded. One that is
    not printable (a control character, a lone surrogate) is malformed: it is
    printed as text, where it could break the line or fail to encode."""
    version = document.get("runner_klt_version") if isinstance(document, dict) else None
    if isinstance(version, str) and (version := version.strip()).isprintable():
        return version or None
    return None


def read_runner_version(
    config: sim_batch.BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> str | None:
    """One bounded read for a terminal job, even if it produced no report.

    A missing or malformed identity gives no version. Warn on a transport
    failure without echoing provider output or the command's bucket URI.
    """
    from .sim_batch_cancel import _status_object_missing  # imports sim_batch_async

    name = f"outputs/{sim_batch.BATCH_RUNNER_IDENTITY_FILENAME}"
    uri = f"{sim_batch.job_uri(config, job_id)}/{name}"
    argv = sim_batch._aws_argv(config, "s3", "cp", uri, "-")
    try:
        result = run(argv, _RUNNER_IDENTITY_TIMEOUT_S)
    except sim_batch.BatchClientInterrupted:
        raise
    except subprocess.TimeoutExpired:
        reason = "timed out"
    except (OSError, UnicodeDecodeError, sim_batch.BatchError) as exc:
        reason = type(exc).__name__
    else:
        if result.returncode == 0:
            try:
                return recorded_runner_version(json.loads(result.stdout or ""))
            except (ValueError, RecursionError):
                return None
        if _status_object_missing(result.stderr or "", uri):
            return None
        reason = f"aws s3 cp exited {result.returncode}"
    _warn.warn(
        f"klt sim: warning: could not read {name} for batch job {job_id}: {reason}"
    )
    return None


__all__ = ["read_job_object", "read_runner_version", "recorded_runner_version"]
