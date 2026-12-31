"""The opt-in local record of a batch upload that failed before launch (issue
#12372).

The publication ledger (:mod:`klayout_tools.sim_batch_ledger`) starts once
``job.json`` is uploaded, so a job whose upload fails is named nowhere a caller
can count it. When ``$KLT_BATCH_UPLOAD_FAILURE_DIR`` names an existing
directory, each such job appends one JSON line to
``<directory>/batch-upload-failures.jsonl``.

The line is local, for the caller to collect with its own telemetry. Every
value in it is generated here, picked from a fixed vocabulary, or a checked job
id: no diagnostic, command, path, bucket, profile, credential or netlist text
reaches it. Writing is best effort and never changes the run's error or exit
status. ``docs/cli/sim.md`` documents the format.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
from collections.abc import Iterator
from datetime import UTC, datetime

from . import sim_batch_launch_process as launch_process
from ._batch_common import is_job_id
from .sim_batch_contract import BatchClientInterrupted, BatchError
from .sim_batch_transport import BatchCredentialError

#: Names the record's directory. Unset or blank: nothing is recorded.
FAILURE_DIR_ENV = "KLT_BATCH_UPLOAD_FAILURE_DIR"
FAILURE_FILENAME = "batch-upload-failures.jsonl"
SCHEMA_VERSION = 1

#: ``stage``: which of the job's two uploads failed.
INPUTS_STAGE = "inputs"
JOB_DOCUMENT_STAGE = "job_document"

#: ``reason`` for each category the credential classifier names. A category
#: that is not listed (an empty role cache entry) is a plain unresolved one.
_CREDENTIAL_REASONS = {
    "profile": "missing_profile",
    "expired_or_invalid": "credentials_expired_or_invalid",
    "role": "role_assumption_denied",
    "missing_process": "credential_process_missing",
    "imds": "instance_metadata_unavailable",
    "retrieval": "credential_retrieval_failed",
    "unresolvable": "credentials_unresolved",
}

_lock = threading.Lock()


def _reason(error: BatchError) -> str:
    if isinstance(error, BatchCredentialError):
        return _CREDENTIAL_REASONS.get(error.category, "credentials_unresolved")
    if isinstance(error.__cause__, subprocess.TimeoutExpired):
        return "timeout"
    if isinstance(error.__cause__, OSError):
        return "spawn_failed"
    return "transfer_failed"


def _record(job_id: str, stage: str, reason: str) -> None:
    directory = os.environ.get(FAILURE_DIR_ENV, "").strip()
    if not directory or not is_job_id(job_id):
        return
    line = json.dumps(
        {
            "schema_version": SCHEMA_VERSION,
            "failed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "job_id": job_id,
            "stage": stage,
            "reason": reason,
        },
        sort_keys=True,
    )
    path = os.path.join(directory, FAILURE_FILENAME)
    # ValueError: an environment value that cannot name a file (embedded NUL).
    with contextlib.suppress(OSError, ValueError):
        with _lock, open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


@contextlib.contextmanager
def recording(job_id: str, stage: str) -> Iterator[None]:
    """Record the :class:`BatchError` that ends job ``job_id``'s ``stage``
    upload, after its retries, and re-raise it unchanged. A client that was
    interrupted or stopped is not a failed transfer and records nothing."""
    try:
        yield
    except BatchClientInterrupted:
        raise
    except BatchError as exc:
        if not launch_process.stop_requested():
            _record(job_id, stage, _reason(exc))
        raise
