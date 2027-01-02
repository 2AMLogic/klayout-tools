"""The record of ``batch-service`` runs not yet seen to finish, kept so that
running the same command again re-attaches instead of paying twice.

The launch service treats a job id as an idempotency key and compares the
**whole** request body sent under it, the estimate and the wait included. So
the record keeps each job's id with the exact body that was posted, and a
re-run sends that body again rather than one rebuilt from rates or a wait that
may have moved since.

One entry is one run, with every job it was split into. A job's id is dropped
only when its request is known to hold nothing; the entry goes once the whole
result is in. Until then a finished job keeps its id, so a re-run collects it
again instead of running it again.

``<artifacts dir>/batch-service-requests.json`` must be readable before
anything is posted, and saved before anything is posted: a submission that
could not be found again could hold budget twice.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_int
from .sim_batch_service_request import canonical_sha256, request_digest
from .sim_errors import SimError

RECORD_UNUSABLE_CODE = "batch_service_record_unusable"

#: Open runs of one artifacts directory.
OPEN_REQUESTS_FILENAME = "batch-service-requests.json"
_OPEN_REQUESTS_SCHEMA = 1


@dataclass(frozen=True)
class RecordedJob:
    """One job of a recorded run: its unit count and, while a request made
    for it may still matter, that request's id and body as posted."""

    units: int
    job_id: str | None = None
    body: dict[str, Any] | None = None
    #: The simulation request the job was built from, as JSON text. The same
    #: request with its keys in another order is the same run, but would not
    #: give the inputs the service already holds the digests of.
    request: str | None = None


def _read_job(entry: Any) -> RecordedJob:
    if not isinstance(entry, dict) or not is_int(entry.get("units")):
        raise ValueError("a job entry is malformed")
    units, job_id, body = entry["units"], entry.get("job_id"), entry.get("body")
    if job_id is None and body is None:
        return RecordedJob(units)
    if not isinstance(body, dict) or not job_id or body.get("job_id") != job_id:
        raise ValueError("a job entry does not match its request")
    request = entry.get("request")
    if not isinstance(request, str):
        raise ValueError("a job entry does not hold what it was built from")
    if not is_int(body["shape"]["max_seconds"]) or "estimate_usd_micros" not in body:
        raise ValueError("a recorded request is incomplete")
    if (
        entry.get("body_sha256") != canonical_sha256(body)
        or body.get("request_digest") != request_digest(body)
        or (body.get("idempotency_key"), body.get("units")) != (job_id, units)
    ):
        raise ValueError("a recorded request is not the one that was posted")
    return RecordedJob(units, job_id, body, request)


def _written(job: RecordedJob) -> dict[str, Any]:
    """``job`` as the record holds it. The body names the repo and issue that
    are charged and the command that is run, and it is posted again as it is,
    so its own digest goes with it."""
    if job.body is None:
        return dict(vars(job))
    return {**vars(job), "body_sha256": canonical_sha256(job.body)}


class OpenRequests:
    """The runs one artifacts directory has not seen finish, by what each
    asked for. Without an artifacts directory they live in memory only."""

    def __init__(self, artifacts_dir: str | None) -> None:
        self._path = (
            os.path.join(artifacts_dir, OPEN_REQUESTS_FILENAME)
            if artifacts_dir
            else None
        )
        self._lock = threading.Lock()
        self._memory: dict[str, list[RecordedJob]] = {}

    def _unusable(self, action: str, reason: str) -> SimError:
        return SimError(
            f"backend 'batch-service': the record of open requests {self._path} "
            f"cannot be {action} ({reason}). It names requests that may still "
            "hold budget, so nothing was submitted without it: restore it, or "
            "move it away once those requests are finished or cancelled",
            code=RECORD_UNUSABLE_CODE,
        )

    def _load(self) -> dict[str, list[RecordedJob]]:
        if self._path is None:
            return dict(self._memory)
        try:
            with open(self._path, encoding="utf-8") as handle:
                document = json.load(handle)
            if document["schema_version"] != _OPEN_REQUESTS_SCHEMA:
                raise ValueError("it has another schema_version")
            return {
                asked: [_read_job(entry) for entry in jobs]
                for asked, jobs in document["open"].items()
            }
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise self._unusable("read", exc.strerror or "unreadable") from None
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise self._unusable("read", "it is not a valid record") from None

    def _store(self, entries: dict[str, list[RecordedJob]]) -> None:
        if self._path is None:
            self._memory = entries
            return
        document = {
            "schema_version": _OPEN_REQUESTS_SCHEMA,
            "open": {
                asked: [_written(job) for job in jobs]
                for asked, jobs in entries.items()
            },
        }
        scratch = f"{self._path}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(scratch, "w", encoding="utf-8") as handle:
                json.dump(document, handle, indent=2, sort_keys=True)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(scratch, self._path)
        except OSError as exc:
            with contextlib.suppress(OSError):
                os.unlink(scratch)
            raise self._unusable("written", exc.strerror or "unwritable") from None

    def not_this_run(self) -> SimError:
        """A recorded request that charges or sizes the job differently from
        the run it is recorded for."""
        return self._unusable("used", "a recorded request is not this run's")

    def recorded(self, asked: str, units: int) -> list[RecordedJob]:
        """The jobs of the open run keyed ``asked``; empty when there is none.
        They must cover the run's ``units``."""
        with self._lock:
            jobs = self._load().get(asked, [])
        if jobs and sum(job.units for job in jobs) != units:
            raise self._unusable("read", "it does not cover the run's units")
        return jobs

    def original(self, jobs: Sequence[RecordedJob], sent: dict[str, Any]) -> Any:
        """``sent`` in the key order its recorded ``jobs`` were built from, or
        as it is when none is on record."""
        text = next((job.request for job in jobs if job.request is not None), None)
        if text is None:
            return sent
        try:
            original = json.loads(text)
        except (ValueError, RecursionError):
            raise self.not_this_run() from None
        if canonical_sha256(original) != canonical_sha256(sent):
            raise self.not_this_run()
        return original

    def others(self, asked: str) -> list[str]:
        """Job ids this directory still holds open for different requests."""
        with self._lock:
            entries = self._load()
        return [
            job.job_id
            for key, jobs in entries.items()
            if key != asked
            for job in jobs
            if job.job_id is not None
        ]

    def save(self, asked: str, jobs: Sequence[RecordedJob]) -> None:
        """Record the run keyed ``asked``, or forget it when none of its jobs
        has a request that may still matter."""
        with self._lock:
            entries = self._load()
            if any(job.job_id is not None for job in jobs):
                entries[asked] = list(jobs)
            elif entries.pop(asked, None) is None:
                return
            self._store(entries)
