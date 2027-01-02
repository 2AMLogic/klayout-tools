"""Paid shard launches a blocking run left unconfirmed (issue #12626).

A paid ``launch --apply`` that times out, with neither the fleet inventory nor
a job status confirming it, leaves its shard ``launching`` with
``launch_outcome_unknown: true`` in ``batch-shards.json``. The job may still
start, so nothing replaces it and nothing cancels it. A blocking sharded run
reports its other shards and exits 4, where a single job exits 1 with the
recovery commands in its error. So the report names every such job in
``environment.remote.unconfirmed_launches``, and the CLI prints, once per job,
the commands that inspect it or give it up.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import _batch_common
from ._broken_pipe import print_diagnostic
from .sim_batch_launch import MAX_LAUNCHES_ENV
from .sim_batch_launch_record import shard_launch_unconfirmed
from .sim_batch_refusal import shell_arg, shell_join
from .sim_batch_unrun_signal import ATTACH_SHARD_MAP

#: The additive ``environment.remote`` field: ``[{"index", "job_id"}]`` in
#: shard order, absent when no launch is unconfirmed.
FIELD = "unconfirmed_launches"


def unconfirmed_fields(manifest: Any) -> dict[str, Any]:
    """:data:`FIELD` for the shards ``manifest`` (a shard map, or ``None``)
    holds with an unconfirmed paid launch, else nothing."""
    if manifest is None:
        return {}
    with manifest._lock:
        entries = manifest._merged_entries()
    jobs = [
        {"index": int(entry["index"]), "job_id": str(entry["job_id"])}
        for entry in entries
        if shard_launch_unconfirmed(entry)
    ]
    return {FIELD: jobs} if jobs else {}


def resumable(
    environment: dict[str, Any] | None, manifest: Any
) -> dict[str, Any] | None:
    """``environment`` plus what ``manifest`` says of an incomplete corner
    run: the shards never launched (:func:`_batch_common.resumable`) and
    :data:`FIELD`. Unchanged when the map holds neither."""
    environment = _batch_common.resumable(environment, manifest)
    fields = unconfirmed_fields(manifest)
    return {**(environment or {}), **fields} if fields else environment


def _remote(report: Mapping[str, Any]) -> Mapping[str, Any]:
    environment = report.get("environment")
    remote = environment.get("remote") if isinstance(environment, Mapping) else None
    return remote if isinstance(remote, Mapping) else {}


def _reported(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The jobs ``report`` lists under :data:`FIELD`, as they can be named."""
    jobs = _remote(report).get(FIELD)
    if not isinstance(jobs, list):
        return []
    return [job for job in jobs if isinstance(job, dict) and job.get("job_id")]


#: What continues the run, and what that does for a job once it is cancelled.
#: ``--resume`` refuses the map of a deck the worker partly reads for itself
#: (issue #12042); the run's own hint names the ``--attach`` that takes it.
_CONTINUE = {
    False: (
        "--resume with the same request, flags and -o directory checks each "
        "recorded job again and collects it once it is confirmed. While a "
        "launch stays unconfirmed, --resume submits nothing in its place.",
        "then repeat the run with --resume, which submits a cancelled job's "
        "units as a new job.",
    ),
    True: (
        "--resume refuses this run's shard map, so continue with the plain "
        "--attach of the map named above: it checks each recorded job, "
        "collects one that ran and never submits a job in its place.",
        "then run a cancelled job's units from a request narrowed to them: "
        "--attach submits nothing for them.",
    ),
}


def recovery_lines(
    request: str, jobs: list[dict[str, Any]], *, attach_only: bool = False
) -> list[str]:
    """The stderr notice for ``jobs``: what an unconfirmed launch is and what
    continuing the run does about it, one line of commands per job, then the
    launch limit for later submissions. Each cancel names one job, never the
    shard map, so the run's other jobs are left alone. ``attach_only`` is for
    a map ``--resume`` refuses."""
    command = shell_join(["klt", "sim", request])
    continuing, after_cancel = _CONTINUE[attach_only]
    lines = [
        f"klt sim: notice: {len(jobs)} batch job(s) of this run have an "
        "unconfirmed paid launch: the launch command's outcome is unknown, and "
        "neither the fleet inventory nor a job status confirmed it. Each may "
        "still start: klt sim neither cancelled it nor launched it again. "
        f"{continuing}"
    ]
    for job in jobs:
        job_id = shell_arg(str(job["job_id"]))
        lines.append(
            f"klt sim: notice: batch job {job_id} (shard {job.get('index')}): "
            f"check it with `{command} --job-status {job_id}`. To abandon it, "
            f"run `{command} --cancel {job_id}`: that cancels this job only."
        )
    lines.append(
        "klt sim: notice: after a cancel, repeat --job-status until the job "
        f"reads cancelled, done, failed or timeout, {after_cancel} For later "
        f"submissions, {MAX_LAUNCHES_ENV} (for instance {MAX_LAUNCHES_ENV}=1) "
        "sets how many launch commands one klt process runs at once: the "
        "shards of one request and the members of one --batch-set share it, "
        "and separate klt processes each have their own. A launch timeout "
        "alone does not show that this host was short of CPU or that the fleet "
        "refused the launch for capacity."
    )
    return lines


def announce_unconfirmed(report: Mapping[str, Any], request: str) -> None:
    """Print :func:`recovery_lines` for the jobs a finished run's ``report``
    lists. Stderr only: the report on stdout is already complete."""
    jobs = _reported(report)
    attach_only = _remote(report).get("recovery_action") == ATTACH_SHARD_MAP
    for line in recovery_lines(request, jobs, attach_only=attach_only) if jobs else ():
        print_diagnostic(line)
