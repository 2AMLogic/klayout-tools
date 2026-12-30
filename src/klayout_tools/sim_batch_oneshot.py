"""Time bounds for the one-shot recovery commands ``klt sim --job-status`` and
``klt sim --cancel`` (issue #12243).

Both run when something has already gone wrong, with no poll loop behind them,
so each has one overall budget: every command it runs gets a timeout no longer
than what is left of it. Bulk transfers and polling keep their own, longer
budgets.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from typing import TYPE_CHECKING, Any

from . import _warn
from .sim_batch_contract import BatchError
from .sim_batch_transport import run_aws
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig

#: Overall budgets, below the documented bounds (40 s for a status read, 60 s
#: for a cancel) to leave room for process start and credential retry delays.
STATUS_BUDGET_S = 36.0
CANCEL_BUDGET_S = 55.0
#: Longest one ``status.json`` or ``job.json`` read may take.
CORE_READ_TIMEOUT_S = 15.0
#: Longest an optional follow-up read may take.
OPTIONAL_READ_TIMEOUT_S = 10.0
#: Longest the fleet's ``cancel`` verb may take; the rest of the cancel budget
#: is for the follow-up read.
CANCEL_COMMAND_TIMEOUT_S = 45.0

#: ``error.code`` when ``status.json`` could not be read: the state is unknown.
BATCH_STATUS_UNREADABLE_CODE = "batch_status_unreadable"
#: ``error.code`` when ``cancel`` was stopped before it answered: it may or may
#: not have been applied.
BATCH_CANCEL_UNCONFIRMED_CODE = "batch_cancel_unconfirmed"

#: How the fleet's ``cancel`` words a refusal that left the job as it was.
_CHANGED_NOTHING = ("nothing written", "nothing cancelled")

_AWS_ERROR_CODE = re.compile(r"An error occurred \(([A-Za-z0-9 ._-]+)\)")


class BoundedRunner:
    """A command runner whose timeouts fit in what is left of ``budget_s``.

    Once the budget is spent it raises ``TimeoutExpired`` without running
    anything. ``cut`` records that a command got no answer in time."""

    def __init__(self, run: CommandRunner, budget_s: float) -> None:
        self._run = run
        self._deadline = time.monotonic() + budget_s
        self.limit_s = CORE_READ_TIMEOUT_S
        self.cut = False

    def __call__(
        self, argv: list[str], timeout_s: float
    ) -> subprocess.CompletedProcess[str]:
        left = self._deadline - time.monotonic()
        if left <= 0:
            self.cut = True
            raise subprocess.TimeoutExpired(argv, 0.0)
        try:
            return self._run(argv, min(timeout_s, self.limit_s, left))
        except subprocess.TimeoutExpired:
            self.cut = True
            raise

    def optional(self) -> None:
        """Every later command is an optional follow-up read."""
        self.limit_s, self.cut = OPTIONAL_READ_TIMEOUT_S, False

    def warn_if_cut(self, job_id: str) -> None:
        if self.cut:
            _warn.warn(
                f"klt sim: warning: an optional read for batch job {job_id} did "
                "not answer in time; some status fields may be missing"
            )


def read_core_status(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> tuple[dict[str, Any] | None, str | None]:
    """One ``status.json`` read: ``(record, None)``, ``(None, None)`` when S3
    confirms there is no such object, or ``(None, why)`` when the read failed.
    A credential failure raises."""
    from . import sim_batch  # imports this module's callers at load time
    from .sim_batch_cancel import _status_object_missing

    uri = f"{sim_batch.job_uri(config, job_id)}/status.json"
    argv = sim_batch._aws_argv(config, "s3", "cp", uri, "-")
    try:
        result = run_aws(run, argv, CORE_READ_TIMEOUT_S, "aws s3 cp (status.json)")
    except subprocess.TimeoutExpired:
        return None, "the status.json read got no answer in time"
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"the status.json read could not run ({type(exc).__name__})"
    if result.returncode != 0:
        lines = (result.stderr or "").strip().splitlines()
        if any(_status_object_missing(line, uri) for line in lines):
            return None, None
        found = _AWS_ERROR_CODE.search(result.stderr or "")
        if found:
            cause = found[1]
        elif lines:
            cause = lines[-1].replace(config.bucket, "<bucket>")[:200]
        else:
            cause = "no error output"
        return None, f"the status.json read failed (exit {result.returncode}: {cause})"
    try:
        record = json.loads(result.stdout or "")
    except ValueError:
        return None, "status.json is not valid JSON"
    if not isinstance(record, dict):
        return None, "status.json is not a JSON object"
    return record, None


def read_status_and_head(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """``(status, job.json head)``; neither present is a not-found error.

    A failed ``status.json`` read is replayed once. If it fails again the state
    is unknown: an existing ``job.json`` does not show the job is pending."""
    from .sim_batch_async import BATCH_JOB_NOT_FOUND_CODE, _job_head

    status, why = read_core_status(config, job_id, run)
    if why is not None:
        status, why = read_core_status(config, job_id, run)
    if status is not None:
        return status, None
    try:
        head = _job_head(config, job_id, run)
    except BatchError:
        if why is None:
            raise
        submitted = "job.json could not be read either"
    else:
        if head is None:
            raise SimError(
                f"no batch job {job_id!r} under {config.bucket}/{config.jobs_prefix}/",
                code=BATCH_JOB_NOT_FOUND_CODE,
            )
        if why is None:
            return None, head
        submitted = "job.json exists, so the job was submitted"
    raise SimError(
        f"the state of batch job {job_id} is unknown: {why} ({submitted}). This "
        "does not show the job is pending or never started. Retry klt sim "
        f"--job-status {job_id}, or look for it with klt sim --list-jobs",
        code=BATCH_STATUS_UNREADABLE_CODE,
    )


def cancel_runner(run: CommandRunner) -> BoundedRunner:
    """The runner of one ``klt sim --cancel``, its follow-up reads included."""
    bounded = BoundedRunner(run, CANCEL_BUDGET_S)
    bounded.limit_s = CANCEL_COMMAND_TIMEOUT_S
    return bounded


def cancel_failure(
    config: BatchConfig, job_id: str, run: BoundedRunner, exc: BatchError
) -> SimError:
    """The error for a ``cancel`` that ended in neither an acknowledgement nor a
    "nothing to cancel" refusal. The cancel is never sent again."""
    check = f"check klt sim --job-status {job_id} and klt sim --list-jobs"
    if isinstance(exc.__cause__, OSError):
        return SimError(
            f"batch backend failed: {exc} (cancel of job {job_id}; nothing was sent)",
            code=exc.code,
        )
    if not isinstance(exc.__cause__, subprocess.TimeoutExpired):
        if any(said in str(exc) for said in _CHANGED_NOTHING):
            return SimError(f"batch backend failed: {exc}", code=exc.code)
        return SimError(
            f"batch backend failed: {exc} (cancel of job {job_id}). Unless that "
            "message says nothing was written, the cancel may have been partly "
            f"applied: {check}",
            code=exc.code,
        )
    run.optional()
    try:
        record, why = read_core_status(config, job_id, run)
    except BatchError:
        record, why = None, "status.json could not be read: no usable credentials"
    if record is not None:
        seen = f"status.json now reads state {str(record.get('state'))[:40]!r}"
    else:
        seen = why or "there is no status.json"
    return SimError(
        f"cancel of job {job_id} is unconfirmed: batch-fleet-provision.sh cancel "
        f"did not finish within {CANCEL_COMMAND_TIMEOUT_S:g}s and was stopped, so "
        f"it may or may not have been applied ({seen}). It was not retried, and "
        f"no instance is confirmed terminated: {check} before cancelling again",
        code=BATCH_CANCEL_UNCONFIRMED_CODE,
    )
