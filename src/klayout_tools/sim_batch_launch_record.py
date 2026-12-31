"""The submit receipt of an unsharded batch job, kept from before its paid
launch (issue #10567), and what ``--resume`` does with one whose launch has no
recorded outcome.

The receipt is how ``--resume`` finds a job instead of paying for another, so
it names the job before the launch command runs, and a launch that cannot be
recorded is refused. A sharded run keeps that record in ``batch-shards.json``
instead; its per-shard receipts are still written after the launch. A shard
row left ``launching`` with a known outcome follows the same rule
(:mod:`klayout_tools.sim_batch_never_launched`, issue #11574); one whose paid
launch timed out is only ever confirmed, never launched
(:func:`confirmed_shard`).
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, TypeVar

from . import _warn, sim_batch_observer, sim_batch_receipt
from ._broken_pipe import print_diagnostic
from .sim_batch_contract import (
    _ATTACH_UNSTARTED_GRACE_S,
    _BATCH_AWS_TIMEOUT_S,
    BATCH_WAITING_STATES,
    DEFAULT_POLL_INTERVAL_S,
    BatchError,
)
from .sim_batch_earlier_receipt import EarlierReceipt
from .sim_batch_oneshot import read_failure
from .sim_batch_refusal import (
    BatchLaunchUnknown,
    attach_through,
    unconfirmed_shard_way_out,
)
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

# Set before spending. A timeout or unreadable response leaves it set until
# the inventory or a worker state confirms the allocation.
OUTCOME_UNKNOWN = "launch_outcome_unknown"

# A queued job can publish pending and be cancelled without getting an instance.
ALLOCATION_STATES = (*BATCH_WAITING_STATES, "done", "failed", "timeout")

_T = TypeVar("_T")


def _utc_now() -> datetime:
    return datetime.now(UTC)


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


def _age_s(receipt: dict[str, Any], field: str) -> float:
    """Seconds since the time in ``field``; ``0`` (just now, the cautious
    reading) when the receipt does not hold a usable one."""
    try:
        stamp = datetime.fromisoformat(receipt[field])
        return max(0.0, (_utc_now() - stamp).total_seconds())
    except (KeyError, TypeError, ValueError):
        return 0.0


def status_published(config: BatchConfig, job_id: str, run: CommandRunner) -> bool:
    """Whether ``job_id`` has a ``status.json``, even if it is still queued.
    Raises like :func:`published_status`."""
    return published_status(config, job_id, run) is not None


def published_status(
    config: BatchConfig, job_id: str, run: CommandRunner
) -> dict[str, Any] | None:
    """``job_id``'s ``status.json``; ``{}`` when the object holds no record.

    ``None`` only when the bucket says the object is missing. Any other failed
    read says nothing about the launch and raises the :class:`BatchError` to
    stop with, unless something else settles it."""
    from . import sim_batch
    from .sim_batch_cancel import _status_object_confirmed_missing

    uri = f"{sim_batch.job_uri(config, job_id)}/status.json"
    argv = sim_batch._aws_argv(config, "s3", "cp", uri, "-")
    label = "aws s3 cp (status.json)"
    code: str | None = STATUS_UNREADABLE_CODE
    cause: Exception | None = None
    try:
        result = run_aws(run, argv, _BATCH_AWS_TIMEOUT_S, label)
    except BatchCredentialError as exc:
        cause, code, reason = exc, exc.code, str(exc)
    except subprocess.TimeoutExpired as exc:
        cause, reason = exc, f"{label} got no answer in time"
    except (OSError, UnicodeError) as exc:
        cause, reason = exc, f"{label} could not run ({type(exc).__name__})"
    else:
        if result.returncode == 0:
            try:
                record = json.loads(result.stdout or "")
            except ValueError:
                return {}
            return record if isinstance(record, dict) else {}
        detail = (result.stderr or "").strip()
        if _status_object_confirmed_missing(detail, uri):
            return None
        reason = f"{label} {read_failure(result)}"  # never the provider's text
    raise BatchError(
        f"cannot tell whether batch job {job_id} was launched, so it was not "
        f"launched again: {reason}",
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


def _probe_launch(
    config: BatchConfig, job_id: str, run: CommandRunner, *, require_allocation: bool
) -> tuple[bool | None, BatchError | None]:
    sim_batch_observer.admit_dispatch()
    # An instance that leaves the inventory between reads has published its status.
    listed = instance_listed(config, job_id, run)
    try:
        if listed:
            return True, None
        status = published_status(config, job_id, run)
        if status is not None and (
            not require_allocation or status.get("state") in ALLOCATION_STATES
        ):
            return True, None
    except BatchError as exc:
        return listed, exc
    return listed, None


def launch_seen(config: BatchConfig, job_id: str, run: CommandRunner) -> bool:
    """One look for a listed instance or a state that requires one."""
    return _probe_launch(config, job_id, run, require_allocation=True)[0] is True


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
    way_out: str | None = None,
) -> None:
    """Wait for evidence of an uncertain paid launch without authorizing a retry.
    ``way_out`` is appended to the refusal for a caller whose error is
    reported as is, with no command built from the request."""
    remaining_s = grace_s = min(_ATTACH_UNSTARTED_GRACE_S, config.poll_timeout_s)
    while True:
        confirmed, unreadable = _probe_launch(
            config, job_id, run, require_allocation=True
        )
        if confirmed:
            return
        if remaining_s <= 0:
            raise BatchLaunchUnknown(
                job_id,
                "The recorded paid launch is still unconfirmed",
                recovery_hint=way_out,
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
            config,
            str(entry["job_id"]),
            sim_batch._run_subprocess,
            sleep,
            way_out=unconfirmed_shard_way_out(str(entry["job_id"])),
        )
    manifest.mark(index, "launched")
    return {**entry, "state": "launched"}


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
