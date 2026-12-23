"""The submit receipt of an unsharded batch job, kept from before its paid
launch (issue #10567), and what ``--resume`` does with one whose launch has no
recorded outcome.

The receipt is how ``--resume`` finds a job instead of paying for another, so
it names the job before the launch command runs, and a launch that cannot be
recorded is refused. A sharded run keeps that record in ``batch-shards.json``
instead; its per-shard receipts are still written after the launch.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, TypeVar

from . import _warn, sim_batch_observer, sim_batch_receipt
from .sim_batch_contract import (
    _BATCH_PROVISION_SLACK_S,
    _LAUNCHING_UNSTARTED_LIMIT_S,
    DEFAULT_POLL_INTERVAL_S,
    BatchError,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .sim_batch import BatchConfig

#: ``error.code`` of a launch refused because its receipt cannot be written.
RECEIPT_UNWRITABLE_CODE = "batch_receipt_unwritable"

#: Receipt ``state`` from before the launch command until its outcome is known.
LAUNCHING_STATE = "launching"

_T = TypeVar("_T")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class LaunchRecord:
    """One job's receipt through its launch, driven by the phases
    :func:`~klayout_tools.sim_batch.launch_job` reports.

    With ``before_launch``, ``launching`` puts the receipt on disk before each
    paid command and raises :data:`RECEIPT_UNWRITABLE_CODE` when it cannot. A
    launch the fleet refused, or that was never issued, puts back whatever
    receipt was there. Any other failure leaving :meth:`run` keeps the record:
    the fleet may have taken that launch. Only the write before the launch can
    stop a run; later ones are warnings."""

    def __init__(
        self,
        path: str,
        receipt: dict[str, Any],
        notify: Callable[[str], None],
        *,
        before_launch: bool,
    ) -> None:
        self.receipt = receipt
        #: A paid launch was asked for and none has succeeded yet.
        self.unlaunched = False
        self._path = path
        self._notify = notify
        self._before_launch = before_launch
        self._replaced = (
            sim_batch_receipt._read_receipt_file(path) if before_launch else None
        )
        self._recorded = False
        self._allocated = False

    def run(self, launch: Callable[..., _T]) -> _T:
        """``launch(on_phase=...)``, with its phases recorded."""
        try:
            return launch(on_phase=self._on_phase)
        except BaseException as exc:
            if isinstance(exc.__cause__, OSError):  # the command never started
                self._withdraw()
            if self._recorded:
                ended = _utc_now().isoformat()
                self._update({**self.receipt, "launch_ended_at": ended})
            raise

    def _on_phase(self, phase: str) -> None:
        if phase == "launching":
            self.unlaunched = True
            if self._before_launch:
                self._record()
        self._notify(phase)
        if phase == "allocated":
            self._allocated = True
        elif phase in ("launch_refused", "launch_skipped"):
            self._withdraw()
        elif phase == "launched" and self.unlaunched:
            self.launched()

    def launched(self) -> dict[str, Any]:
        """Record that the launch succeeded; return the receipt written."""
        # An inventory read may have confirmed the instance in the meantime.
        allocated = self._allocated or sim_batch_receipt.receipt_confirms_allocation(
            self._path, self.receipt["job_id"]
        )
        self.receipt = {
            **self.receipt,
            "state": None,
            "launched_at": _utc_now().isoformat(),
            **({"allocation_confirmed": True} if allocated else {}),
        }
        self.unlaunched = self._recorded = False
        self._update(self.receipt)
        return self.receipt

    def _record(self) -> None:
        from .sim_batch_shard_map import _publish_batch_json

        self.receipt = {
            **self.receipt,
            "state": LAUNCHING_STATE,
            "launch_started_at": _utc_now().isoformat(),
        }
        try:
            _publish_batch_json(self._path, self.receipt)
        except OSError as exc:
            raise BatchError(
                f"batch job {self.receipt['job_id']} was not launched: its receipt "
                f"{self._path} cannot be written ({exc}), and without one a later "
                "--resume would launch a second job for the same corners. Make the "
                "artifacts directory writable, with free space, and run again",
                code=RECEIPT_UNWRITABLE_CODE,
            ) from exc
        self._recorded = True

    def _withdraw(self) -> None:
        if not self._recorded:
            return
        self._recorded = False
        if self._replaced is not None:
            self._update(self._replaced)
            return
        try:
            os.unlink(self._path)
        except OSError as exc:
            self._recorded = True
            with contextlib.suppress(OSError):
                _warn.warn(
                    "klt sim: warning: could not remove batch receipt "
                    f"{self._path}: {exc}"
                )

    def _update(self, document: dict[str, Any]) -> None:
        from . import sim_batch

        # The warning can fail too, when stderr is a log on the same full disk.
        with contextlib.suppress(OSError):
            sim_batch._write_batch_receipt(self._path, document)


def _age_s(receipt: dict[str, Any], field: str) -> float:
    """Seconds since the time in ``field``; ``0`` (just now, the cautious
    reading) when the receipt does not hold a usable one."""
    try:
        stamp = datetime.fromisoformat(receipt[field])
        return max(0.0, (_utc_now() - stamp).total_seconds())
    except (KeyError, TypeError, ValueError):
        return 0.0


def never_launched(config: BatchConfig, job: sim_batch_receipt.ResumableJob) -> bool:
    """Whether ``job`` has a receipt still in ``launching`` and never got an
    instance, so that launching it now pays for it once.

    A published status or an instance in the fleet's inventory says it did.
    Neither being there says it did not, once a launch can no longer land:

    - ``launch_ended_at`` is recorded: one poll interval after it, since a new
      instance takes a moment to be listed.
    - It is not: the client was killed, which its launch command can outlive.
      :data:`_LAUNCHING_UNSTARTED_LIMIT_S` after the command started.
    - The inventory or the status cannot be read: only age is left.
      :data:`_BATCH_PROVISION_SLACK_S` after the start, when every batch path
      takes a job with no status for one that never started.

    Until then this waits, looking again every poll interval."""
    from . import sim_batch
    from .sim_batch_async import PENDING_STATE
    from .sim_batch_cancel import withdrawal_state

    job_id, _, receipt = job
    if receipt.get("state") != LAUNCHING_STATE:
        return False
    if receipt.get("allocation_confirmed") is True:
        return False
    started_s = _age_s(receipt, "launch_started_at")
    landed_by_s = _LAUNCHING_UNSTARTED_LIMIT_S
    if "launch_ended_at" in receipt:
        ran_s = started_s - _age_s(receipt, "launch_ended_at")
        landed_by_s = ran_s + DEFAULT_POLL_INTERVAL_S
    announced = False
    while True:
        sim_batch_observer.admit_dispatch()
        state = withdrawal_state(config, job_id, sim_batch._run_subprocess)
        if state not in (None, PENDING_STATE):
            return False
        limit_s = _BATCH_PROVISION_SLACK_S if state is None else landed_by_s
        remaining_s = limit_s - started_s
        if remaining_s <= 0:
            return True
        if not announced:
            print(
                f"klt sim: batch job {job_id} may still be starting: its launch "
                f"began {started_s:.0f}s ago and has no recorded outcome; waiting "
                f"up to {remaining_s:.0f}s for it before launching it again",
                file=sys.stderr,
            )
            announced = True
        # Count the time slept rather than re-reading the clock, so a clock
        # that is stepped back cannot prolong the wait.
        pause_s = min(DEFAULT_POLL_INTERVAL_S, remaining_s)
        time.sleep(pause_s)
        started_s += pause_s


def relaunch(
    path: str, job: sim_batch_receipt.ResumableJob, attach: Callable[..., _T]
) -> _T | None:
    """Launch and collect a recorded job that never got an instance.
    ``attach(on_phase=...)`` re-attaches to it, launching it first.

    The job is then a fresh one: whatever happens to it is reported, not
    answered by submitting a replacement. ``None`` (submit afresh) only when
    the bucket no longer has it, which is found out before the launch."""
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE

    receipt = {k: v for k, v in job.receipt.items() if k != "launch_ended_at"}
    record = LaunchRecord(
        path, receipt, sim_batch_observer.ignore_phase, before_launch=True
    )
    try:
        return record.run(attach)
    except BatchError as exc:
        if exc.code != BATCH_UNKNOWN_JOB_CODE:
            raise
    print(
        f"klt sim: notice: batch job {job.job_id} is gone and was never launched; "
        "submitting the request again",
        file=sys.stderr,
    )
    return None
