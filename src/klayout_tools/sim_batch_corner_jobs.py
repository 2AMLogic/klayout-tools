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

The rows the client writes itself (a failed job, a poll timeout) name the job
only on :class:`AttachEvidence` that it was sent those units and launched. A
bare ``--attach`` no shard map covers reads that from the job's submit receipt
(:func:`receipt_scope`).
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple

from ._batch_common import (
    BATCH_JOB_FAILED_CODE,
    BATCH_JOB_TIMEOUT_CODE,
    BATCH_POLL_TIMEOUT_CODE,
    is_job_id,
)
from .sim_batch_contract import BATCH_RECEIPT_FILENAME, BatchError
from .sim_corner_report import carry_row_unit
from .sim_errors import SimError

#: One job's collected result: its corner reports, engine version and
#: ``environment.remote`` block (``None`` when the job returned none).
_ShardResult = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]

#: Corner report field: the batch job this report came from.
JOB_ID_FIELD = "job_id"


#: Codes of the rows the client writes itself for a job it has no result from.
_CLIENT_ROW_CODES = frozenset(
    {
        BATCH_JOB_FAILED_CODE,
        BATCH_JOB_TIMEOUT_CODE,
        BATCH_POLL_TIMEOUT_CODE,
        "batch_job_interrupted",
    }
)


class AttachEvidence(NamedTuple):
    """What this side can show about a job apart from the job's own report.
    The defaults are a job this run dispatched."""

    #: Every requested unit is one the job was sent.
    units: bool = True
    #: A record says the job launched.
    launched: bool = True


#: The evidence for a job this run dispatched.
DISPATCHED = AttachEvidence()


def _written_by_client(corner: dict[str, Any]) -> bool:
    return any(
        diagnostic.get("code") in _CLIENT_ROW_CODES
        for diagnostic in corner.get("diagnostics") or []
    )


def attribute_to_job(
    result: _ShardResult, job_id: str, evidence: AttachEvidence = DISPATCHED
) -> _ShardResult:
    """``result`` with ``job_id`` on its corner reports, as copies (the
    worker's own reports are left as collected). The engine version and
    environment pass through untouched. A row the job itself reported is
    always named; one the client wrote is named only if the job is known to
    have been sent its unit and to have launched (by record, or because a
    remote status was observed).
    """
    corners, engine_version, environment = result
    launched = evidence.launched or bool(environment and environment.get("state"))
    vouched = evidence.units and launched
    return (
        [
            carry_row_unit(corner, {**corner, JOB_ID_FIELD: job_id})
            if vouched or not _written_by_client(corner)
            else corner
            for corner in corners
        ],
        engine_version,
        environment,
    )


def receipt_scope(
    artifacts_dir: str, points: list[Any], job_id: str
) -> tuple[list[Any], AttachEvidence]:
    """The points and evidence of a bare attach no shard map covers, from the
    job's submit receipt: a shard's own (it outlives the map) or the single
    job's. A shard's units are one run of the grid; a single job's are all of
    it. With no receipt nothing says what the job was sent; one recording
    units the request cannot reproduce raises :class:`SimError`."""
    from .sim_batch import BATCH_SHARD_MANIFEST_CODE
    from .sim_batch_receipt import _read_receipt_file, units_digest

    own = f"batch-receipt-{job_id}.json"
    shard_names = [own, os.path.join(job_id, own)] if is_job_id(job_id) else []
    for name in [*shard_names, BATCH_RECEIPT_FILENAME]:
        receipt = _read_receipt_file(os.path.join(artifacts_dir, name))
        if receipt is not None and receipt.get("job_id") == job_id:
            break
    else:
        return points, AttachEvidence(units=False, launched=False)
    launched = bool(receipt.get("launched_at")) or (
        receipt.get("allocation_confirmed") is True
    )
    digest = receipt.get("units_sha256")
    if digest is None:
        return points, AttachEvidence(units=False, launched=launched)
    count = receipt.get("unit_count") if name in shard_names else len(points)
    if isinstance(count, int) and 0 < count <= len(points):
        for start in range(len(points) - count + 1):
            sent = points[start : start + count]
            if units_digest(sent) == digest:
                return sent, AttachEvidence(units=True, launched=launched)
    raise SimError(
        f"--attach {job_id}: cannot recover the job's units: "
        f"{os.path.join(artifacts_dir, name)} records units this request does "
        "not reproduce",
        code=BATCH_SHARD_MANIFEST_CODE,
    )


def _require_shard_environment(result: _ShardResult) -> _ShardResult:
    """A fleet shard's result once it is known to carry its ``environment``
    block; one without it raises :class:`BatchError`."""
    if result[2] is None:
        raise BatchError("batch shard returned no remote environment")
    return result
