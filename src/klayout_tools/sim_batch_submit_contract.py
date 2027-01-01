"""Check an uploaded job against the ``--submit-only`` retry or ``--resume``
that would reuse it.

The fleet runs a job as its uploaded ``job.json`` states. A later run can launch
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
    sim_batch_launch_receipt,
    sim_batch_launch_record,
    sim_batch_launch_seen,
    sim_batch_receipt,
    sim_batch_shard_map,
)
from ._broken_pipe import print_diagnostic
from ._digest import canonical_json_sha256, normalize_sha256
from .sim_batch_contract import BATCH_JOB_CEILING_CODE, BATCH_WAITING_STATES
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_corner_recovery import IDENTITY_ENV, SUBMISSION_FIELD
from .sim_batch_knobs import DEFAULT_BATCH_CAPACITY
from .sim_batch_request_identity import collection_request_sha256
from .sim_batch_stale import _submitted_timeout_s
from .sim_errors import SimError

#: The ``status.json`` states only a job that got an instance reaches. A queued
#: job can publish ``pending``, and ``cancelled`` can withdraw one that never ran.
_RAN_STATES = (*BATCH_WAITING_STATES, "done", "failed", "timeout")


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


class StagedJobOverBound(sim_batch_launch_seen.UnlaunchedJobUnusable):
    """A staged job's uploaded bound is not within what this run admits."""


def check_staged_bound(
    config: sim_batch.BatchConfig,
    job_id: str,
    admitted_s: int,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Raise :class:`StagedJobOverBound` unless the uploaded ``job.json`` of
    ``job_id`` states a timeout of at most ``admitted_s``, the bound this run
    would upload for the same units. A failed read raises as itself."""
    bound = _submitted_timeout_s(_read_contract(config, job_id, runner))
    if bound is not None and bound <= admitted_s:
        return
    stated = "no positive timeout_seconds" if bound is None else f"a {bound:g}s bound"
    raise StagedJobOverBound(
        f"job {job_id} was uploaded with {stated}, but this run admits at most "
        f"{admitted_s}s and an uploaded job cannot be changed",
        code=BATCH_JOB_CEILING_CODE,
    )


def reconcile_launched(
    entries: sim_batch._ShardEntries,
    config: sim_batch.BatchConfig,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Move to ``launched`` every ``pending``, ``submitted`` or ``launching``
    row whose job has evidence of a launch: an instance in the fleet's
    inventory, which it holds before its first status, or a ``status.json``. A
    map whose later writes were lost can still record such a state; uploading or
    launching from a ``pending`` or ``submitted`` one would act on a running job
    or pay for it twice. Such a job is unlaunched only when its ``status.json``
    is confirmed missing and the inventory accounts for every instance without
    listing it; anything else raises. A ``launching`` row moves only on an
    instance or a status that says the job ran (:data:`_RAN_STATES`), and
    otherwise stays as it is: the retry never launches it again
    (issue #12300)."""
    unsettled = {
        key: str(entry["job_id"])
        for key, entry in entries.items()
        if entry.get("state") in ("pending", "submitted", "launching")
    }
    if not unsettled:
        return
    run = runner if runner is not None else sim_batch._run_subprocess
    # Read before any status: an instance that leaves the inventory between the
    # two reads has published its status.
    listed = sim_batch_launch_record.listed_jobs(config, run)
    for key, job_id in unsettled.items():
        unconfirmed = entries[key].get("state") == "launching"
        if listed is not None and job_id in listed:
            phase = "allocated"
        elif unconfirmed:
            if not _status_says_ran(config, job_id, run):
                continue
            phase = "launched"
        elif sim_batch_launch_record.status_published(config, job_id, run):
            phase = "launched"
        elif listed is None or None in listed:
            raise sim_batch.BatchError(
                f"cannot tell whether batch job {job_id} was launched, so it was "
                "not launched again: it has no status.json, and the fleet "
                "inventory cannot rule out an instance for it",
                code=sim_batch_launch_record.STATUS_UNREADABLE_CODE,
                recovery_hint=(
                    "Retry once `klt sim <request> --backend batch --list-jobs` "
                    "reads the inventory and names the job of every instance"
                ),
            )
        else:
            continue
        updated = sim_batch_shard_map.advance_entry(entries[key], phase)
        entries[key] = updated or entries[key]


def _status_says_ran(
    config: sim_batch.BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
) -> bool:
    """Whether the job's ``status.json`` parses and states that it ran. One that
    cannot be read is no evidence."""
    try:
        status = sim_batch._read_status(config, job_id, run)
    except sim_batch.BatchError:
        return False
    return status is not None and status.get("state") in _RAN_STATES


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
    sim_batch_launch_receipt.retain_receipt_request(entry, request)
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
        # A row uploaded again keeps its identity, but job.json is this request's.
        sim_batch_launch_receipt.retain_receipt_request(entry, request)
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
