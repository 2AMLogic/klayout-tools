"""How a ``batch-service`` job is watched once its request is with the launch
service: the request read as the fleet's ``status.json``, the command-runner
seam :func:`klayout_tools.sim_batch._poll_and_collect` polls and collects
through, and the signal handling of the wait before the job starts.
"""

from __future__ import annotations

import contextlib
import json
import signal
import subprocess
import threading
from collections.abc import Iterator
from typing import Any

from .remote_launcher import _signal_handlers_install, _signal_handlers_restore
from .sim_batch_contract import (
    BATCH_TERMINAL_STATES,
    BatchClientInterrupted,
    BatchError,
)
from .sim_batch_service_errors import (
    BACKEND,
    SERVICE_UNAVAILABLE_CODE,
    SERVICE_UNREACHABLE_CODE,
    ServiceError,
)
from .sim_batch_service_transfer import Transfers

_REQUEST_TERMINAL = ("done", "failed", "cancelled", "expired", "refused")


def status_document(document: dict[str, Any]) -> dict[str, Any] | None:
    """The request as a ``status.json``: the fleet's own mirrored status
    while the job runs, and a terminal one as soon as the request is over --
    whatever the last mirrored state was, since a job the service killed or
    gave up on never writes its own."""
    mirrored = document.get("job_status")
    status = dict(mirrored) if isinstance(mirrored, dict) else None
    state = document.get("state")
    if state not in _REQUEST_TERMINAL:
        return status
    if status is not None and status.get("state") in BATCH_TERMINAL_STATES:
        return status
    reason = document.get("end_reason")
    ended = reason if reason in BATCH_TERMINAL_STATES else None
    if ended is None:
        ended = state if state in ("done", "cancelled") else "failed"
    return {
        **(status or {}),
        "state": ended,
        "detail": f"the launch service ended the request ({reason or state})",
    }


class _ServiceRunner:
    """The fleet reads :func:`sim_batch._poll_and_collect` makes, answered
    from the launch service instead of a subprocess.

    It takes the argv that function would hand the ``aws`` CLI and serves
    the two it sends -- the ``status.json`` read and the recursive
    ``outputs/`` copy. Anything else is refused: this backend has no other
    fleet command to run."""

    def __init__(self, transfers: Transfers, document: dict[str, Any]) -> None:
        self._transfers = transfers
        self.last = document

    def __call__(
        self, argv: list[str], timeout_s: float
    ) -> subprocess.CompletedProcess[str]:
        del timeout_s
        copy = argv.index("cp") if "cp" in argv else None
        operands = argv[copy + 1 : copy + 3] if copy is not None else []
        if len(operands) == 2 and operands[0].endswith("/status.json"):
            return self._status(argv)
        if len(operands) == 2 and operands[0].endswith("/outputs/"):
            self._transfers.download_outputs(operands[1])
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise BatchError("backend 'batch-service' cannot run this fleet command")

    def _status(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        try:
            self.last = self._transfers.read()
        except ServiceError as exc:
            if exc.code in (SERVICE_UNREACHABLE_CODE, SERVICE_UNAVAILABLE_CODE):
                # Unreadable this tick: the poll clock owns the wait.
                return subprocess.CompletedProcess(argv, 1, "", "")
            raise
        status = status_document(self.last)
        if status is None:
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, json.dumps(status), "")


@contextlib.contextmanager
def _interruptible(job_id: str) -> Iterator[None]:
    """Turn SIGINT/SIGTERM into :class:`BatchClientInterrupted` while a job
    is staged and queued. The request is left with the service, as ``batch``
    leaves a launched job: the same command run again re-attaches to it."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def _handle(signum: int, _frame: Any) -> None:
        raise BatchClientInterrupted(
            f"client terminated by {signal.Signals(signum).name} while job "
            f"{job_id} was staged or queued; the request is left with the launch "
            "service: run the same command again to re-attach to it, or withdraw "
            f"it with `klt sim --cancel {job_id} --backend {BACKEND}`",
            job_id=job_id,
            signum=signum,
        )

    previous: dict[int, Any] = {}
    _signal_handlers_install(previous, _handle)
    try:
        yield
    finally:
        _signal_handlers_restore(previous)
