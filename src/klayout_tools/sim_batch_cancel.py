"""Cancel one ``batch`` fleet job by id, and the client side of the
``cancelled`` terminal state (issue #4351; the fleet primitive is
2AMLogic/2am#6502).

``klt sim --cancel JOB_ID`` shells out to 2am's
``batch-fleet-provision.sh cancel <job-id> --apply`` -- never a native AWS
call from klt: the script's bookkeeping order is load-bearing (mark
``status.json`` ``cancelled``, write the end record, only then terminate),
and terminating first would read as ``abandoned`` to the fleet's
``reconcile`` and get the job re-launched.

This module reads :mod:`klayout_tools.sim_batch`'s transport helpers, which
is why :func:`klayout_tools.sim_batch.poll_status` imports
:func:`terminal_or_cancelled` deferred, at call time, instead of at module
scope -- a top-level import here would be circular.

The fleet's ``cancel`` reaches only a job that has a pending or running
instance. One that was accepted into the queue but never provisioned is
refused ("nothing to cancel"), so klt reads that job's state once and, finding
it ``pending``, attaches :data:`QUEUED_JOB_HINT` to the refusal (issue #8359).
klt never writes ``status.json`` itself: marking such a job terminal is the
fleet-side fix (2am's ``cmd_cancel``).
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from typing import Any

from . import remote_transport, sim_batch
from .sim_batch_async import (
    _MISSING_HEAD_CODES,
    PENDING_STATE,
    _check_job_id,
)
from .sim_batch_contract import (
    BATCH_JOB_CANCELLED_CODE,
    CANCELLED_STATE,
    BatchError,
)
from .sim_batch_observer import INSTANCE_LISTED_STATE
from .sim_errors import SimError

#: Machine-readable ``error.code`` when the fleet script refuses a cancel
#: because the job has nothing live to terminate ("has no pending or running
#: instance ... nothing to cancel, nothing written").
CANCEL_NOTHING_TO_CANCEL_CODE = "batch_cancel_nothing_to_cancel"

#: The stderr fragment of 2am's refusal line that identifies that case -- the
#: same text-match approach :func:`sim_batch._classify_launch_failure` takes
#: for ``launch`` refusals (the script exits ``1`` for every one of them).
_NOTHING_TO_CANCEL_MARKER = "nothing to cancel"

#: Machine-readable ``error.code`` when the provisioner does not know the
#: queued-only withdrawal verb (``cancel-queued``): its argument parser answers
#: ``unknown argument: cancel-queued (try --help)`` and exits 2. The fleet
#: dependency is tracked in issue #10053.
CANCEL_UNSUPPORTED_CODE = "batch_cancel_unsupported"

_UNSUPPORTED_MARKER = "unknown argument: cancel-queued"

_FAILED_TERMINATION = re.compile(r"\bcould not terminate (i-[a-z0-9]+)(?=\s|[.,:]|$)")

_S3_READ_ERROR = re.compile(
    r"(?:aws: \[ERROR\]: )?An error occurred \(([^)]+)\)"
    r"(?= when calling the (?:HeadObject|GetObject) operation\b|:|$)"
)

#: One cancel is an instance listing, one S3 write and one terminate call.
_CANCEL_TIMEOUT_S = 900.0

#: Schema version of the cancel envelope (a new document, so it starts at 1).
CANCEL_SCHEMA_VERSION = 1


class BatchCancelDestinationMismatch(SimError):
    """The provisioner's destination changed or could not be verified."""


class BatchCancelNothingToCancel(SimError):
    """The fleet's cancel verb found nothing live to terminate (issue #4351).

    ``status_state`` carries the recognized state from the follow-up read, or
    ``None`` if inconclusive. ``hint`` (issue #8359) is set when the job's
    ``status.json`` positively shows the job is queued, on either of two
    paths: (a) the read succeeds, parses to an object and its ``state`` is
    ``pending``; or (b) the read fails with a missing-object error
    (:func:`_status_object_missing`) and ``job.json`` exists
    (:func:`sim_batch.job_exists`). The job was accepted into the queue but
    never provisioned, so the cancel verb short-circuits before the
    bookkeeping that would stop the reconciler from later launching it. Such
    a job cannot be cancelled from the client; :data:`QUEUED_JOB_HINT` says
    so. ``None`` for every other state and for an inconclusive read (any
    other failure or exception)."""

    def __init__(
        self, message: str, *, hint: str | None = None, status_state: str | None = None
    ) -> None:
        super().__init__(message, code=CANCEL_NOTHING_TO_CANCEL_CODE)
        self.hint = hint
        self.status_state = status_state


#: The envelope's additive ``error.hint`` for a refused cancel whose job
#: reads ``pending`` (issue #8359).
QUEUED_JOB_HINT = (
    "job is pending (queued but not launched), so the fleet's cancel verb has "
    "no instance to terminate: the client cannot cancel it from here. A "
    "fleet-side cancel (2AMLogic/2am batch-fleet-provision.sh) is needed to "
    "keep it from launching later; klt sim --job-status <job-id> reads its "
    "state"
)


def terminal_or_cancelled(job_id: str, status: dict[str, Any]) -> dict[str, Any]:
    """``status`` when its state is a plain terminal state; a
    :class:`BatchError` carrying ``batch_job_cancelled`` when it is
    ``cancelled`` (issue #4351).

    This is the terminal return of :func:`sim_batch.poll_status`: every
    waiting path (a blocking ``klt sim --backend batch``, ``--attach``) fails
    fast on a cancelled job instead of collecting one that will never
    produce results."""
    if str(status.get("state") or "") == CANCELLED_STATE:
        raise BatchError(
            f"job {job_id} was cancelled (klt sim --cancel); nothing is "
            "re-launched and no results are coming",
            code=BATCH_JOB_CANCELLED_CODE,
        )
    return status


def provisioner_owns_store(config: sim_batch.BatchConfig) -> bool:
    """Whether ``config``'s job store is the one the provisioner reads. Its
    cancel verb has no bucket or prefix argument, so it can reach no other."""
    fleet = sim_batch._read_fleet_config(config.provision_script)
    return _matches_store(config, fleet)


def _matches_store(config: sim_batch.BatchConfig, fleet: dict[str, str]) -> bool:
    return (fleet.get("BATCH_JOB_BUCKET"), fleet.get("BATCH_JOBS_PREFIX")) == (
        config.bucket,
        config.jobs_prefix,
    )


def _require_destination(config: sim_batch.BatchConfig) -> None:
    # The provisioner reads the job store from its own fleet config.
    fleet = sim_batch._read_fleet_config(config.provision_script)
    if not _matches_store(config, fleet):
        raise BatchCancelDestinationMismatch(
            "cannot cancel: the job store must match BATCH_JOB_BUCKET and "
            "BATCH_JOBS_PREFIX in batch-fleet.env beside the provision script; "
            "check the fleet configuration and any batch bucket or prefix override"
        )
    # With no --region argument the provisioner uses its own default. Refuse
    # a newly configured region that would bypass the pinned destination.
    if config.region is None and fleet.get("BATCH_REGION"):
        raise BatchCancelDestinationMismatch(
            "cannot cancel: the fleet region changed after resolving the destination"
        )


def resolve_cancel_config(request: dict[str, Any]) -> sim_batch.BatchConfig:
    """The destination a cancel of ``request``'s jobs acts on, refused unless
    its job store is the provisioner's own."""
    config = sim_batch.resolve_batch_config(
        request,
        corner_count=0,
        timeout_s=0.0,
        check_runner=False,
        check_budget_ceiling=False,
    )
    _require_destination(config)
    return config


def job_already_finished(job_id: str, refusal: str) -> bool:
    """Whether ``refusal`` is the provisioner declining to cancel ``job_id``
    because the job already finished."""
    return (
        re.search(rf"\bjob {re.escape(job_id)} already finished \(", refusal)
        is not None
    )


def _run_cancel(
    config: sim_batch.BatchConfig,
    job_id: str,
    verb: str,
    runner: remote_transport.CommandRunner | None,
) -> subprocess.CompletedProcess[str]:
    # Resolved at call time so a patched default transport is honoured.
    run = runner if runner is not None else sim_batch._run_subprocess
    argv = [
        config.provision_script,
        verb,
        job_id,
        "--apply",
        "--profile",
        config.profile,
    ]
    if config.region:
        argv += ["--region", config.region]
    # A previous cancel can take minutes. Recheck the store immediately before
    # each apply, keeping the validated script, profile and region pinned.
    _require_destination(config)
    try:
        result = sim_batch._run_checked(
            run,
            argv,
            _CANCEL_TIMEOUT_S,
            f"batch-fleet-provision.sh {verb}",
            classify=_classify_cancel_failure,
            redact=config.bucket,
        )
    except BatchError as exc:
        if exc.code == CANCEL_NOTHING_TO_CANCEL_CODE:
            raise _nothing_to_cancel(config, job_id, run, exc) from exc
        raise SimError(f"batch backend failed: {exc}", code=exc.code) from exc
    return result


def cancel_job_with_destination(
    request: dict[str, Any],
    job_id: str,
    *,
    runner: remote_transport.CommandRunner | None = None,
) -> tuple[dict[str, Any], str, str | None]:
    """Cancel ``job_id`` and return (cancel envelope, provisioner profile, region).

    As in :func:`sim_batch_async.read_job_status`, the request's ``batch``
    block, the ``KLT_BATCH_*`` environment and the fleet config resolve the
    bucket, region, profile and script. Pass ``{}`` for a request-less cancel.

    The envelope contains ``schema_version``, ``job_id``, ``state`` (set to
    ``"cancelled"``), ``bucket``, ``region`` and ``job_uri``. If the script warns,
    ``warnings`` contains its stderr lines with the bucket redacted. If it
    names instances it could not terminate, ``unterminated_instances`` lists
    their IDs in warning order.

    A malformed ID raises :class:`SimError` with
    :data:`sim_batch_async.BATCH_JOB_ID_INVALID_CODE` before any subprocess
    runs. If the fleet reports nothing live to cancel, it raises
    :class:`BatchCancelNothingToCancel` with a hint when the status check
    identifies a pending job. Other script failures raise :class:`SimError`
    with the bucket redacted from stderr.
    """
    _check_job_id(job_id)
    return cancel_job_with_config(resolve_cancel_config(request), job_id, runner=runner)


def cancel_job_with_config(
    config: sim_batch.BatchConfig,
    job_id: str,
    *,
    runner: remote_transport.CommandRunner | None = None,
) -> tuple[dict[str, Any], str, str | None]:
    """Cancel one job on an already resolved destination."""
    _check_job_id(job_id)
    result = _run_cancel(config, job_id, "cancel", runner)
    payload: dict[str, Any] = {
        "schema_version": CANCEL_SCHEMA_VERSION,
        "job_id": job_id,
        "state": CANCELLED_STATE,
        "bucket": config.bucket,
        "region": config.region,
        "job_uri": sim_batch.job_uri(config, job_id),
    }
    stderr = result.stderr or ""
    warnings = [
        line.strip().replace(config.bucket, "<bucket>")
        for line in stderr.splitlines()
        if line.strip()
    ]
    if warnings:
        payload["warnings"] = warnings
    instance_ids = _FAILED_TERMINATION.findall(stderr)
    if instance_ids:
        payload["unterminated_instances"] = list(dict.fromkeys(instance_ids))
    # With no --region override, the provisioner can resolve BATCH_REGION
    # from shell config that klt cannot read as a literal. Its cancel header
    # reports that region for text guidance while the envelope keeps its shape.
    region = config.region
    if region is None and instance_ids:
        header = re.search(
            rf"^== cancel job {re.escape(job_id)} \(([a-z][a-z0-9-]*-[0-9]+)\) ==$",
            result.stdout or "",
            re.MULTILINE,
        )
        if header:
            region = header[1]
    return payload, config.profile, region


def withdraw_queued_job(request: dict[str, Any], job_id: str) -> None:
    """Require an acknowledgement from the fleet's atomic cancel-queued verb.

    A provisioner that does not know the verb raises
    :data:`CANCEL_UNSUPPORTED_CODE`; the manual ``cancel`` verb is never a
    substitute, because it also terminates a running instance."""
    _check_job_id(job_id)
    result = _run_cancel(resolve_cancel_config(request), job_id, "cancel-queued", None)
    if failed := _FAILED_TERMINATION.findall(result.stderr or ""):
        raise SimError(f"fleet could not terminate {', '.join(failed)}")
    try:
        receipt = json.loads(result.stdout or "")
    except ValueError:
        receipt = None
    if not (
        isinstance(receipt, dict)
        and receipt.get("job_id") == job_id
        and receipt.get("state") == CANCELLED_STATE
    ):
        raise SimError(f"fleet did not confirm queued-only withdrawal of {job_id}")


def _status_object_missing(stderr: str, uri: str) -> bool:
    """Recognize a missing key from the AWS CLI error code for this download."""
    detail = stderr.strip().removeprefix(f"download failed: {uri} to - ")
    detail = detail.removeprefix("fatal error: ")
    error = _S3_READ_ERROR.match(detail)
    return (error[1] if error else detail) in _MISSING_HEAD_CODES


def _staged_state(
    config: sim_batch.BatchConfig, job_id: str, run: remote_transport.CommandRunner
) -> str | None:
    """Read status, inferring staging only from a confirmed missing object."""
    uri = f"{sim_batch.job_uri(config, job_id)}/status.json"
    argv = sim_batch._aws_argv(config, "s3", "cp", uri, "-")
    try:
        result = run(argv, sim_batch._BATCH_AWS_TIMEOUT_S)
        if result.returncode == 0:
            status = json.loads(result.stdout)
            state = status.get("state") if isinstance(status, dict) else None
            return state if isinstance(state, str) and state else None
        if _status_object_missing(result.stderr or "", uri) and sim_batch.job_exists(
            config, job_id, runner=run
        ):
            return PENDING_STATE
    except Exception:  # Transport or decoding failures leave the state unknown.
        return None
    return None


def withdrawal_state(
    config: sim_batch.BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    on_inventory: Callable[[sim_batch.BatchConfig, set[str]], bool] | None = None,
) -> str | None:
    """Confirm a queued job has no live instance before authorizing withdrawal.

    A descriptor without status also exists during boot. The fleet inventory
    covers that window, including pending instances. Record every member job
    it lists before deciding. A live sibling or an inconclusive inventory
    prevents the member from withdrawing jobs for a retry.
    """
    from .sim_batch_fleet_status import read_fleet_inventory

    state = _staged_state(config, job_id, run)
    if state != PENDING_STATE:
        return state
    try:
        inventory = read_fleet_inventory(config, runner=run)
    except Exception:  # A failed inventory read cannot establish absence.
        return None
    listed = {job["job_id"] for job in inventory["jobs"]}
    member_listed = on_inventory(config, listed - {None}) if on_inventory else False
    if job_id in listed:
        return INSTANCE_LISTED_STATE
    if member_listed or None in listed:
        return None
    return _staged_state(config, job_id, run)


def _nothing_to_cancel(
    config: sim_batch.BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    exc: BatchError,
) -> BatchCancelNothingToCancel:
    """Add the hint for an explicit pending state or a confirmed missing
    status object with an existing job.json. An inconclusive read leaves
    the original fleet refusal intact."""
    state = _staged_state(config, job_id, run)
    if state not in (
        *sim_batch.BATCH_TERMINAL_STATES,
        *sim_batch.BATCH_WAITING_STATES,
        PENDING_STATE,
    ):
        state = None
    hint = QUEUED_JOB_HINT if state == PENDING_STATE else None
    return BatchCancelNothingToCancel(
        f"batch backend failed: {exc}", hint=hint, status_state=state
    )


def _classify_cancel_failure(stderr: str, _returncode: int) -> str | None:
    """:data:`CANCEL_NOTHING_TO_CANCEL_CODE` when the failed cancel's stderr
    is the provisioner's "nothing to cancel" refusal,
    :data:`CANCEL_UNSUPPORTED_CODE` when its parser rejects ``cancel-queued``,
    else ``None`` (every other failure stays unclassified, as with
    ``launch``)."""
    if _NOTHING_TO_CANCEL_MARKER in stderr:
        return CANCEL_NOTHING_TO_CANCEL_CODE
    if _UNSUPPORTED_MARKER in stderr:
        return CANCEL_UNSUPPORTED_CODE
    return None
