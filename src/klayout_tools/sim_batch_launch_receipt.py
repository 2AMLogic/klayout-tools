"""The per-job receipt of a job a recovery launch started (issue #11678).

A first submit writes ``batch-receipt-<job-id>.json`` from the request it
uploaded. A recovery launch (a ``--capacity-retries`` pass, ``--resume``,
``--attach <shard map>``) may run under a changed request, so the upload leaves
its request digests on the job's shard map row (:func:`retain_receipt_request`)
for :func:`record_launch` to write the receipt from.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import sim_batch_launch_record, sim_batch_observer, sim_batch_receipt

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import _ShardManifest
    from .sim_batch_capacity import CapacityWaitObserved

#: Shard map row field: the request digests of the upload that made the job.
RECEIPT_REQUEST_FIELD = "receipt_request"


def retain_receipt_request(entry: dict[str, Any], request: dict[str, Any]) -> None:
    """Keep on a shard map row the request digests a receipt of this upload
    records."""
    entry[RECEIPT_REQUEST_FIELD] = sim_batch_receipt.corner_receipt_identity(
        request, None
    )


def record_launch(
    record: tuple[str, tuple[_ShardManifest, int] | None],
    receipt: dict[str, Any] | None,
    observed: CapacityWaitObserved | None,
) -> None:
    """Complete ``receipt`` in place with a recovery launch that started its
    job, and write it; ``None`` is a caller that keeps no receipt here.

    ``receipt`` is built from this run's request, so what the submission
    recorded wins over it: the digests on the job's shard map row, or the
    receipt already on disk. The caller polls with this same document, so the
    completion write makes good a failed write here. ``observed`` is what the
    launcher reported; ``None`` confirms no instance.
    """
    if receipt is None:
        return
    path, shard = record
    job_id = receipt["job_id"]
    if shard is not None:
        manifest, index = shard
        with manifest._lock:
            rows = {**manifest.prior, **manifest._entries}
        row = rows.get(str(index), {})
        if row.get("job_id") == job_id:
            receipt.update(row.get(RECEIPT_REQUEST_FIELD, {}))
    current = sim_batch_receipt._read_receipt_file(path)
    if current is not None and current.get("job_id") == job_id:
        receipt.update(current)
    if observed is not None and observed.allocated:
        receipt["allocation_confirmed"] = True
    launched = sim_batch_launch_record.LaunchRecord(
        path, receipt, sim_batch_observer.ignore_phase, before_launch=False
    ).launched()
    receipt.clear()
    receipt.update(launched)
