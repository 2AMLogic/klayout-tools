"""Asynchronous use of the ``batch`` backend: submit a job and return, then
read its state later by job id (issue #3073).

``klt sim --backend batch`` normally blocks in :func:`sim_batch.poll_status`
until the fleet job ends -- hours for a large Monte Carlo grid, with no
output. Two small entry points here let a caller hand the run off:

* :func:`submit_only` -- the same upload + launch as the blocking path
  (:func:`sim_batch.submit_job`, :func:`sim_batch.launch_job`), then return
  the job's identity **without polling or collecting**.
* :func:`read_job_status` -- one ``status.json`` read by job id (plus one
  ``job.json`` head for its submit token, issue #10745, and, for an old
  ``running`` / ``executing`` record, one to bound ``stale``, issue #9712).

What a status read can report is bounded by what the fleet publishes: the
harness writes ``status.json`` at state transitions only and carries **no
unit counts** (2am ``batch-fleet-harness.sh`` ``write_status``). So this
module reports state/detail/timing/instance fields and never invents a
"units done / total"; that needs a fleet-side change first.

Both functions take an injectable command ``runner`` like the rest of the
batch transport, so tests never touch ``aws``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from . import remote_transport, sim_batch, sim_batch_receipt, sim_batch_submit_record
from ._batch_common import JOB_ID_RE as _JOB_ID_RE
from .sim_batch import (
    BATCH_RECEIPT_FILENAME,
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    BatchConfig,
    BatchError,
    _aws_argv,
    _prepare_batch_job_spec,
    _read_status,
    job_uri,
    new_job_id,
    resolve_batch_config,
    submit_job,
)
from .sim_batch import refuse_hosts_over_units as refuse_hosts_over_units
from .sim_batch_capacity_watch import launch_single_job
from .sim_batch_job_identity import status_fields
from .sim_batch_launch_record import LaunchRecord
from .sim_batch_netlist import BatchNetlist, fleet_netlist, job_netlist
from .sim_batch_plan import plan_batch_job, prelaunch_diagnostics_field
from .sim_batch_refusal import RETRYABLE_LAUNCH_CODES
from .sim_batch_shards import (  # noqa: F401
    SUBMIT_ONLY_UNSUPPORTED_CODE,
    ShardFingerprint,
    corner_request_sha256,
    refuse_capped_submit,
    request_sha256,
    shard_attach_scope,
    shard_map_request_fields,
)
from .sim_batch_stale import stale_fields
from .sim_batch_submit_plan import (
    open_submit_manifest,
    receipt_unit_starts,
    recorded_submit_shards,
    submit_batch_shards,
)
from .sim_batch_transport import CREDENTIAL_RETRY_DELAYS, run_aws
from .sim_batch_unstarted import confirm_unstarted, with_unstarted_fields
from .sim_batch_upload import staged_job
from .sim_errors import SimError
from .sim_exit_reason import failed_job_exit_reason
from .sim_staging import StagedNetlist

#: Schema version of the two payloads this module builds. They are new
#: documents (not a field on the sim report), so they start at 1.
ASYNC_SCHEMA_VERSION = 1

#: ``error.code`` for a job id with no ``job.json`` under the jobs prefix.
BATCH_JOB_NOT_FOUND_CODE = "batch_job_not_found"
#: ``error.code`` for a job id that is not a legal S3-prefix / EC2-tag token.
BATCH_JOB_ID_INVALID_CODE = "batch_job_id_invalid"

#: The state a job reports before the instance has written any
#: ``status.json`` (not booted yet) -- a normal condition, not an error.
PENDING_STATE = "pending"

#: ``status.json`` fields passed through to the status payload verbatim
#: (absent ones are dropped, not nulled). ``progress`` (issue #4291) is an
#: object the runner may publish while a job runs, e.g.
#: ``{"sim_time_s": ..., "stop_time_s": ...}``; absent when it does not.
_STATUS_PASSTHROUGH = (
    "detail",
    "started_at",
    "updated_at",
    "elapsed_seconds",
    "exit_code",
    "tool",
    "progress",
)
_STATUS_INSTANCE_FIELDS = (
    "instance_type",
    "region",
    "lifecycle",
    "spot",
    "concurrency",
    "physical_cores",
    "vcpus",
)

_MISSING_HEAD_CODES = {"404", "404 Not Found", "Not Found", "NotFound", "NoSuchKey"}
_MISSING_HEAD_ERROR = re.compile(
    r"^(?:aws: \[ERROR\]: )?An error occurred \((?:404|NotFound|NoSuchKey)\)"
    r"(?= when calling the HeadObject operation\b|:|$)",
    re.MULTILINE,
)


def _check_job_id(job_id: str) -> None:
    if not _JOB_ID_RE.fullmatch(job_id):
        raise SimError(
            f"invalid batch job id {job_id!r} "
            "(allowed: letters, digits, '.', '_', '-')",
            code=BATCH_JOB_ID_INVALID_CODE,
        )


def submit_only(
    *,
    request: dict[str, Any],
    corner_points: list[Any],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    request_dir: str | None = None,
    artifacts_dir: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    shard_fingerprint: ShardFingerprint | None = None,
    hosts: int | None = None,
    netlist_sha256: str | None = None,
    batch_netlist: BatchNetlist | None = None,
    submit_token: str | None = None,
) -> dict[str, Any]:
    """Upload and launch batch jobs, then return their identities for attach.

    Bucket, runner-version and whole-job ceiling checks run before any S3
    write. Each job uses the caller's captured netlist snapshot (#8947).
    With ``artifacts_dir``, a single job needs a receipt before launch
    (#10591). Until then the submit record keeps the job ID. The token is
    stored with the job (#10745), and receipt completion is best-effort.
    A split from the batch config or hosts writes a shard map and returns
    ``sharded``, ``shards`` and ``manifest_path`` in place of ``job_id``.
    A retry uses the map's recorded plan. The ceiling assessment describes
    the largest shard, and either receipt can carry runner diagnostics.
    """
    sim_batch_submit_record.check_submit_token(  # before anything is staged
        submit_token, submit_only=True, dry_run=False
    )
    config = resolve_batch_config(
        request, corner_count=len(corner_points), timeout_s=timeout_s, for_launch=True
    )
    manifest = open_submit_manifest(
        artifacts_dir, shard_fingerprint, config, request, runner=runner
    )
    shards: list[list[Any]] = []
    if manifest is not None:
        shards = recorded_submit_shards(manifest, corner_points)
        hosts = manifest.hosts
    job_ceiling, hosts = plan_batch_job(
        config,
        unit_count=len(corner_points),
        timeout_s=timeout_s,
        hosts=hosts or 1,
        runner=runner,
        request=request,
        recorded_shard_size=max(map(len, shards), default=None),
    )
    sim_batch_submit_record.refuse_sharded_token(
        submit_token, hosts, saved_map=manifest is not None
    )
    if manifest is None and hosts > 1:
        refuse_capped_submit(hosts, config.max_concurrent_jobs, "a request")
        shards = sim_batch._shard_corner_points(corner_points, hosts)
        manifest = open_submit_manifest(
            artifacts_dir, shard_fingerprint, config, request, hosts=hosts
        )
        assert manifest is not None
    if manifest is not None:
        unit_starts = receipt_unit_starts(corner_points, shards)
        staged = fleet_netlist(request, netlist_path, request_dir, batch_netlist)
        return _submit_sharded(
            request=request,
            config=config,
            shards=shards,
            unit_starts=unit_starts,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            request_dir=request_dir,
            manifest=manifest,
            runner=runner,
            job_ceiling=job_ceiling,
            staged=staged,
        )
    batch_netlist = job_netlist(request, netlist_path, batch_netlist, netlist_sha256)
    job_id = new_job_id()
    try:
        spec = _prepare_batch_job_spec(
            request,
            netlist_path,
            config=config,
            job_id=job_id,
            corner_count=len(corner_points),
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            request_dir=request_dir,
            captured_netlist=batch_netlist.require_staged(),
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    with staged_job(spec, artifacts_dir, corner_points) as upload:
        return launch_prepared_job(
            job_id=job_id,
            config=config,
            spec=spec,
            receipt_identity=sim_batch_receipt.corner_receipt_identity(
                request,
                batch_netlist.sha256,
                batch_netlist.closure_key(),
                corner_points=corner_points,
            ),
            unit_count=len(corner_points),
            job_ceiling=job_ceiling,
            artifacts_dir=artifacts_dir,
            runner=runner,
            submit_token=submit_token,
            **upload,
        ) | prelaunch_diagnostics_field(config)


def _submit_sharded(
    *,
    request: dict[str, Any],
    config: BatchConfig,
    shards: list[list[Any]],
    unit_starts: list[int],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    request_dir: str | None,
    manifest: sim_batch._ShardManifest,
    runner: remote_transport.CommandRunner | None,
    job_ceiling: dict[str, Any],
    staged: StagedNetlist,
) -> dict[str, Any]:
    """Launch the admitted shard plan and return its submit receipt."""
    try:
        identities, manifest_path = submit_batch_shards(
            config=config,
            request=request,
            shards=shards,
            unit_starts=unit_starts,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            manifest=manifest,
            request_dir=request_dir,
            runner=runner,
            staged=staged,
            job_bound_s=job_ceiling["job_bound_s"],
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    return {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        "sharded": True,
        "shards": identities,
        "manifest_path": manifest_path,
        "bucket": config.bucket,
        "region": config.region,
        "jobs_prefix": config.jobs_prefix,
        "launched_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_sha256": manifest._location.get("request_sha256")
        or corner_request_sha256(request),
        "unit_count": job_ceiling["unit_count"],
        "job_ceiling": job_ceiling,
    } | prelaunch_diagnostics_field(config)


def launch_prepared_job(
    *,
    config: BatchConfig,
    spec: Any,
    job_id: str | None = None,
    unit_count: int,
    job_ceiling: dict[str, Any] | None,
    receipt_identity: dict[str, Any],
    artifacts_dir: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    submit_extra: dict[str, Any] | None = None,
    launch_extra: dict[str, Any] | None = None,
    on_capacity_refused: Callable[[str], None] | None = None,
    submit_token: str | None = None,
    before_upload: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Upload a corner or deck job. Keep its submit record until launch succeeds
    and the receipt names the job (#10591, #10745)."""
    sim_batch_submit_record.check_submit_token(
        submit_token, submit_only=True, dry_run=False
    )
    job_id = new_job_id() if job_id is None else job_id
    _check_job_id(job_id)
    digest = receipt_identity["request_sha256"]
    record = sim_batch_submit_record.write_submit_record(
        artifacts_dir, config, job_id, digest, submit_token
    )
    launch = dict(launch_extra or {})
    recorded = None
    if artifacts_dir is not None:
        path = os.path.join(artifacts_dir, BATCH_RECEIPT_FILENAME)
        recorded = LaunchRecord.for_submit(
            path, config, job_id, receipt_identity, launch.pop("on_phase", None)
        )
    before_upload()  # the staged inputs and submit record are ready
    staged_identity = None
    try:
        submit_job(
            config,
            job_id,
            spec,
            runner=runner,
            unit_count=unit_count,
            submit_token=submit_token,
            **(submit_extra or {}),
        )
        staged_identity = {"job_id": job_id, "region": config.region}
        if recorded is None:
            launch_single_job(config, job_id, runner=runner, **launch)
        else:
            recorded.run(launch_single_job, config, job_id, runner=runner, **launch)
    except BatchError as exc:
        error = SimError(f"batch backend failed: {exc}", code=exc.code)
        if staged_identity is not None and exc.code in RETRYABLE_LAUNCH_CODES:
            prefix = config.jobs_prefix.replace(config.bucket, "<bucket>")
            error.details = {**staged_identity, "jobs_prefix": prefix}
            if on_capacity_refused is not None:
                on_capacity_refused(exc.code)
        raise error from exc
    launched_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if recorded is not None:
        recorded.launched()  # never raises: the job is paid for, its id returned
    sim_batch_submit_record.drop_submit_record(record, job_id)
    return {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        **staged_identity,
        "bucket": config.bucket,
        "jobs_prefix": config.jobs_prefix,
        "job_uri": job_uri(config, job_id),
        "launched_at": launched_at,
        "request_sha256": digest,
        "unit_count": unit_count,
        "job_ceiling": job_ceiling,
    }


def _job_head(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    name: str = "job.json",
) -> dict[str, Any] | None:
    """``head-object`` of the job's ``name`` (parsed JSON, ``{}`` if not JSON),
    or ``None`` on a 404; any other failure is a transport error."""
    what = f"aws s3api head-object ({name})"
    bucket_key = f"{config.jobs_prefix}/{job_id}/{name}"
    # A profile can default to text even when we need the metadata as JSON.
    argv = _aws_argv(config, "--output", "json", "s3api", "head-object")
    argv += ["--bucket", config.bucket, "--key", bucket_key]
    try:
        result = run_aws(run, argv, 60.0, what)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        detail = str(exc).replace(config.bucket, "<bucket>")
        raise BatchError(f"{what} failed: {detail}") from exc
    if result.returncode == 0:
        try:
            head = json.loads(result.stdout or "")
        except ValueError:
            return {}
        return head if isinstance(head, dict) else {}
    detail = (result.stderr or "").strip()
    if detail in _MISSING_HEAD_CODES or _MISSING_HEAD_ERROR.search(detail):
        return None
    raise BatchError(
        f"{what} failed (exit {result.returncode}): "
        f"{detail.replace(config.bucket, '<bucket>')}"
    )


def read_job_status(
    request: dict[str, Any],
    job_id: str,
    *,
    runner: remote_transport.CommandRunner | None = None,
    now: datetime | None = None,
    request_path: str | None = None,
) -> dict[str, Any]:
    """One status read for ``job_id``: ``status.json`` fields as JSON.

    ``request`` supplies only the bucket/region/profile resolution (its
    ``batch`` block, the ``KLT_BATCH_*`` environment, the fleet config). A
    job with no ``status.json`` yet reports ``state: "pending"``; a job id
    with no ``job.json`` is a :class:`~klayout_tools.sim.SimError` carrying
    :data:`BATCH_JOB_NOT_FOUND_CODE`. Submits nothing and re-launches
    nothing, whatever the state (an ``interrupted`` job is the fleet's own
    reconcile to relaunch).

    A non-terminal job whose ``updated_at`` is older than its staleness
    threshold additionally carries ``stale: true`` and ``stale_seconds``
    (the age of ``updated_at``): :data:`~klayout_tools.sim_batch_stale.
    STALE_AFTER_S`, or for an old ``running`` / ``executing`` record the
    job's own submitted timeout when that is longer (one bounded, best-effort
    ``job.json`` read, issue #9712). ``state`` stays the runner's own value.
    Return the request digest, unit count, shard position and submit token
    when present in the staged object metadata.
    ``request_path`` is named in the text-only never-started commands; ``now``
    is for tests.
    """
    _check_job_id(job_id)
    # Resolved at call time so a patched default transport is honoured.
    run = runner if runner is not None else sim_batch._run_subprocess
    config = resolve_batch_config(
        request,
        corner_count=0,
        timeout_s=0.0,
        check_runner=False,
        check_budget_ceiling=False,
    )
    try:
        status, job_head = _read_status_and_head(config, job_id, run)
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    status, never_s = confirm_unstarted(config, job_id, status, job_head, now, run)

    state = PENDING_STATE if status is None else str(status.get("state") or "")
    document = status or {}
    payload: dict[str, Any] = {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "job_id": job_id,
        "bucket": config.bucket,
        "region": config.region,
        "job_uri": job_uri(config, job_id),
        "state": state,
        "terminal": state in BATCH_TERMINAL_STATES,
        "known_state": state in BATCH_TERMINAL_STATES
        or state in BATCH_WAITING_STATES
        or state == PENDING_STATE,
    }
    for key in _STATUS_PASSTHROUGH:
        if key in document:
            payload[key] = document[key]
    if state == "failed":
        payload.update(failed_job_exit_reason(config, job_id, document, run))
    payload.update(stale_fields(config, job_id, state, document, run, now))
    payload.update(status_fields(config, job_id, job_head, run))
    instance = {k: document[k] for k in _STATUS_INSTANCE_FIELDS if k in document}
    if instance:
        payload["instance"] = instance
    return with_unstarted_fields(payload, config, job_id, never_s, request_path)


def _read_status_and_head(
    config: BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """``(status, job.json head)``; neither present is a not-found error.

    A one-shot read has no poll loop behind it, so a credential lookup that
    timed out is replayed here before it is reported (issue #10485)."""
    status = _read_status(config, job_id, run, retry_delays=CREDENTIAL_RETRY_DELAYS)
    if status is not None:
        return status, None
    job_head = _job_head(config, job_id, run)
    if job_head is None:
        raise SimError(
            f"no batch job {job_id!r} under {config.bucket}/{config.jobs_prefix}/",
            code=BATCH_JOB_NOT_FOUND_CODE,
        )
    return None, job_head
