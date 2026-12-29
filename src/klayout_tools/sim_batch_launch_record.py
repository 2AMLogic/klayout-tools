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
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, TypeVar

from . import _warn, sim_batch_observer, sim_batch_receipt
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import (
    _ATTACH_UNSTARTED_GRACE_S,
    _BATCH_AWS_TIMEOUT_S,
    _BATCH_PROVISION_SLACK_S,
    _LAUNCHING_UNSTARTED_LIMIT_S,
    DEFAULT_POLL_INTERVAL_S,
    BatchError,
)
from .sim_batch_earlier_receipt import EarlierReceipt
from .sim_batch_refusal import BatchLaunchUnknown, attach_through
from .sim_batch_transport import BatchCredentialError, run_aws
from .sim_errors import SimError

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .remote_transport import CommandRunner
    from .sim_batch import BatchConfig, _ShardManifest

#: ``error.code`` of a launch refused because its receipt cannot be written.
RECEIPT_UNWRITABLE_CODE = "batch_receipt_unwritable"

#: ``error.code`` of a ``--resume`` that cannot tell whether its job was launched.
STATUS_UNREADABLE_CODE = "batch_job_status_unreadable"

#: Receipt ``state`` from before the launch command until its outcome is known.
LAUNCHING_STATE = "launching"

# Receipts and shard map rows set it before spending, so a failed update cannot
# make a timeout retryable. An outcome other than a timeout clears it.
OUTCOME_UNKNOWN = "launch_outcome_unknown"

#: Shard map row field: the request digests of the upload that made the job,
#: for the receipt of a later recovery launch (issue #11678).
RECEIPT_REQUEST_FIELD = "receipt_request"

_T = TypeVar("_T")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class LaunchRecord:
    """One job's receipt through its launch, driven by the phases
    :func:`~klayout_tools.sim_batch.launch_job` reports.

    With ``before_launch``, ``launching`` puts the receipt on disk before each
    paid command and raises :data:`RECEIPT_UNWRITABLE_CODE` when it cannot, or
    ``batch_receipt_unreadable`` rather than replace a receipt it cannot read. A
    launch the fleet refused, or that was never issued, puts back whatever
    receipt was there (:class:`~klayout_tools.sim_batch_earlier_receipt.\
EarlierReceipt`). Any other failure leaving :meth:`run` keeps the record:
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
        self._earlier = EarlierReceipt(path) if before_launch else None
        self._recorded = False
        self._allocated = False
        self._timed_out = False

    @classmethod
    def for_submit(
        cls,
        path: str,
        config: BatchConfig,
        job_id: str,
        identity: dict[str, Any],
        on_phase: Callable[[str], None] | None = None,
    ) -> LaunchRecord:
        """The receipt of a single-job ``--submit-only`` through its launch:
        the job's location and ``identity``, the fields the payload reports.

        Without a caller's ``on_phase`` hook (a corner request) the record
        names the job before the paid command itself and refuses a launch it
        cannot record (issue #10591), as the blocking path does. A deck
        list's hook keeps its own receipt and is told every phase (issue
        #10669); the record then only completes the receipt after the launch."""
        return cls(
            path,
            {
                "job_id": job_id,
                "jobs_prefix": config.jobs_prefix,
                "region": config.region,
                "profile": getattr(config, "profile", None),
                **identity,
                "state": None,
            },
            on_phase or sim_batch_observer.ignore_phase,
            before_launch=on_phase is None,
        )

    def run(self, launch: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        """``launch(*args, on_phase=..., **kwargs)``, with its phases recorded."""
        try:
            return launch(*args, on_phase=self._on_phase, **kwargs)
        except BaseException as exc:
            if isinstance(exc.__cause__, OSError):  # the command never started
                self._withdraw()
            # However a timed-out launch is left, even by Ctrl-C, it stays unknown.
            if self._recorded and not self._timed_out:
                ended = {**self.receipt, "launch_ended_at": _utc_now().isoformat()}
                ended.pop(OUTCOME_UNKNOWN, None)
                self._update(ended)
            raise

    def _on_phase(self, phase: str) -> None:
        if phase == "launching":
            self.unlaunched = True
            if self._before_launch:
                self._record()
        elif phase == "launch_unknown":
            self._timed_out = True
        self._notify(phase)
        if phase == "allocated":
            self._allocated = True
        elif phase in ("launch_refused", "launch_skipped"):
            self._withdraw()
        elif phase == "launched" and self.unlaunched:
            self.launched()

    def launched(self, allocated: bool = False) -> dict[str, Any]:
        """Record that the launch succeeded; return the receipt written.
        ``allocated`` is the provisioner's confirmation of an instance as the
        caller observed it, for a launch whose phases no record followed."""
        # An inventory read may have confirmed the instance in the meantime.
        allocated = (
            self._allocated
            or allocated
            or sim_batch_receipt.receipt_confirms_allocation(
                self._path, self.receipt["job_id"]
            )
        )
        self.receipt = {
            **self.receipt,
            "state": None,
            "launched_at": _utc_now().isoformat(),
            **({"allocation_confirmed": True} if allocated else {}),
        }
        self.receipt.pop(OUTCOME_UNKNOWN, None)
        self.unlaunched = self._recorded = False
        self._update(self.receipt)
        if self._earlier is not None:
            self._earlier.discard()  # this job's receipt supersedes it
        return self.receipt

    def _record(self) -> None:
        assert self._earlier is not None  # only a before_launch record writes
        self.receipt = {
            **self.receipt,
            "state": LAUNCHING_STATE,
            "launch_started_at": _utc_now().isoformat(),
            OUTCOME_UNKNOWN: True,
        }
        try:
            self._earlier.replace_with(self.receipt)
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
        assert self._earlier is not None
        self._recorded = False
        try:
            self._earlier.put_back()
        except OSError as exc:
            if self._earlier.found:
                # Left as an unknown outcome, the record launches nothing.
                problem = (
                    f"could not put back the earlier batch receipt: {exc}; it is "
                    f"kept in {self._earlier.copy_path}. Move it over "
                    f"{self._path} before --resume"
                )
            else:
                self._recorded = True
                problem = f"could not remove batch receipt {self._path}: {exc}"
            with contextlib.suppress(OSError):
                _warn.warn(f"klt sim: warning: {problem}")

    def _update(self, document: dict[str, Any]) -> None:
        from . import sim_batch

        sim_batch._write_batch_receipt(self._path, document)


def _write_batch_receipt(path: str, receipt: dict[str, Any]) -> bool:
    """Atomically (temp + rename) write the submit receipt. A failure to
    write is a stderr warning, never a failed sweep: the receipt is
    provenance, not part of the result. (It lived in :mod:`sim_batch`, which
    re-exports it, until that module's file-size ratchet had no room for the
    batch job ledger, issue #11686.)"""
    from . import sim_batch_shard_map

    try:
        sim_batch_shard_map._publish_batch_json(path, receipt)
    except OSError as exc:
        with contextlib.suppress(OSError):  # stderr may be on the same full disk
            _warn.warn(f"klt sim: warning: could not write batch receipt {path}: {exc}")
        return False
    return True


def record_launch(
    record: tuple[str, tuple[_ShardManifest, int] | None],
    receipt: dict[str, Any],
    allocated: bool,
) -> None:
    """Complete ``receipt`` in place with a recovery launch that started its
    job, and write it (issue #11678). ``receipt`` is built from this run's
    request, so what the submission recorded wins over it: the digests on the
    job's shard map row, or the receipt already on disk. The caller polls with
    this same document, so the completion write makes good a failed write here.
    """
    path, shard = record
    job_id = receipt["job_id"]
    if shard is not None:
        manifest, index = shard
        with manifest._lock:
            rows = {**manifest.prior, **manifest._entries}
        row = rows.get(str(index), {})
        if row.get("job_id") == job_id:
            receipt.update(row.get(RECEIPT_REQUEST_FIELD, {}))
    current = sim_batch_receipt._read_receipt_file(path)
    if current is not None and current.get("job_id") == job_id:
        receipt.update(current)
    launched = LaunchRecord(
        path, receipt, sim_batch_observer.ignore_phase, before_launch=False
    ).launched(allocated=allocated)
    receipt.clear()
    receipt.update(launched)


def _age_s(receipt: dict[str, Any], field: str) -> float:
    """Seconds since the time in ``field``; ``0`` (just now, the cautious
    reading) when the receipt does not hold a usable one."""
    try:
        stamp = datetime.fromisoformat(receipt[field])
        return max(0.0, (_utc_now() - stamp).total_seconds())
    except (KeyError, TypeError, ValueError):
        return 0.0


def status_published(config: BatchConfig, job_id: str, run: CommandRunner) -> bool:
    """Whether ``job_id`` has a ``status.json``, which only a launched job does.

    ``False`` only when the bucket says the object is missing. Any other failed
    read says nothing about the launch and raises the :class:`BatchError` to
    stop with, unless something else settles it."""
    from . import sim_batch
    from .sim_batch_cancel import _status_object_missing

    uri = f"{sim_batch.job_uri(config, job_id)}/status.json"
    argv = sim_batch._aws_argv(config, "s3", "cp", uri, "-")
    label = "aws s3 cp (status.json)"
    code: str | None = STATUS_UNREADABLE_CODE
    cause: Exception | None = None
    try:
        result = run_aws(run, argv, _BATCH_AWS_TIMEOUT_S, label)
    except BatchCredentialError as exc:
        cause, code, reason = exc, exc.code, str(exc)
    except (OSError, UnicodeError, subprocess.TimeoutExpired) as exc:
        cause, reason = exc, f"{label} failed: {exc}"
    else:
        if result.returncode == 0:
            return True
        detail = (result.stderr or "").strip()
        # The CLI may print warnings of its own before the error.
        if any(_status_object_missing(line, uri) for line in detail.splitlines()):
            return False
        reason = f"{label} failed (exit {result.returncode}): {detail}"
    raise BatchError(
        f"cannot tell whether batch job {job_id} was launched, so it was not "
        f"launched again: {reason.replace(config.bucket, '<bucket>')}",
        code=code,
        recovery_hint=(
            "Run again with --resume once its status can be read, or collect it "
            f"with `klt sim <request> --backend batch --attach {job_id}`"
        ),
    ) from cause


def listed_jobs(config: BatchConfig, run: CommandRunner) -> set[str | None] | None:
    """The job IDs the fleet's inventory lists an instance for, holding ``None``
    for an instance that does not say whose it is; ``None`` instead of a set when
    the inventory cannot be read."""
    from .sim_batch_fleet_status import read_fleet_inventory

    try:
        jobs = read_fleet_inventory(config, runner=run)["jobs"]
    except SimError:
        return None
    return {job["job_id"] for job in jobs}


def instance_listed(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> bool | None:
    """Whether the fleet's inventory lists an instance for ``job_id``; ``None``
    when it cannot be read, or lists an instance without saying whose it is."""
    listed = listed_jobs(config, run)
    if listed is None:
        return None
    if job_id in listed:
        return True
    return None if None in listed else False


def _landed_by_s(receipt: dict[str, Any], started_s: float) -> float:
    """How long after its start a launch can still produce a listed instance."""
    if "launch_ended_at" not in receipt:
        return _LAUNCHING_UNSTARTED_LIMIT_S
    ran_s = started_s - _age_s(receipt, "launch_ended_at")
    return ran_s + DEFAULT_POLL_INTERVAL_S


def _probe_launch(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> tuple[bool | None, BatchError | None]:
    sim_batch_observer.admit_dispatch()
    # An instance that leaves the inventory between reads has published its status.
    listed = instance_listed(config, job_id, run)
    try:
        if listed or status_published(config, job_id, run):
            return True, None
    except BatchError as exc:
        return listed, exc
    return listed, None


def launch_seen(config: BatchConfig, job_id: str, run: CommandRunner) -> bool:
    """One look for evidence of a launch: a listed instance or a status."""
    return _probe_launch(config, job_id, run)[0] is True


def unrecorded_launch(job_id: str, path: str) -> BatchError:
    """The refusal of a shard launch its map cannot record."""
    return BatchError(
        f"batch job {job_id} was not launched: the shard map {path} cannot be "
        "written, and without it a later --resume would launch a second job for "
        "the same corners. Make the artifacts directory writable, with free "
        "space, and run again",
        code=RECEIPT_UNWRITABLE_CODE,
    )


def wait_for_unknown_launch(
    config: BatchConfig,
    job_id: str,
    run: CommandRunner,
    sleep: Callable[[float], None] | None = None,
) -> None:
    """Wait for evidence of a timed-out paid launch without authorizing a retry."""
    remaining_s = grace_s = min(_ATTACH_UNSTARTED_GRACE_S, config.poll_timeout_s)
    while True:
        confirmed, unreadable = _probe_launch(config, job_id, run)
        if confirmed:
            return
        if remaining_s <= 0:
            raise BatchLaunchUnknown(
                job_id, "The recorded paid launch is still unconfirmed"
            ) from unreadable
        if remaining_s == grace_s:
            print_diagnostic(
                f"klt sim: waiting up to {grace_s:.0f}s to confirm launch "
                f"of batch job {job_id}"
            )
        pause_s = min(DEFAULT_POLL_INTERVAL_S, remaining_s)
        (sleep or time.sleep)(pause_s)
        remaining_s -= pause_s


def shard_launch_unconfirmed(entry: dict[str, Any]) -> bool:
    """Whether a shard map row records a paid launch that timed out and has no
    evidence yet. Such a job may still start, so nothing replaces it."""
    return entry.get("state") == "launching" and entry.get(OUTCOME_UNKNOWN) is True


def confirmed_shard(
    config: BatchConfig,
    manifest: _ShardManifest | None,
    index: int,
    entry: dict[str, Any],
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """``entry`` as a resume may re-attach to it. An unconfirmed launch is
    recorded ``launched`` once evidence confirms it, and otherwise raises
    :class:`BatchLaunchUnknown`, keeping the job ID. Nothing is launched."""
    if manifest is None or not shard_launch_unconfirmed(entry):
        return entry
    from . import sim_batch

    with attach_through(manifest.path):
        wait_for_unknown_launch(
            config, str(entry["job_id"]), sim_batch._run_subprocess, sleep
        )
    manifest.mark(index, "launched")
    return {**entry, "state": "launched"}


def never_launched(config: BatchConfig, job: sim_batch_receipt.ResumableJob) -> bool:
    """Whether ``job`` has a receipt still in ``launching`` and never got an
    instance, so that launching it now pays for it once.

    A published status or an instance in the fleet's inventory says it did.
    An unknown launch can still land. In that case this checks for evidence
    up to the attach startup grace, then raises without authorizing a launch.
    For other receipts, the following windows apply when the status is missing:

    - ``launch_ended_at`` is recorded: one poll interval after it, since a new
      instance takes a moment to be listed.
    - It is not: the client was killed, which its launch command can outlive.
      :data:`_LAUNCHING_UNSTARTED_LIMIT_S` after the command started.
    - The inventory cannot be read: only age is left.
      :data:`_BATCH_PROVISION_SLACK_S` after the start, when every batch path
      takes a job with no status for one that never started.

    Until then this waits, looking again every poll interval. Age decides
    nothing while the status cannot be read, since the job may be running or
    finished: that raises, after a second look at the least."""
    from . import sim_batch

    job_id, receipt = job.job_id, job.receipt
    confirmed = receipt.get("allocation_confirmed") is True
    if confirmed or receipt.get("state") != LAUNCHING_STATE:
        return False
    run = sim_batch._run_subprocess
    if receipt.get(OUTCOME_UNKNOWN) is True:
        wait_for_unknown_launch(config, job_id, run)
        return False
    started_s = _age_s(receipt, "launch_started_at")
    landed_by_s = _landed_by_s(receipt, started_s)
    unreadable_since_s: float | None = None
    announced = False
    while True:
        listed, unreadable = _probe_launch(config, job_id, run)
        if listed:
            return False
        if unreadable is None:
            unreadable_since_s = None
            limit_s = _BATCH_PROVISION_SLACK_S if listed is None else landed_by_s
        else:
            if unreadable_since_s is None:
                unreadable_since_s = started_s
            limit_s = max(landed_by_s, unreadable_since_s + DEFAULT_POLL_INTERVAL_S)
        remaining_s = limit_s - started_s
        if remaining_s <= 0:
            if unreadable is not None:
                raise unreadable
            return True
        if not announced:
            _announce_wait(job_id, started_s, remaining_s, unreadable)
            announced = True
        # Count the time slept rather than re-reading the clock, so a clock
        # that is stepped back cannot prolong the wait.
        pause_s = min(DEFAULT_POLL_INTERVAL_S, remaining_s)
        time.sleep(pause_s)
        started_s += pause_s


def _announce_wait(
    job_id: str, started_s: float, remaining_s: float, unreadable: BatchError | None
) -> None:
    if unreadable is None:
        line = (
            f"batch job {job_id} may still be starting: its launch began "
            f"{started_s:.0f}s ago and has no recorded outcome; waiting up to "
            f"{remaining_s:.0f}s for it before launching it again"
        )
    else:
        line = f"{unreadable.detail}; trying again for up to {remaining_s:.0f}s"
    print_diagnostic(f"klt sim: {line}")


def relaunch(
    path: str, job: sim_batch_receipt.ResumableJob, attach: Callable[..., _T]
) -> _T | None:
    """Launch and collect a recorded job that never got an instance.
    ``attach(on_phase=...)`` re-attaches to it, launching it first.

    The job is then a fresh one: whatever happens to it is reported, not
    answered by submitting a replacement. ``None`` (submit afresh) only when
    the bucket no longer has it, which is found out before the launch."""
    from .sim_batch import BATCH_UNKNOWN_JOB_CODE
    from .sim_batch_launch_seen import JobStillAtWork

    receipt = {k: v for k, v in job.receipt.items() if k != "launch_ended_at"}
    record = LaunchRecord(
        path, receipt, sim_batch_observer.ignore_phase, before_launch=True
    )
    try:
        return record.run(attach)
    except BatchError as exc:
        if isinstance(exc, JobStillAtWork) or exc.code != BATCH_UNKNOWN_JOB_CODE:
            raise
    print_diagnostic(
        f"klt sim: notice: batch job {job.job_id} is gone and was never launched; "
        "submitting the request again"
    )
    return None
