"""What ties a staged single-job ``--submit-only`` job to the submission that
staged it (issue #10745).

The client mints a random job id, uploads the job and launches it, and writes
``batch-receipt.json`` only once the launch has answered. Under
``--wait-for-capacity`` that can take minutes, and a client stopped meanwhile
leaves a job on the fleet that nothing identifies. Two independent answers:

* the **submit record**, ``batch-submit-<job-id>.json`` in the artifacts
  directory, is on disk before the first upload and removed once the receipt
  names the same job;
* the **submit token**, a name the caller chooses (``--submit-token``), is
  stored with the staged job and returned by ``--job-status``, so it still
  answers when the submitting host is gone.

The record is not a receipt: ``--resume`` and ``--attach`` do not read it. It
says that a submission got as far as minting this id, not that the job was
staged or launched, which only the fleet knows. It has one file per job, so a
retry into the same directory does not lose the id of the job before it.

The token is object metadata on ``job.json``. That is written by the upload
that stages the job, needs no S3 permission beyond that upload's, and leaves
the ``job.json`` body, which is 2am's contract, as it is.
"""

from __future__ import annotations

import contextlib
import errno
import os
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from . import _warn, sim_batch_receipt, sim_batch_shard_map
from .sim_batch_contract import BATCH_RECEIPT_FILENAME, BatchError
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig

#: The submit record, in the artifacts directory until the receipt names the job.
BATCH_SUBMIT_RECORD_FILENAME = "batch-submit-{job_id}.json"
#: ``error.code`` of a submit refused because its record cannot be written.
SUBMIT_RECORD_UNWRITABLE_CODE = "batch_submit_record_unwritable"
#: ``error.code`` of a token outside :data:`_TOKEN_RE`.
SUBMIT_TOKEN_INVALID_CODE = "batch_submit_token_invalid"
#: ``error.code`` of a token given to a run that is not one submitted job.
SUBMIT_TOKEN_UNSUPPORTED_CODE = "batch_submit_token_unsupported"

SUBMIT_RECORD_SCHEMA_VERSION = 1

#: A job id's alphabet, and a length well inside S3's 2 KB of metadata.
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")
#: S3 stores metadata keys in lower case.
_TOKEN_METADATA_KEY = "submit-token"
#: What ``fsync`` answers on a file system that cannot sync a directory.
_NO_DIRECTORY_SYNC = frozenset({errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP})


def record_filename(job_id: str) -> str:
    return BATCH_SUBMIT_RECORD_FILENAME.format(job_id=job_id)


def check_submit_token(token: str | None, *, submit_only: bool, dry_run: bool) -> None:
    """Refuse a malformed token, and one no staged job would carry."""
    if token is None:
        return
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        raise SimError(
            f"invalid --submit-token {token!r} (allowed: 1 to 128 letters, "
            "digits, '.', '_', '-')",
            code=SUBMIT_TOKEN_INVALID_CODE,
        )
    if dry_run or not submit_only:
        raise SimError(
            "--submit-token only applies to a --submit-only run that submits a job",
            code=SUBMIT_TOKEN_UNSUPPORTED_CODE,
        )


def refuse_sharded_token(
    token: str | None, jobs: int, *, saved_map: bool = False
) -> None:
    """A token names one job, and only the ordinary single-job submit stores it.
    A sharded submit records every shard's job id in ``batch-shards.json`` before
    that shard's upload. A retry from a saved map uploads its shards the same
    way, so ``saved_map`` refuses the token even when the map lists one job."""
    if token is None:
        return
    if jobs > 1:
        reason = f"--submit-token names one job, and this request submits {jobs} jobs"
    elif saved_map:
        reason = (
            "--submit-token is not stored by a retry from a saved batch-shards.json"
        )
    else:
        return
    raise SimError(
        f"{reason}. The job ids are recorded in batch-shards.json; "
        "submit without the token",
        code=SUBMIT_TOKEN_UNSUPPORTED_CODE,
    )


def token_upload_args(token: str | None) -> tuple[str, ...]:
    """``aws s3 cp`` arguments that store ``token`` with ``job.json``."""
    return () if token is None else ("--metadata", f"{_TOKEN_METADATA_KEY}={token}")


def submit_token_field(
    config: BatchConfig, job_id: str, head: dict[str, Any] | None, run: CommandRunner
) -> dict[str, str]:
    """``{"submit_token": ...}`` for a job staged with one, else ``{}``.

    ``head`` is the ``job.json`` head when the status read already made it (a
    ``pending`` job). A read that fails is a warning: the status stands."""
    from .sim_batch_async import _job_head

    try:
        head = _job_head(config, job_id, run) if head is None else head
    except (BatchError, ValueError) as exc:
        _warn.warn(
            "klt sim: warning: could not read the submit token of batch job "
            f"{job_id}: {str(exc).replace(config.bucket, '<bucket>')}"
        )
        return {}
    metadata = (head or {}).get("Metadata")
    token = metadata.get(_TOKEN_METADATA_KEY) if isinstance(metadata, dict) else None
    return {"submit_token": token} if token and isinstance(token, str) else {}


def _sync(path: str) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _sync_directory(path: str) -> None:
    """:func:`_sync` a directory, which is what makes the record's name survive
    a host crash. A file system without directory sync is let through; any
    other failure is the record not reaching the disk, and propagates."""
    if os.name == "nt":  # pragma: no cover - a directory cannot be opened there
        return
    try:
        _sync(path)
    except OSError as exc:
        if exc.errno not in _NO_DIRECTORY_SYNC:
            raise


def write_submit_record(
    artifacts_dir: str | None,
    config: BatchConfig,
    job_id: str,
    request_sha256: str,
    token: str | None,
) -> str | None:
    """Put the job id on disk before anything is uploaded; return the path, or
    ``None`` without an artifacts directory (the receipt has the same limit).

    A record that cannot be written refuses the submit. Nothing has been
    uploaded or paid for yet, and the receipt goes to the same directory. No
    bucket in the record: its name carries the cloud account id (#4079)."""
    if artifacts_dir is None:
        return None
    path = os.path.join(artifacts_dir, record_filename(job_id))
    record: dict[str, Any] = {
        "schema_version": SUBMIT_RECORD_SCHEMA_VERSION,
        "job_id": job_id,
        "jobs_prefix": config.jobs_prefix,
        "region": config.region,
        "profile": config.profile,
        "request_sha256": request_sha256,
        "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if token is not None:
        record["submit_token"] = token
    try:
        sim_batch_shard_map._publish_batch_json(path, record)
        _sync(path)
        _sync_directory(artifacts_dir)
    except OSError as exc:
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise SimError(
            f"batch job {job_id} was not submitted: its submit record {path} cannot "
            f"be written ({exc}), so nothing was uploaded. Make the artifacts "
            "directory writable, with free space, and submit again",
            code=SUBMIT_RECORD_UNWRITABLE_CODE,
        ) from exc
    return path


def drop_submit_record(path: str | None, job_id: str) -> None:
    """Remove the record once the receipt beside it names the same job. A
    receipt that could not be written (a warning) leaves the record in place,
    since it is then the only trace of a launched job."""
    if path is None:
        return
    receipt = sim_batch_receipt._read_receipt_file(
        os.path.join(os.path.dirname(path), BATCH_RECEIPT_FILENAME)
    )
    if receipt is None or receipt.get("job_id") != job_id:
        return
    try:
        os.unlink(path)
    except OSError as exc:
        _warn.warn(
            f"klt sim: warning: could not remove submit record {path}: {exc}; "
            f"{BATCH_RECEIPT_FILENAME} names the same job"
        )
