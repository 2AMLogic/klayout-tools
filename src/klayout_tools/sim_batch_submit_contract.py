"""Check an uploaded job against the ``--submit-only`` retry that would reuse it.

The fleet runs a job as its uploaded ``job.json`` states. A retry can launch
that job, or report it under a revised request, but cannot change it."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Callable
from typing import Any

from . import (
    remote_transport,
    sim_batch,
    sim_batch_launch_record,
    sim_batch_receipt,
    sim_batch_shard_map,
)
from ._broken_pipe import print_diagnostic
from ._digest import canonical_json_sha256, normalize_sha256
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_corner_recovery import IDENTITY_ENV, SUBMISSION_FIELD
from .sim_batch_knobs import DEFAULT_BATCH_CAPACITY
from .sim_batch_request_identity import collection_request_sha256
from .sim_batch_stale import _submitted_timeout_s
from .sim_errors import SimError


def _read_contract(
    config: sim_batch.BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> dict[str, Any] | None:
    """The uploaded ``job.json``, or ``None`` when the object was read but is not
    a JSON object (empty or truncated, say), which reading again cannot change. A
    failed read raises with the transport's own code after the usual credential
    retries, so it is never reported as a mismatch."""
    uri = f"{sim_batch.job_uri(config, job_id)}/job.json"
    result = sim_batch._run_checked(
        runner if runner is not None else sim_batch._run_subprocess,
        sim_batch._aws_argv(config, "s3", "cp", uri, "-"),
        sim_batch._BATCH_AWS_TIMEOUT_S,
        "aws s3 cp (submitted job.json)",
        aws_transfer=True,
        redact=config.bucket,
    )
    try:
        document = json.loads(result.stdout or "")
    except ValueError:
        return None
    return document if isinstance(document, dict) else None


def reconcile_launched(
    entries: sim_batch._ShardEntries,
    uploaded: dict[str, str],
    config: sim_batch.BatchConfig,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Drop from ``uploaded`` every job the bucket shows was launched, and move
    its row to ``launched``. A map whose later writes failed can still call such
    a job ``pending`` or ``submitted``; launching it again or replacing its
    ``job.json`` would act on a running job. Only a confirmed missing
    ``status.json`` leaves a job unlaunched: any other failed read raises."""
    run = runner if runner is not None else sim_batch._run_subprocess
    for key, job_id in list(uploaded.items()):
        if sim_batch_launch_record.status_published(config, job_id, run):
            del uploaded[key]
            updated = sim_batch_shard_map.advance_entry(entries[key], "launched")
            entries[key] = updated or entries[key]


def record_launch_phase(
    manifest: sim_batch._ShardManifest, index: int, state: str
) -> None:
    """Record a launch phase. ``launching`` precedes each paid command and must
    reach the disk first: without it a retry would launch the job again."""
    manifest.mark(index, state)
    if state == "launching" and manifest.unsaved:
        raise SimError(
            f"--submit-only: could not record the launch of shard {index} in the "
            f"shard map {manifest.path}, so its job was not launched; make it "
            "writable and retry",
            code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
        )


def _settings(document: dict[str, Any]) -> dict[str, Any]:
    """``job.json`` with fleet defaults spelled out and without the command's
    identity line, which follows the request digest and the staged inputs."""
    settings = {
        "capacity": DEFAULT_BATCH_CAPACITY,
        "image_profile": "sim",
        **document,
    }
    first, _, rest = str(settings.get("cmd", "")).partition("\n")
    if first.startswith(f"export {IDENTITY_ENV}="):
        settings["cmd"] = rest
    return settings


def retain_submission(
    entry: dict[str, Any], cmd: object, spec: BatchJobSpec, request: dict[str, Any]
) -> None:
    """Put on a job's shard map row the identity its worker was given, bound to
    the staged deck and includes and to ``request``, so that attach and resume
    can check all three after a retry changes what the identity was made from.
    An identity already on the row is kept."""
    if SUBMISSION_FIELD in entry:
        return
    prefix = f"export {IDENTITY_ENV}="
    first, _, _ = str(cmd).partition("\n")
    if first.startswith(prefix) and (
        identity := normalize_sha256(first[len(prefix) :])
    ):
        entry[SUBMISSION_FIELD] = {
            "identity": identity,
            "inputs_sha256": canonical_json_sha256(
                sim_batch_receipt.submitted_digests(spec)
            ),
            "request_sha256": collection_request_sha256(request),
        }


def record_submission(
    manifest: sim_batch._ShardManifest,
    index: int,
    job_id: str,
    spec: BatchJobSpec,
    request: dict[str, Any],
) -> None:
    """:func:`retain_submission` for a blocking run, before the job's upload."""
    key = str(index)
    with manifest._lock:
        entry = manifest._entries.get(key) or manifest.prior.get(key)
        if entry is None or entry["job_id"] != job_id:
            return
        entry = manifest._entries.setdefault(key, dict(entry))
        retain_submission(entry, spec.cmd, spec, request)
        manifest._flush_locked()


def mapped_submission(artifacts_dir: str, job_id: str) -> object:
    """The identity the directory's shard map records for ``job_id``, or
    ``None``. Attaching by job ID reads no other part of the map."""
    path = os.path.join(artifacts_dir, sim_batch.BATCH_SHARDS_FILENAME)
    try:
        with open(path, encoding="utf-8") as handle:
            rows = json.load(handle)["shards"]
        return next(
            (row.get(SUBMISSION_FIELD) for row in rows if row.get("job_id") == job_id),
            None,
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def verify_uploaded_contracts(
    path: str,
    reusable: dict[str, dict[str, Any]],
    uploaded: dict[str, str],
    config: sim_batch.BatchConfig,
    job_bound_s: float,
    *,
    request: dict[str, Any],
    prepare: Callable[[int, str], BatchJobSpec],
    request_changed: bool,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Refuse to reuse a job whose ``job.json`` this retry does not cover.

    Every job in ``uploaded`` (shard key to job ID, not yet launched) must be
    bounded within this retry's assessment. One whose ``job.json`` is not a JSON
    object cannot run as it is, so it leaves ``uploaded`` and its row returns to
    ``pending``, for the caller to upload again under the same job ID. When
    ``request_changed`` (it differs from the map's), the launched jobs in
    ``reusable`` are checked too, and each job's execution and purchase settings
    must equal those ``prepare`` builds for this request. A launched job of an
    older map, whose row lacks the worker's identity, has it read back from its
    ``job.json``."""
    allowed = math.ceil(job_bound_s)
    launched = {
        key: str(entry["job_id"])
        for key, entry in reusable.items()
        if entry.get("state") != "pending"
    }
    jobs = {**uploaded, **launched} if request_changed else dict(uploaded)
    older = {
        key: job_id
        for key, job_id in launched.items()
        if key not in jobs and SUBMISSION_FIELD not in reusable[key]
    }
    for key, job_id in sorted({**older, **jobs}.items(), key=lambda i: int(i[0])):
        contract = _read_contract(config, job_id, runner)
        if key in older:
            if contract is not None:
                spec = prepare(int(key), job_id)
                retain_submission(reusable[key], contract.get("cmd"), spec, request)
            continue
        shard = f"--submit-only: shard map {path}: shard {key} (job {job_id})"
        if contract is None:
            if key in uploaded:
                print_diagnostic(
                    f"klt sim: notice: shard {key} (job {job_id}) was never "
                    "launched and its job.json is not a JSON object; uploading "
                    "it again"
                )
                del uploaded[key]
                reusable[key]["state"] = "pending"
                continue
            raise SimError(
                f"{shard}: its job.json is not a JSON object, so the settings of "
                "this launched job cannot be verified; restore the batch "
                "settings the map records, or use a distinct -o directory",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        bound = _submitted_timeout_s(contract)
        if bound is None:
            raise SimError(
                f"{shard}: cannot verify the uploaded job bound, because its "
                "job.json states no positive timeout_seconds; use a distinct "
                "-o directory",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        if bound > allowed:
            raise SimError(
                f"{shard} was uploaded with a {bound:g}s job bound, but this "
                f"request admits at most {allowed}s and a retry cannot change an "
                "uploaded job; restore the timeout and ceiling settings it was "
                "submitted with, or use a distinct -o directory",
                code=sim_batch.BATCH_JOB_CEILING_CODE,
            )
        if not request_changed:
            continue
        spec = prepare(int(key), job_id)
        old = _settings(contract)
        new = _settings(config.job_document(spec))
        changed = sorted(k for k in {*old, *new} if old.get(k) != new.get(k))
        if changed:
            raise SimError(
                f"{shard}: this request changes job.json field(s) "
                f"{', '.join(changed)}, and a retry cannot change an uploaded "
                "job; restore the settings it was submitted with, or use a "
                "distinct -o directory",
                code=sim_batch.BATCH_SHARD_MANIFEST_CODE,
            )
        retain_submission(reusable[key], contract.get("cmd"), spec, request)
