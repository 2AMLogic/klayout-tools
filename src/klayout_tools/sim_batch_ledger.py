"""The run-scoped ledger of the batch jobs a ``klt`` process publishes (issue
#11686).

``klt signoff --attest`` runs a declared command -- a wrapper whose last
step is usually ``klt sim --backend batch`` -- and keeps its exit status.
The facts that say *where* the simulation ran (job id, unit count, the fleet
runner's own klt version) live in the child's ``--report-out`` and
``batch-receipt.json``, which the wrapper writes to a scratch directory it
removes before it exits. Nothing then tied a passing check to a fleet job,
and a reviewer of a tool pin bump could not tell whether the fleet runner
had accepted the client version.

This module is the side channel. When ``$KLT_BATCH_JOB_LEDGER`` names a
directory, every job the process publishes through
:func:`klayout_tools.sim_batch.submit_job` appends one line to
``<directory>/batch-jobs.jsonl``, and the runner identity a collection then
reads from a job's outputs appends that job's. The attesting ``klt`` creates
the directory for one declared launch, hands it to the command's environment
and reads the lines back once the command has ended, however it ended
(:mod:`klayout_tools.signoff_attest_env`).

The contract:

- **Append-only, one JSON object per line.** A process that is killed -- a
  declared command's timeout stops its whole process group -- loses nothing
  it had already written. Lines are short, so appends from several child
  processes do not interleave on a local filesystem, and the reader skips a
  torn or malformed line.
- **What a reviewer needs, nothing host-specific.** ``job_id``, the
  ``unit_count`` the launching klt reported (``null`` when it reported
  none), and ``runner_klt_version``, ``runner_compatibility`` and
  ``client_klt_version`` as a collection observed them -- ``null`` until
  one did. No bucket name or account id (as for the receipt, issue #4079)
  and no path.
- **A job this process published only.** An ``--attach`` or ``--resume``
  collection names a job an earlier run launched; it records nothing.
- **The unit count is the caller's to say.**
  :func:`klayout_tools.sim_batch.submit_job` takes it from the path that
  built the job; a batch backend that reports none publishes ``null``, never
  a guess.
- **Never a verdict.** A ledger that cannot be written is silently skipped
  by the child, and the attestation warns at most when it cannot read one.
"""

from __future__ import annotations

import json
import os
import threading
from typing import Any

from ._batch_common import is_job_id
from ._jsonnum import is_int

#: Names the ledger directory. Unset or blank: nothing is recorded.
LEDGER_ENV = "KLT_BATCH_JOB_LEDGER"

#: The ledger file, inside the directory :data:`LEDGER_ENV` names.
LEDGER_FILENAME = "batch-jobs.jsonl"

#: The ``environment.remote`` fields a collection observed for one job.
IDENTITY_FIELDS = (
    "runner_klt_version",
    "runner_compatibility",
    "client_klt_version",
)

#: Every field of one ledger entry, in the order the attest reports them.
ENTRY_FIELDS = ("job_id", "unit_count", *IDENTITY_FIELDS)

#: A job id is an S3 prefix and an EC2 tag, in this alphabet and no longer.
_MAX_JOB_ID_CHARS = 128
_MAX_VERSION_CHARS = 200
_COMPATIBILITY = ("match", "mismatch", "unknown")

#: What the reader accepts from a file the command's own children wrote: a
#: bounded prefix, and at most this many jobs.
_MAX_BYTES = 1 << 20
MAX_ENTRIES = 1000

#: Job ids this process published, so an observation names no other job, and
#: which job's outputs each collected directory holds.
_published: set[str] = set()
_collected: dict[str, str] = {}
_lock = threading.Lock()


def _path() -> str | None:
    directory = os.environ.get(LEDGER_ENV, "").strip()
    return os.path.join(directory, LEDGER_FILENAME) if directory else None


def _append(record: dict[str, Any]) -> None:
    """Add one line to the ledger, when there is one. Best effort: the
    ledger describes a run and never decides one."""
    path = _path()
    if path is None:
        return
    try:
        with _lock, open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
    except (OSError, TypeError, ValueError):
        pass


def published(job_id: str, unit_count: int | None = None) -> None:
    """Record that this process published ``job_id`` to the fleet, covering
    ``unit_count`` units (``None`` when the launching klt does not say)."""
    with _lock:
        _published.add(job_id)
    _append({"job_id": job_id, "unit_count": unit_count})


def collected(job_id: str, directory: str) -> str:
    """Remember that the outputs under ``directory`` are job ``job_id``'s, and
    return ``directory``: the identity :func:`observed` then reads there is
    that job's."""
    with _lock:
        _collected[directory] = job_id
    return directory


def observed(directory: str | None, identity: dict[str, Any]) -> dict[str, Any]:
    """Record the runner identity a collection just read under ``directory``
    for the job it belongs to, and return ``identity`` unchanged. A job this
    process did not publish records nothing: an attached job belongs to an
    earlier run."""
    with _lock:
        job_id = _collected.get(directory) if directory is not None else None
        known = job_id is not None and job_id in _published
    if known:
        _append({"job_id": job_id, **{f: identity.get(f) for f in IDENTITY_FIELDS}})
    return identity


def reset() -> None:
    """Forget every published job. Test isolation only: one process is one
    run."""
    with _lock:
        _published.clear()
        _collected.clear()


def _version(value: Any) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= _MAX_VERSION_CHARS:
        return value if value.isprintable() else None
    return None


def _entry(line: str) -> dict[str, Any] | None:
    """The job record one ledger line holds, or ``None`` when it is not
    one (torn, malformed, or naming something that is not a job id). A
    value of the wrong shape reads as never reported."""
    try:
        record = json.loads(line)
    except ValueError:
        return None
    job_id = record.get("job_id") if isinstance(record, dict) else None
    if not isinstance(job_id, str) or not is_job_id(job_id):
        return None
    if len(job_id) > _MAX_JOB_ID_CHARS:
        return None
    units = record.get("unit_count")
    compatibility = record.get("runner_compatibility")
    return {
        "job_id": job_id,
        "unit_count": units if is_int(units) and units >= 0 else None,
        "runner_klt_version": _version(record.get("runner_klt_version")),
        "runner_compatibility": (
            compatibility if compatibility in _COMPATIBILITY else None
        ),
        "client_klt_version": _version(record.get("client_klt_version")),
    }


def read(directory: str) -> list[dict[str, Any]]:
    """Every job the ledger under ``directory`` names, in publication order:
    one ``{job_id, unit_count, runner_klt_version, runner_compatibility,
    client_klt_version}`` per job, its lines merged and a later non-null
    value kept. ``[]`` when nothing was written; a line that is not a job
    record (torn, malformed, undecodable) is skipped. Raises ``OSError``
    when a ledger is there and cannot be read."""
    try:
        with open(
            os.path.join(directory, LEDGER_FILENAME),
            encoding="utf-8",
            errors="replace",
        ) as handle:
            text = handle.read(_MAX_BYTES)
    except FileNotFoundError:
        return []
    jobs: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        entry = _entry(line)
        if entry is None:
            continue
        job = jobs.setdefault(entry["job_id"], dict.fromkeys(ENTRY_FIELDS, None))
        job.update(
            {field: value for field, value in entry.items() if value is not None}
        )
        if len(jobs) >= MAX_ENTRIES:
            break
    return list(jobs.values())
