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
  ``running`` / ``executing`` record, one ``job.json`` read that bounds its
  ``stale`` verdict, issue #9712).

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
from datetime import datetime, timezone
from typing import Any

from . import remote_transport, sim_batch, sim_batch_receipt, sim_batch_submit_record
from .sim_batch import (
    BATCH_RECEIPT_FILENAME,
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    BatchConfig,
    BatchError,
    _aws_argv,
    _prepare_batch_job_spec,
    _read_status,
    _submit_batch_shards,
    _write_batch_receipt,
    job_uri,
    new_job_id,
    resolve_batch_config,
    submit_job,
)
from .sim_batch import (
    refuse_hosts_over_units as refuse_hosts_over_units,
)
from .sim_batch_capacity_watch import launch_single_job
from .sim_batch_netlist import BatchNetlist, job_netlist
from .sim_batch_plan import plan_batch_job, prelaunch_diagnostics_field
from .sim_batch_shards import (  # noqa: F401
    ShardFingerprint,
    request_sha256,
    resolve_fingerprint,
    shard_map_request_fields,
    shard_scoped_points,
)
from .sim_batch_stale import stale_fields
from .sim_batch_transport import CREDENTIAL_RETRY_DELAYS, run_aws
from .sim_batch_unstarted import unstarted_fields
from .sim_errors import SimError

#: Schema version of the two payloads this module builds. They are new
#: documents (not a field on the sim report), so they start at 1.
ASYNC_SCHEMA_VERSION = 1

#: ``error.code`` for a request ``--submit-only`` cannot represent as one job.
SUBMIT_ONLY_UNSUPPORTED_CODE = "submit_only_unsupported"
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

#: ``new_job_id``'s alphabet -- what ``batch-fleet-provision.sh launch``
#: accepts, and therefore the only ids that can name a job.
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MISSING_HEAD_CODES = {"404", "404 Not Found", "Not Found", "NotFound", "NoSuchKey"}
_MISSING_HEAD_ERROR = re.compile(
    r"^(?:aws: \[ERROR\]: )?An error occurred \((?:404|NotFound|NoSuchKey)\)"
    r"(?= when calling the HeadObject operation\b|:|$)",
    re.MULTILINE,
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
    """Upload and launch one batch job, then return its identity at once.

    Never polls and never collects; the caller reads state with
    :func:`read_job_status`. Applies the same pre-submit gates as the
    blocking path (config/bucket resolution, runner-version check, the
    whole-job ceiling), all before the first S3 write.

    When ``artifacts_dir`` is given, the same ``batch-receipt.json`` the
    blocking path writes (issue #3065) is written after ``launch`` with
    ``state: null``, so the job id survives the caller; like the blocking
    path's, it records the include-closure key (issue #8400). The receipt is
    best-effort: a write failure is a stderr warning, never a failed submit.
    Until then :mod:`sim_batch_submit_record` keeps the id, and it stores
    ``submit_token`` with the job (issue #10745).

    A request the batch config splits (``max_units_per_job`` / ``split``
    ceiling check) submits **every shard** instead (issue #4620): the payload
    adds ``sharded: true``, ``shards[]`` (job id, unit slice) and
    ``manifest_path`` -- the ``batch-shards.json`` shard map under
    ``artifacts_dir`` that ``--attach`` takes -- and has no single
    ``job_id``. It needs ``artifacts_dir`` and ``shard_fingerprint``.
    An explicit host count above one also selects the sharded path, and the
    ceiling assessment (``job_ceiling``) then describes the largest shard
    it submits, as ``--dry-run`` and the ``--batch-set`` preflight do
    (issue #8011). ``batch_netlist`` is the caller's netlist snapshot: every
    job, single or shard, is built from the bytes it captured (#8947). Under
    ``batch.runner_version_check: "warn"`` both payloads carry the pre-launch
    request-feature diagnostic as a top-level ``diagnostics[]`` (#9040).
    """
    config = resolve_batch_config(
        request, corner_count=len(corner_points), timeout_s=timeout_s, for_launch=True
    )
    job_ceiling, hosts = plan_batch_job(
        config,
        unit_count=len(corner_points),
        timeout_s=timeout_s,
        hosts=hosts or 1,
        runner=runner,
        request=request,
    )
    sim_batch_submit_record.refuse_sharded_token(submit_token, hosts)
    if hosts > 1:
        return _submit_sharded(
            request=request,
            config=config,
            corner_points=corner_points,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            request_dir=request_dir,
            artifacts_dir=artifacts_dir,
            runner=runner,
            shard_fingerprint=resolve_fingerprint(shard_fingerprint),
            hosts=hosts,
            job_ceiling=job_ceiling,
            batch_netlist=batch_netlist,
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
    return launch_prepared_job(
        job_id=job_id,
        request=request,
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
    ) | prelaunch_diagnostics_field(config)


def _submit_sharded(
    *,
    request: dict[str, Any],
    config: BatchConfig,
    corner_points: list[Any],
    netlist_path: str,
    timeout_s: float,
    keep_artifacts: bool,
    want_waveforms: bool,
    request_dir: str | None,
    artifacts_dir: str | None,
    runner: remote_transport.CommandRunner | None,
    shard_fingerprint: str | None,
    hosts: int,
    job_ceiling: dict[str, Any],
    batch_netlist: BatchNetlist | None = None,
) -> dict[str, Any]:
    """The sharded ``--submit-only`` payload (issue #4620)."""
    if artifacts_dir is None or shard_fingerprint is None:
        raise SimError(
            "--submit-only on a sharded request needs an artifacts dir and a "
            "request fingerprint to write the shard map",
            code=SUBMIT_ONLY_UNSUPPORTED_CODE,
        )
    digest = request_sha256(request)
    try:
        shards, manifest_path = _submit_batch_shards(
            config=config,
            request=request,
            corner_points=corner_points,
            netlist_path=netlist_path,
            timeout_s=timeout_s,
            keep_artifacts=keep_artifacts,
            want_waveforms=want_waveforms,
            artifacts_dir=artifacts_dir,
            hosts=hosts,
            shard_fingerprint=shard_fingerprint,
            request_identity=shard_map_request_fields(request),
            request_dir=request_dir,
            runner=runner,
            batch_netlist=batch_netlist,
        )
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    return {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        "sharded": True,
        "shards": shards,
        "manifest_path": manifest_path,
        "bucket": config.bucket,
        "region": config.region,
        "jobs_prefix": config.jobs_prefix,
        "launched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_sha256": digest,
        "unit_count": len(corner_points),
        "job_ceiling": job_ceiling,
    } | prelaunch_diagnostics_field(config)


def launch_prepared_job(
    *,
    request: dict[str, Any],
    config: BatchConfig,
    spec: Any,
    job_id: str | None = None,
    unit_count: int,
    job_ceiling: dict[str, Any] | None,
    receipt_identity: dict[str, Any] | None = None,
    artifacts_dir: str | None = None,
    runner: remote_transport.CommandRunner | None = None,
    submit_token: str | None = None,
) -> dict[str, Any]:
    """Upload and launch an already-built job spec, then return the
    ``status: "submitted"`` payload. Shared by the corner and deck-list
    paths (issue #3958); ``job_ceiling`` is the pre-submit assessment each
    path makes (the deck-list path's since issue #8243). Leaving without a
    receipt, by an error or a kill, leaves the submit record (#10745)."""
    job_id = job_id or new_job_id()
    if receipt_identity is None:  # deck-list jobs retain their own digest format
        receipt_identity = {"request_sha256": request_sha256(request)}
    digest = receipt_identity["request_sha256"]
    record = sim_batch_submit_record.write_submit_record(
        artifacts_dir, config, job_id, digest, submit_token
    )
    stored = sim_batch_submit_record.token_upload_args(submit_token)
    try:
        submit_job(config, job_id, spec, runner=runner, job_json_args=stored)
        observed = launch_single_job(config, job_id, runner=runner)
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    launched_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if artifacts_dir is not None:
        _write_batch_receipt(
            os.path.join(artifacts_dir, BATCH_RECEIPT_FILENAME),
            {
                "job_id": job_id,
                "jobs_prefix": config.jobs_prefix,
                "region": config.region,
                "profile": getattr(config, "profile", None),
                "launched_at": launched_at,
                **receipt_identity,
                **(
                    {"allocation_confirmed": True}
                    if observed is not None and observed.allocated
                    else {}
                ),
                "state": None,
            },
        )
    sim_batch_submit_record.drop_submit_record(record, job_id)
    return {
        "schema_version": ASYNC_SCHEMA_VERSION,
        "status": "submitted",
        "job_id": job_id,
        "bucket": config.bucket,
        "region": config.region,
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
    argv = _aws_argv(
        config, "s3api", "head-object", "--bucket", config.bucket, "--key", bucket_key
    )
    try:
        result = run_aws(run, argv, 60.0, what)
    except (OSError, subprocess.TimeoutExpired) as exc:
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


def _failed_job_exit_reason(
    config: BatchConfig,
    job_id: str,
    status: dict[str, Any],
    run: remote_transport.CommandRunner,
) -> dict[str, Any]:
    """``{"exit_reason": ...}`` for a terminal ``failed`` job with a verdict
    exit (3/4), from one bounded read of ``outputs/report.json``. Any read or
    parse failure yields ``{}`` -- never turns a good status read into an
    error (issue #5019)."""
    from .sim_exit_reason import exit_reason_env, status_exit_code

    if status_exit_code(status) not in (3, 4):
        return {}
    argv = _aws_argv(
        config, "s3", "cp", f"{job_uri(config, job_id)}/outputs/report.json", "-"
    )
    try:
        result = run(argv, 60.0)
        if result.returncode != 0:
            return {}
        report = json.loads(result.stdout or "")
    except Exception:  # - best-effort enrichment
        return {}
    return exit_reason_env(status, report) if isinstance(report, dict) else {}


def read_job_status(
    request: dict[str, Any],
    job_id: str,
    *,
    runner: remote_transport.CommandRunner | None = None,
    now: datetime | None = None,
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
    A job staged with a ``--submit-token`` carries it as ``submit_token``.
    ``now`` is for tests.
    """
    if not _JOB_ID_RE.match(job_id):
        raise SimError(
            f"invalid batch job id {job_id!r} "
            "(allowed: letters, digits, '.', '_', '-')",
            code=BATCH_JOB_ID_INVALID_CODE,
        )
    # Resolved at call time so a patched default transport is honoured.
    run = runner if runner is not None else sim_batch._run_subprocess
    config = resolve_batch_config(
        request, corner_count=0, timeout_s=0.0, check_runner=False
    )
    try:
        status, job_head = _read_status_and_head(config, job_id, run)
    except BatchError as exc:
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc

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
        payload.update(_failed_job_exit_reason(config, job_id, document, run))
    payload.update(stale_fields(config, job_id, state, document, run, now))
    payload.update(unstarted_fields(job_id, status, job_head, now))
    payload.update(
        sim_batch_submit_record.submit_token_field(config, job_id, job_head, run)
    )
    instance = {k: document[k] for k in _STATUS_INSTANCE_FIELDS if k in document}
    if instance:
        payload["instance"] = instance
    return payload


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
