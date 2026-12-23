"""``--resume`` of a sharded ``batch`` dispatch through the submit receipt
(issue #10663).

An unsharded ``batch`` run records its one job in ``batch-receipt.json`` and
a sharded run records its jobs in ``batch-shards.json``. ``--resume``
re-attaches through either record -- the receipt on the unsharded dispatch
path (:func:`sim_batch_receipt.resumable_job`), the map on the shard path
(:mod:`sim_batch_resume`) -- but a ``--resume`` that raised ``--hosts`` moved
from the first path to the second, and the shard path never read the
receipt. It opened a fresh map and launched one new job per shard while the
recorded job was still running the same corners, which were then billed
twice and the first job left uncollected.

:func:`follow_receipt_job` gives the receipt its standing on the shard path.
A resumed shard dispatch with no map on disk, whose receipt names a job that
covered exactly the units about to be dispatched, follows that job the way
the shard path follows a recorded shard: a ``done`` job is collected, a live
or unreadable one is polled, and nothing is submitted or launched. Only a
job that cannot be followed -- never submitted, outputs gone, terminally
``failed``, or ``interrupted`` past its grace -- returns ``None``, and the
shard dispatch that follows submits each unit once.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_netlist, sim_batch_reattach, sim_batch_receipt
from .sim_batch_contract import BatchError
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig
    from .sim_batch_netlist import BatchNetlist
    from .sim_corner_point import CornerPoint


def follow_receipt_job(
    *,
    artifacts_dir: str,
    request: dict[str, Any],
    corner_points: list[CornerPoint],
    netlist_path: str,
    batch_netlist: BatchNetlist | None,
    config: BatchConfig,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
    resume: bool,
    attach_only: bool,
) -> sim_batch._ShardResult | None:
    """The recorded job's ``(corners, engine_version, environment)``, or
    ``None`` when the shard dispatch owns the units.

    ``None`` unless ``resume`` is set and ``attach_only`` is not (``--attach
    <map>`` re-attaches through its map and dispatches nothing), no
    ``batch-shards.json`` is on disk (a retained map is the record the shard
    path already follows), and the receipt names a job covering exactly
    ``corner_points`` by the one-job path's own criteria. The dispatch set is
    all this sees of the grid, so a receipt that records no ``units_sha256``
    (written before #7208) is not matched by count alone.

    ``environment`` has the shard path's shape -- one ``fleet[]`` entry,
    ``resumed: true``, with the launch fields every other ``--hosts N``
    report carries -- so a report's contract does not depend on whether the
    resume followed a recorded job. A client interrupt and a credentials
    failure raise :class:`SimError` as the one-job path raises them; every
    other re-attach failure is ``None``.
    """
    if not resume or attach_only:
        return None
    if os.path.isfile(os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)):
        return None
    snapshot = sim_batch_netlist.job_netlist(request, netlist_path, batch_netlist, None)
    resume_job = sim_batch_receipt.resumable_job(
        artifacts_dir,
        request,
        len(corner_points),
        True,
        snapshot.sha256,
        units_sha256=sim_batch_receipt.units_digest(corner_points),
        require_units_digest=True,
        netlist_closure=snapshot.closure_key(),
    )
    if resume_job is None:
        return None
    print(
        f"klt sim: notice: --resume follows batch job {resume_job.job_id}, which "
        f"covers all {len(corner_points)} outstanding unit(s); no shard is "
        "dispatched while it may still be running",
        file=sys.stderr,
    )
    try:
        result = sim_batch_reattach._try_reattach_job(
            lambda: sim_batch._run_batch_job(
                config=sim_batch_reattach._resume_attach_config(
                    config, sim_batch._RESUME_INTERRUPTED_GRACE_S
                ),
                job_id=resume_job.job_id,
                corner_points=corner_points,
                netlist_path=netlist_path,
                timeout_s=timeout_s,
                keep_artifacts=keep_artifacts,
                want_waveforms=want_waveforms,
                artifacts_dir=artifacts_dir,
                request=request,
                measurements_spec=measurements_spec,
                request_dir=request_dir,
                attach=True,
                batch_netlist=snapshot,
            ),
            job_id=resume_job.job_id,
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    if result is None:
        return None
    if resume_job.closure_verified:
        sim_batch_receipt.note_closure_verification(result[2], "receipt")
    corners, engine_version, environment = sim_batch._require_shard_environment(
        sim_batch._mark_resumed(result, True)
    )
    return (
        corners,
        engine_version,
        {
            "fleet": [environment],
            **config.launch_environment(include_concurrency=True, shards=[environment]),
        },
    )
