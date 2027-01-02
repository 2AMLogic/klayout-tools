"""Per-thread batch-job observer hook (issue #4971).

Split out of ``sim_batch`` (a file-size-ratchet monolith) so the hook adds no
lines to it. Dependency-free on purpose: ``sim_batch`` and ``sim_set`` both
import from here.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from typing import TYPE_CHECKING, Any

from ._broken_pipe import print_best_effort
from .sim_errors import ShardDispatchClosed, SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_checkpoint import _Checkpoint

#: What a fleet probe reports through ``on_state`` when the inventory lists an
#: instance for the job (``sim_batch_cancel.withdrawal_state``). It is never a
#: ``status.json`` state: it is evidence of allocation that a later harness
#: ``pending`` must not erase, even if the next inventory read omits the
#: instance.
INSTANCE_LISTED_STATE = "launched"


FleetKey = tuple[str, str, str, str | None]


def _fleet_key(config: BatchConfig) -> FleetKey:
    from .sim_batch_contract import FLEET_CONFIG_FILENAME

    # The script loads batch-fleet.env beside the path used to invoke it.
    script = config.provision_script
    env = os.path.join(os.path.dirname(script), FLEET_CONFIG_FILENAME)
    return (
        os.path.realpath(script),
        os.path.realpath(env),
        config.profile,
        config.region,
    )


@dataclass(frozen=True)
class AllocationRecord:
    confirm: Callable[[], None]
    confirm_after_run: Callable[[], None]


class FleetAllocations:
    """Positive instance sightings shared for the lifetime of one batch set."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[FleetKey, frozenset[str]] = {}
        self._waiting: dict[FleetKey, dict[str, list[Callable[[], None]]]] = {}

    def observe(self, config: BatchConfig, listed: set[str]) -> frozenset[str]:
        fleet = _fleet_key(config)
        with self._lock:
            seen = self._seen.get(fleet, frozenset())
            if listed.issubset(seen):
                return seen
            self._seen[fleet] = seen = seen.union(listed)
            waiting = self._waiting.get(fleet, {})
            for job in listed:
                for write in waiting.pop(job, ()):
                    write()
        return seen

    def sightings(self, config: BatchConfig) -> frozenset[str]:
        """Every job seen on this fleet, for the set's final snapshot (#12638).
        Lock-free, because ``observe`` can hold the lock while it writes records.
        It replaces a fleet's immutable set before those writes."""
        return self._seen.get(_fleet_key(config), frozenset())

    def when_listed(
        self, config: BatchConfig, job: str, write: Callable[[], None]
    ) -> None:
        """Deliver a sighting to a finished owner, whichever arrived first."""
        fleet = _fleet_key(config)
        with self._lock:
            if job not in self._seen.get(fleet, ()):
                self._waiting.setdefault(fleet, {}).setdefault(job, []).append(write)
                return
            write()


@dataclass
class RetryInputs:
    """Input identity of the attempt whose results a member may carry forward."""

    identity: object = None


@dataclass
class RetryCheckpoint:
    """Checkpoint opened by this batch-set member, shared across its attempts."""

    saved: tuple[str, _Checkpoint] | None = None


@dataclass(frozen=True)
class JobObserver:
    """Who to tell, and what to call the request, when a batch job id exists.
    ``--batch-set`` installs one per member so the set manifest records the id
    at submit time and progress lines name the request."""

    label: str | None
    on_job: Callable[[str], None] | None = None
    #: Called as ``on_state(job_id, state)`` on each observed state change
    #: (issue #5014: lets ``--batch-set`` summarise per-shard history).
    on_state: Callable[[str, str], None] | None = None
    on_failure: Callable[[str, dict[str, Any]], None] | None = None
    #: Called as ``on_awaiting_retry(job_id, awaiting)``: ``True`` when the
    #: fleet refused the job's launch for capacity and a capacity-retry pass
    #: can still re-launch it, ``False`` once it launched (issue #9725). A
    #: job in that state is waiting on the retry, not stalled.
    on_awaiting_retry: Callable[[str, bool], None] | None = None
    #: A successful launch may precede the first harness status write; the
    #: second argument records whether the provisioner confirmed allocation.
    on_launched: Callable[[str, bool], None] | None = None
    #: Time the set scheduler allows a submitted shard to stay pending.
    launch_budget_s: float | None = None
    #: Whether a still-pending job's poll should yield to a set-level retry.
    stall_retry_requested: Callable[[str], bool] | None = None
    #: Raises if the set closed this member while a shard was waiting to dispatch.
    admit_dispatch: Callable[[], None] | None = None
    publication: Callable[[str], contextlib.AbstractContextManager[None]] | None = None
    #: A resumed attach failed or stayed interrupted and will submit afresh.
    on_replaced_job: Callable[[str], None] | None = None
    #: A verified existing job is about to be attached, before polling status.
    on_attached: Callable[[str], None] | None = None
    #: Bind the job's durable record for inventory probes, including after polling.
    on_allocation_record: (
        Callable[[BatchConfig, str, AllocationRecord], None] | None
    ) = None
    #: Remember sightings and report whether any active member job has been listed.
    on_inventory: Callable[[BatchConfig, set[str]], bool] | None = None
    #: Whether the shared inventory has seen this specific job before attachment.
    was_listed: Callable[[BatchConfig, str], bool] | None = None
    #: Results from this member's previous attempt, available without re-reading S3.
    retry_report: dict[str, Any] | None = None
    #: Job IDs this member minted in earlier attempts, including unpublished shards.
    retry_jobs: frozenset[str] = frozenset()
    retry_checkpoint: RetryCheckpoint | None = None
    retired_job: Callable[[str], bool] | None = None
    retry_inputs: RetryInputs | None = None
    on_job_planned: Callable[[str], None] | None = None
    #: Keep the launch result separate from the job's last observed fleet state.
    on_launch_error: Callable[[str, str | None], None] | None = None
    #: Called as ``on_launch_timeout(job_id, None)`` before the reads that settle a
    #: timed-out paid launch, then with the job state they found, if any.
    on_launch_timeout: Callable[[str, str | None], None] | None = None
    #: Called as ``on_launch_queued(job_id, queued)`` around a wait at this
    #: process's launch gate (issue #11975).
    on_launch_queued: Callable[[str, bool], None] | None = None


_JOB_OBSERVER: contextvars.ContextVar[JobObserver | None] = contextvars.ContextVar(
    "klt_sim_batch_job_observer", default=None
)


@contextlib.contextmanager
def observe_batch_jobs(observer: JobObserver | None) -> Any:
    """Install ``observer`` for batch submissions made on this thread."""
    token = _JOB_OBSERVER.set(observer)
    try:
        yield
    finally:
        _JOB_OBSERVER.reset(token)


def current_job_observer() -> JobObserver | None:
    return _JOB_OBSERVER.get()


def admit_dispatch() -> None:
    """Check the owning member before starting a fleet write."""
    observer = current_job_observer()
    if observer is not None and observer.admit_dispatch is not None:
        observer.admit_dispatch()


_LAUNCH_CHECKS: contextvars.ContextVar[tuple[Callable[[], None], ...]] = (
    contextvars.ContextVar("klt_launch_checks", default=())
)


@contextlib.contextmanager
def guard_attached_launch(check: Callable[[], None]) -> Iterator[None]:
    """Keep all admission checks active through the subprocess slot wait."""
    token = _LAUNCH_CHECKS.set((*_LAUNCH_CHECKS.get(), check))
    try:
        yield
    finally:
        _LAUNCH_CHECKS.reset(token)


def admit_launch() -> None:
    admit_dispatch()
    for check in _LAUNCH_CHECKS.get():
        check()


def is_retired_job(job_id: str) -> bool:
    observer = current_job_observer()
    return bool(observer and observer.retired_job and observer.retired_job(job_id))


def planned_job_id(job_id: str) -> str:
    """Remember a newly minted ID before upload, without reporting a submission."""
    observer = current_job_observer()
    if observer is not None and observer.on_job_planned is not None:
        observer.on_job_planned(job_id)
    return job_id


def owns_retry_job(job_id: object) -> bool:
    """Whether this member minted the job ID before the current attempt."""
    observer = current_job_observer()
    return bool(
        observer is not None
        and isinstance(job_id, str)
        and job_id in observer.retry_jobs
    )


def capacity_retry_report() -> dict[str, Any] | None:
    observer = current_job_observer()
    return observer.retry_report if observer is not None else None


def check_capacity_retry_inputs(identify: Callable[[], object]) -> None:
    """Capture inputs on a fresh attempt, verify them before using a partial report."""
    observer = current_job_observer()
    if observer is None or observer.retry_inputs is None:
        return
    current = identify()
    if observer.retry_report is None:
        observer.retry_inputs.identity = current
    elif current != observer.retry_inputs.identity:
        raise SimError(
            "The request or its inputs changed since the partial result was collected. "
            "Submit a fresh run in a new output directory.",
            code="resume_fingerprint_mismatch",
        )


def retained_retry_units(report: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """Reuse the previous report's units except those reporting a capacity stall."""
    from .sim_batch_contract import (
        BATCH_CONCURRENCY_CAP_CODE,
        BATCH_NO_CAPACITY_CODE,
        BATCH_POLL_TIMEOUT_CODE,
    )

    retry_codes = {
        BATCH_CONCURRENCY_CAP_CODE,
        BATCH_NO_CAPACITY_CODE,
        BATCH_POLL_TIMEOUT_CODE,
    }
    return [
        unit
        for unit in report.get(key, ())
        if not any(
            diagnostic.get(field) in retry_codes
            for diagnostic in unit.get("diagnostics", ())
            for field in ("code", "cause_code")
        )
    ]


def ignore_phase(state: str) -> None:
    """The launch phase callback when there is no shard map."""


@contextlib.contextmanager
def launch_phase(on_phase: Callable[[str], None]) -> Iterator[None]:
    """Recheck admission after persisting the phase and undo a skipped launch."""
    admit_dispatch()
    on_phase("launching")
    try:
        admit_launch()
        yield
    except Exception as exc:
        # ``not_launched``: an interrupt beat the launcher's start (#11158).
        if isinstance(exc, ShardDispatchClosed) or getattr(exc, "not_launched", False):
            on_phase("launch_skipped")
        raise


def report_progress(
    job_id: str, state: str, observer: JobObserver | None = None
) -> None:
    """One per-job progress line on stderr (stdout carries the JSON report).
    In set mode the request is named: ``batch job <id> (<request>): state``."""
    label = f" ({observer.label})" if observer is not None and observer.label else ""
    print_best_effort(f"klt sim: batch job {job_id}{label}: {state}")


@contextlib.contextmanager
def publication(job_id: str) -> Iterator[None]:
    """Reserve a recovery ID while job.json is in flight, through registration."""
    observer = current_job_observer()
    reservation = observer.publication if observer is not None else None
    with reservation(job_id) if reservation is not None else contextlib.nullcontext():
        yield
        notify_staged(job_id)


def notify_staged(job_id: str) -> None:
    """Register the job as soon as its upload succeeds, before attempting launch."""
    observer = current_job_observer()
    if observer is not None and observer.on_job is not None:
        observer.on_job(job_id)


def notify_attached(
    config: BatchConfig,
    job_id: str,
    receipt_path: str | None = None,
    *,
    allocated: bool = False,
    staged: bool = False,
) -> None:
    """Track a verified existing job before its first status read for stall retries.

    Restore confirmation from the shard map or matching receipt before the
    scheduler can observe the attachment as pending. A staged reservation
    that may still need a launch is tracked even with retries disabled."""
    observer = current_job_observer()
    if observer is None:
        return
    record = observer.on_job if staged else observer.on_attached
    if record is not None:
        from .sim_batch_receipt import receipt_confirms_allocation

        if observer.on_launched is not None and (
            allocated
            or (
                receipt_path is not None
                and receipt_confirms_allocation(receipt_path, job_id)
            )
        ):
            observer.on_launched(job_id, True)
        record(job_id)
        if observer.on_inventory is not None:
            observer.on_inventory(config, set())


def report_launch_error(job_id: str, code: str | None) -> None:
    """Forward the job's own launch error before the shard reports are merged."""
    observer = current_job_observer()
    if observer is not None and observer.on_launch_error is not None:
        observer.on_launch_error(job_id, code)


def report_launch_timeout(job_id: str, state: str | None = None) -> None:
    """Tell this thread's observer that the job may start despite its timeout, or
    the ``state`` the fleet then reported for it."""
    observer = current_job_observer()
    if observer is not None and observer.on_launch_timeout is not None:
        observer.on_launch_timeout(job_id, state)


def report_launch_queued(job_id: str, queued: bool) -> None:
    """Tell this thread's observer that a launcher command for ``job_id`` is
    queued at the launch gate, or no longer is."""
    observer = current_job_observer()
    if observer is not None and observer.on_launch_queued is not None:
        observer.on_launch_queued(job_id, queued)


def report_launched(job_id: str, allocated: bool) -> None:
    """Preserve a confirmed allocation through boot for the batch-set scheduler."""
    observer = current_job_observer()
    if observer is not None and observer.on_launched is not None:
        observer.on_launched(job_id, allocated)


def report_submitted(job_id: str) -> None:
    """Announce the staged job on stderr."""
    report_progress(job_id, "submitted", current_job_observer())


def report_replaced_job(job_id: str) -> None:
    """Preserve the old job as history when resume submits afresh."""
    observer = current_job_observer()
    if observer is not None and observer.on_replaced_job is not None:
        observer.on_replaced_job(job_id)


def retry_observer(retries: int) -> JobObserver | None:
    """This thread's observer, for a sharded run making ``retries``
    capacity-retry passes (issue #9725). Only such a run has a retry to
    await, so a run with none drops ``on_awaiting_retry`` and a refused shard
    stays an ordinary pending job, as before ``capacity_retries`` defaulted on."""
    observer = current_job_observer()
    if retries > 0 or observer is None or observer.on_awaiting_retry is None:
        return observer
    return replace(observer, on_awaiting_retry=None)


def report_awaiting_retry(job_id: str, awaiting: bool) -> None:
    """Tell this thread's observer whether ``job_id`` awaits a capacity retry."""
    observer = current_job_observer()
    if observer is not None and observer.on_awaiting_retry is not None:
        observer.on_awaiting_retry(job_id, awaiting)


def report_failure(job_id: str, error: dict[str, Any] | None) -> None:
    """Forward the runner's structured error to the batch set."""
    observer = current_job_observer()
    if error is not None and observer is not None and observer.on_failure is not None:
        observer.on_failure(job_id, error)


def observed_state_hook(job_id: str) -> Callable[[str], None] | None:
    """Forward states for polls without a caller-supplied progress hook."""
    observer = current_job_observer()
    if observer is None or observer.on_state is None:
        return None
    return partial(observer.on_state, job_id)


def state_hook(
    job_id: str, on_state: Callable[[str], None] | None = None
) -> Callable[[str], None]:
    """``on_state`` callback for the poller, bound to this thread's observer:
    calls ``on_state(state)`` first when given (issue #8518: a fleet run
    stamps ``interrupted_at`` into its shard map), then this thread's
    observer and progress line."""
    progress = _progress_hook(job_id)
    if on_state is None:
        return progress

    def _hook(state: str) -> None:
        on_state(state)
        progress(state)

    return _hook


def _progress_hook(job_id: str) -> Callable[[str], None]:
    observer = current_job_observer()

    def _hook(state: str) -> None:
        if observer is not None and observer.on_state is not None:
            observer.on_state(job_id, state)
        report_progress(job_id, state, observer)

    return _hook
