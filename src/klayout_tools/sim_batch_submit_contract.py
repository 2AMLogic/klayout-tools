"""Check an uploaded job against the ``--submit-only`` retry that would reuse it.

The fleet runs a job as its uploaded ``job.json`` states. A retry can launch
that job, or report it under a revised request, but cannot change it."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

from . import remote_transport, sim_batch, sim_batch_receipt
from ._digest import canonical_json_sha256, normalize_sha256
from .sim_batch_contract_spec import BatchJobSpec
from .sim_batch_corner_recovery import IDENTITY_ENV, SUBMISSION_FIELD
from .sim_batch_knobs import DEFAULT_BATCH_CAPACITY
from .sim_batch_stale import _submitted_timeout_s
from .sim_errors import SimError


def _read_contract(
    config: sim_batch.BatchConfig,
    job_id: str,
    runner: remote_transport.CommandRunner | None,
) -> dict[str, Any] | None:
    """The uploaded ``job.json``, or ``None`` when it is not a JSON object. A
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


def _retain_submission(entry: dict[str, Any], cmd: object, spec: BatchJobSpec) -> None:
    """Bind the verified staged deck and includes to the identity actually
    given to this worker, so recovery can still check both after a retry."""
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
        }


def verify_uploaded_contracts(
    path: str,
    reusable: dict[str, dict[str, Any]],
    uploaded: dict[str, str],
    config: sim_batch.BatchConfig,
    job_bound_s: float,
    *,
    prepare: Callable[[int, str], BatchJobSpec] | None = None,
    runner: remote_transport.CommandRunner | None = None,
) -> None:
    """Refuse to reuse a job whose ``job.json`` this retry does not cover.

    Every job in ``uploaded`` (shard key to job ID, not yet launched) must be
    bounded within this retry's assessment. ``prepare`` is given when the
    request differs from the map's: the launched jobs in ``reusable`` are then
    checked too, and each job's execution and purchase settings must equal
    those this request would upload."""
    allowed = math.ceil(job_bound_s)
    jobs = dict(uploaded)
    if prepare is not None:
        jobs.update(
            (key, str(entry["job_id"]))
            for key, entry in reusable.items()
            if entry.get("state") != "pending"
        )
    for key, job_id in sorted(jobs.items(), key=lambda item: int(item[0])):
        contract = _read_contract(config, job_id, runner)
        bound = _submitted_timeout_s(contract)
        shard = f"--submit-only: shard map {path}: shard {key} (job {job_id})"
        if contract is None or bound is None:
            raise SimError(
                f"{shard}: cannot verify the uploaded job bound from its "
                "job.json; retry once it can be read, or use a distinct -o "
                "directory",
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
        if prepare is None:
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
        _retain_submission(reusable[key], contract.get("cmd"), spec)
