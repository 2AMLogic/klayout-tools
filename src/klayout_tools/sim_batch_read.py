"""Reading a submitted job's own objects back by id: ``job.json`` and the
members of its ``inputs/`` (``--attach <job id>``, issue #11486).

A verb that collects a job it no longer holds in memory -- ``klt lvs
--backend batch --attach``, after the submitting client is gone -- reads
what the job says about itself before it polls. :mod:`klayout_tools.sim_batch
``'s transport reads are private to it and that module sits at its
file-size ceiling, so the one public read such a caller needs lives here,
built from the same checked runner every transport read goes through: the
credential retry, the bucket redaction and the AWS CLI's own report of a
missing object. Submits and launches nothing.
"""

from __future__ import annotations

import subprocess

from . import remote_transport, sim_batch, sim_batch_transport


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


__all__ = ["read_job_object"]
