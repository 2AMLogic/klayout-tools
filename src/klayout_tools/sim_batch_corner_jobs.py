"""Which batch job produced each corner report of a ``klt sim`` batch run
(issue #11576).

A split run records which shard job ran which units only in the shard map it
drops once every shard has returned, and ``environment.remote`` names the jobs
at run level alone, so a harness reading a finished report could not attribute
a corner to its job from structured data. Every corner report a job's
collection returns therefore carries that job as ``job_id``: the one that ran
it, or the one whose failure, timeout or interruption it reports. A corner no
job produced -- a lost shard, one never launched, one held back for capacity
or refused for credentials, and every corner of another backend -- has no
``job_id`` at all, so it can never read as a sibling's. The field is written
by :func:`attribute_to_job` where every such report passes
(:func:`sim_batch._run_batch_job`), so a fresh dispatch, a re-attach, the
``--resume`` harvest and a capacity retry pass all carry it, and it rides in
``checkpoint.json`` and ``batch-complete.json`` unchanged; a record written
before it is reused without it -- absent, never guessed.
"""

from __future__ import annotations

from typing import Any

from .sim_batch_contract import BatchError

#: One job's collected result: its corner reports, engine version and
#: ``environment.remote`` block (``None`` when the job returned none).
_ShardResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]

#: Corner report field: the batch job this report came from.
JOB_ID_FIELD = "job_id"


def attribute_to_job(
    result: _ShardResult, job_id: str, *, require_status: bool = False
) -> _ShardResult:
    """``result`` with ``job_id`` on each of its corner reports, as copies
    (the worker's own reports are left as collected). The engine version and
    environment pass through untouched. A bare attach whose shard map lacks
    launch evidence needs an observed remote status before naming the job.
    """
    corners, engine_version, environment = result
    if require_status and not (environment and environment.get("state")):
        return result
    return (
        [{**corner, JOB_ID_FIELD: job_id} for corner in corners],
        engine_version,
        environment,
    )


def _require_shard_environment(result: _ShardResult) -> _ShardResult:
    """A fleet shard's result once it is known to carry its ``environment``
    block; one without it raises :class:`BatchError`."""
    if result[2] is None:
        raise BatchError("batch shard returned no remote environment")
    return result
