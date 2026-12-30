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
covered exactly the units about to be dispatched, follows that job by the
one-job path's own rules (:func:`sim_batch_reattach._resume_one_job`):
a ``done`` job is collected, a live or unreadable one is polled, and nothing
is submitted or launched. A receipt in ``launching`` follows the same
launch-recovery rules as the one-job path, including reporting the result of
a job actually launched during this invocation. Only a job that cannot be
followed -- never submitted, outputs gone, terminally ``failed``, killed at
the fleet's job ceiling with nothing recovered, or ``interrupted`` past its
grace -- returns ``None``, and the shard dispatch that follows submits each
unit once.

The host count can also be raised in the request file or by
``--max-units-per-job``, which edits the request the receipt is compared
with. Those fields say how the units are grouped into jobs, not what a unit
runs, so :func:`runs_units_of` leaves them out of the comparison.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from . import (
    sim_batch,
    sim_batch_netlist,
    sim_batch_observer,
    sim_batch_reattach,
    sim_batch_receipt,
    sim_batch_shards,
)
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import BATCH_POLL_TIMEOUT_CODE, BatchError
from .sim_batch_errored_retry import SUPERSEDED_FIELD, map_defers_to_receipt
from .sim_batch_request_identity import submitted_timeout
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig
    from .sim_batch_netlist import BatchNetlist
    from .sim_corner_point import CornerPoint


#: Request fields that only group the units into jobs: no unit runs differently
#: under another value, and the shard map accepts an edit to ``remote.hosts``.
_JOB_GROUPING_FIELDS = (
    ("remote", "hosts"),
    ("batch", "max_units_per_job"),
    ("batch", "job_ceiling_check"),
)

#: Execution settings that ``--batch-set`` flags (``--capacity-retries``,
#: ``--max-units-per-job``, ``--max-workers``, ``--budget-s``) write into the
#: request a member submits. A later ``--attach <job_id>`` loads the request
#: file without them (issue #11816).
_FLAG_WRITTEN_FIELDS = (
    ("batch", "capacity_retries"),
    ("batch", "max_units_per_job"),
    ("options", "max_workers"),
    ("options", "wall_clock_budget_s"),
)

# Private dispatch result field consumed by sim_batch_history before reporting.
REPLACED_RECEIPT_LAUNCH = "_replaced_receipt_launch"


def with_replaced_launch(
    environment: dict[str, Any] | None, launch: tuple[str, object] | None
) -> dict[str, Any] | None:
    if launch is None:
        return environment
    return {**(environment or {}), REPLACED_RECEIPT_LAUNCH: launch}


def _without_fields(
    request: dict[str, Any], fields: Sequence[tuple[str, str]]
) -> dict[str, Any]:
    kept = dict(request)
    for block, field in fields:
        if isinstance(kept.get(block), dict):
            remaining = {k: v for k, v in kept[block].items() if k != field}
            if remaining:
                kept[block] = remaining
            else:
                del kept[block]
    return kept


def units_request_sha256(request: dict[str, Any]) -> str:
    """Digest of what the units run, independent of their job grouping."""
    return sim_batch_shards.receipt_request_sha256(
        _without_fields(request, _JOB_GROUPING_FIELDS)
    )


def attach_request_sha256(request: dict[str, Any]) -> str:
    """Digest ``--attach <job_id>`` also accepts: the request without the
    settings a set flag may have written (:data:`_FLAG_WRITTEN_FIELDS`)."""
    return sim_batch_shards.receipt_request_sha256(
        _without_fields(request, _FLAG_WRITTEN_FIELDS)
    )


def request_digests(request: dict[str, Any]) -> dict[str, Any]:
    """The request identity a submit receipt records: the two digests
    ``--attach`` verifies against, the one ``--resume`` finds the job by
    whatever the grouping (:func:`runs_units_of`), and the timeout a refusal
    names (issue #11882)."""
    return {
        "request_sha256": sim_batch_shards.receipt_request_sha256(request),
        "attach_request_sha256": attach_request_sha256(request),
        "units_request_sha256": units_request_sha256(request),
        **submitted_timeout(request),
    }


def _legacy_digests(request: dict[str, Any]) -> set[str]:
    """Earlier writers used whole-request JSON or kept an empty batch block."""
    accepted = {
        sim_batch_receipt.request_sha256(request),
        sim_batch_shards.request_sha256(request),
    }
    if "batch" not in request:
        accepted.add(sim_batch_shards.request_sha256({**request, "batch": {}}))
    return accepted


def _accepted_digests(receipt: dict[str, Any], request: dict[str, Any]) -> set[str]:
    """The ``request_sha256`` values that identify ``request`` in ``receipt``."""
    accepted = {sim_batch_receipt.receipt_request_sha256(request)}
    if "netlist_sha256" not in receipt:
        accepted.update(_legacy_digests(request))
    return accepted


def runs_units_of(receipt: dict[str, Any], request: dict[str, Any]) -> bool:
    """Whether ``receipt``'s job was submitted from ``request``, up to how each
    groups its units into jobs. The caller compares the units, the deck and
    its closure.

    Older receipts can still prove an exact match. Try restoring the original
    host setting both with the current batch policy and with grouping omitted.
    A cap replaced in the request file cannot in general be reconstructed."""
    if "units_request_sha256" in receipt:
        return receipt["units_request_sha256"] == units_request_sha256(request)
    digest = receipt.get("request_sha256")
    if not isinstance(digest, str):
        return False
    if digest in _accepted_digests(receipt, request):
        return True
    for fields in ((("remote", "hosts"),), _JOB_GROUPING_FIELDS):
        original = _without_fields(request, fields)
        one_host = {
            **original,
            "remote": {**(original.get("remote") or {}), "hosts": 1},
        }
        if digest in (
            sim_batch_shards.receipt_request_sha256(original),
            sim_batch_shards.receipt_request_sha256(one_host),
        ):
            return True
    return False


def overlapping_legacy_job(
    job_id: str, receipt: dict[str, Any], runs_units: bool
) -> sim_batch_receipt.ResumableJob | None:
    """The refusal-only selection of an older receipt that may overlap a sharded
    dispatch, after the caller compared its unit count and deck.

    One with no unit digest (before #7208) is evidence only when the request
    matches. One whose request does not match is evidence only when it
    actually records the units and the deck."""
    if "units_sha256" not in receipt:
        if not runs_units:
            return None
        reason = "the older receipt does not record which units that job ran"
    elif (
        "units_request_sha256" in receipt
        or not isinstance(receipt.get("request_sha256"), str)
        or not receipt.get("units_sha256")
        or not receipt.get("netlist_sha256")
    ):
        return None
    else:
        reason = "the older receipt cannot verify the original job grouping"
    return sim_batch_receipt.ResumableJob(job_id, False, receipt, reason)


def recorded_job(
    artifacts_dir: str,
    request: dict[str, Any],
    corner_points: list[CornerPoint],
    netlist: BatchNetlist,
    *,
    resume: bool,
    require_units_digest: bool,
    sharded_resume: bool = False,
) -> sim_batch_receipt.ResumableJob | None:
    """The receipt's job a ``--resume`` of ``corner_points`` re-attaches to:
    the one selection the one-job path and the shard path both make, so a
    receipt either path must not reuse is refused by both."""
    return sim_batch_receipt.resumable_job(
        artifacts_dir,
        request,
        len(corner_points),
        resume,
        netlist.sha256,
        units_sha256=sim_batch_receipt.units_digest(corner_points),
        require_units_digest=require_units_digest,
        netlist_closure=netlist.closure_key(),
        sharded_resume=sharded_resume,
        batch_netlist=netlist,
    )


def _receipt_points(
    receipt: dict[str, Any],
    corner_points: list[CornerPoint],
    completed: dict[str, dict[str, Any]],
) -> list[CornerPoint]:
    """Recover the receipt's exact group, including older digest-only receipts."""
    ids = receipt.get("corner_ids")
    if isinstance(ids, list):
        by_id = {point.corner_id: point for point in corner_points}
        if all(isinstance(unit, str) and unit in by_id for unit in ids):
            return [by_id[unit] for unit in ids]
        return []
    outstanding = [point for point in corner_points if point.corner_id not in completed]
    # A plain unsharded resume may also have dropped checkpointed limit results.
    after_limits = [
        point
        for point in corner_points
        if sim_batch_shards.stopped_by_limit(completed.get(point.corner_id, {}))
        or point.corner_id not in completed
    ]
    for points in (outstanding, after_limits, corner_points):
        if len(points) == receipt.get("unit_count") and (
            sim_batch_receipt.units_digest(points) == receipt.get("units_sha256")
            or (points is corner_points and "units_sha256" not in receipt)
        ):
            return points
    return []


def collect_before_retry(
    *,
    artifacts_dir: str,
    request: dict[str, Any],
    corner_points: list[CornerPoint],
    completed: dict[str, dict[str, Any]],
    netlist_path: str,
    batch_netlist: BatchNetlist | None,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    measurements_spec: list[dict[str, Any]],
    request_dir: str | None,
) -> sim_batch._ShardResult | None:
    """Collect an existing single job before the outstanding set changes.

    Leave a live job's receipt in place and defer dispatch until its outcome is
    known. A new single-job launch would otherwise overwrite that receipt.
    """
    receipt = sim_batch_receipt._read_receipt_file(
        os.path.join(artifacts_dir, sim_batch.BATCH_RECEIPT_FILENAME), for_resume=True
    )
    if not receipt or receipt.get(SUPERSEDED_FIELD):
        return None
    points = _receipt_points(receipt, corner_points, completed)
    if not points:
        return None
    map_path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    missing = {point.corner_id for point in points} - completed.keys()
    if os.path.isfile(map_path) and not map_defers_to_receipt(map_path, missing):
        return None
    snapshot = sim_batch_netlist.job_netlist(request, netlist_path, batch_netlist, None)
    subset = len(points) != len(corner_points)
    job = recorded_job(
        artifacts_dir,
        request,
        points,
        snapshot,
        resume=True,
        require_units_digest=subset,
    )
    if job is None:
        return None
    config = sim_batch.resolve_batch_config(
        request, corner_count=len(points), timeout_s=timeout_s, check_runner=False
    )
    try:
        with sim_batch_reattach.following(
            job.job_id, job.receipt, require_corner_ids=subset
        ):
            result = sim_batch_reattach._resume_one_job(
                config=config,
                resume_job=job,
                resume_grace_s=sim_batch._RESUME_INTERRUPTED_GRACE_S,
                corner_points=points,
                netlist_path=netlist_path,
                timeout_s=timeout_s,
                keep_artifacts=keep_artifacts,
                want_waveforms=want_waveforms,
                artifacts_dir=artifacts_dir,
                request=request,
                measurements_spec=measurements_spec,
                request_dir=request_dir,
                batch_netlist=snapshot,
            )
    except BatchError as exc:
        raise SimError(f"batch job {job.job_id}: {exc}", code=exc.code) from exc
    if result is not None and any(
        diag.get("code") == BATCH_POLL_TIMEOUT_CODE
        for corner in result[0]
        for diag in corner["diagnostics"]
    ):
        raise SimError(
            f"--retry-errored: batch job {job.job_id} may still be running. "
            "No new job was submitted. Re-run with --resume --retry-errored "
            "to collect it before retrying errored units.",
            code=BATCH_POLL_TIMEOUT_CODE,
        )
    return result


def _killed_at_ceiling(
    followed: sim_batch_reattach.Followed, corners: list[dict[str, Any]]
) -> bool:
    """Whether the followed job was killed at the fleet's job ceiling before
    any unit could be recovered. The one-job path reports that job again, since
    one job of the same units would meet the same ceiling. Raising the host
    count is the remedy, so here its units are submitted as shards. Units that
    were recovered are kept, and the next ``--resume`` dispatches the rest.

    "Nothing recovered" counts only when the outputs were read: a failed
    download or install raises, and leaves the receipt for the next attempt."""
    job_id = followed.job_id
    if followed.collection_error:
        raise SimError(
            f"batch job {job_id} was killed at the job ceiling, and its completed "
            "units could not be collected, so no shard was submitted: "
            f"{followed.collection_error}. Re-run with --resume to collect them "
            "again, or drop --resume to submit a new job"
        )
    if not corners or not all(
        any(d.get("code") == "batch_job_timeout" for d in corner["diagnostics"])
        for corner in corners
    ):
        return False
    sim_batch_observer.report_replaced_job(job_id)
    print_diagnostic(
        f"klt sim: notice: batch job {job_id} was killed at the job ceiling; "
        "submitting its units again as shards"
    )
    return True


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
) -> tuple[sim_batch._ShardResult | None, tuple[str, object] | None]:
    """Return the followed job's result or the launch evidence for its replacement.

    Both are ``None`` unless ``resume`` is set and ``attach_only`` is not (``--attach
    <map>`` re-attaches through its map and dispatches nothing), no
    ``batch-shards.json`` is on disk (a retained map is the record the shard
    path already follows, unless ``--retry-errored`` superseded every job it
    holds for these units), and the receipt names a job covering exactly
    ``corner_points`` by the one-job path's own criteria. The dispatch set is
    all this sees of the grid, so the results of a receipt that records no
    ``units_sha256`` (written before #7208) are never reused: such a job only
    refuses the dispatch while it may still be running.

    ``environment`` has the shard path's shape -- one ``fleet[]`` entry,
    ``resumed: true``, with the launch fields every other ``--hosts N``
    report carries -- so a report's contract does not depend on whether the
    resume followed a recorded job. Errors the one-job path propagates,
    including an unreadable launch outcome, surface as :class:`SimError`.
    """
    if not resume or attach_only:
        return None, None
    map_path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    units = {point.corner_id for point in corner_points}
    if os.path.isfile(map_path) and not map_defers_to_receipt(map_path, units):
        return None, None
    snapshot = sim_batch_netlist.job_netlist(request, netlist_path, batch_netlist, None)
    resume_job = recorded_job(
        artifacts_dir,
        request,
        corner_points,
        snapshot,
        resume=True,
        require_units_digest=True,
        sharded_resume=True,
    )
    if resume_job is None:
        return None, None
    if not resume_job.reuse_blocker:
        print_diagnostic(
            f"klt sim: notice: --resume follows batch job {resume_job.job_id}, "
            f"which covers all {len(corner_points)} outstanding unit(s); no shard "
            "is dispatched while it may still be running"
        )
    try:
        with sim_batch_reattach.following(
            resume_job.job_id, resume_job.receipt, require_corner_ids=True
        ) as followed_job:
            result = sim_batch_reattach._resume_one_job(
                config=config,
                resume_job=resume_job,
                resume_grace_s=sim_batch._RESUME_INTERRUPTED_GRACE_S,
                corner_points=corner_points,
                netlist_path=netlist_path,
                timeout_s=timeout_s,
                keep_artifacts=keep_artifacts,
                want_waveforms=want_waveforms,
                artifacts_dir=artifacts_dir,
                request=request,
                measurements_spec=measurements_spec,
                request_dir=request_dir,
                batch_netlist=snapshot,
            )
    except BatchError as exc:
        raise SimError(f"batch job {resume_job.job_id}: {exc}", code=exc.code) from exc
    # A launch recovered from a ``launching`` receipt is a fresh attempt
    # (#10567). Report its result, even at the ceiling, until the next resume.
    if result is None or (
        not (result[2] or {}).get("client_launched_at")
        and _killed_at_ceiling(followed_job, result[0])
    ):
        return None, (resume_job.job_id, resume_job.receipt.get("launched_at"))
    corners, engine_version, environment = sim_batch._require_shard_environment(
        sim_batch._mark_resumed(result, True)
    )
    followed = (
        corners,
        engine_version,
        {
            "fleet": [environment],
            **config.launch_environment(include_concurrency=True, shards=[environment]),
        },
    )
    return followed, None
