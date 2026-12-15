"""Launching the shards of a split deck-list run, and what each phase tells
the shard map and stderr (issue #9904).

:class:`SplitLaunchWatch` carries the upload and the launch of one shard's
job beside one :class:`sim_batch._CapacityWatch` for the whole run, fed the
way a sharded corner run feeds its own: every shard's launch phase, each
capacity refusal a shard waits out -- naming the shard, its job and the
capacity-wait budget it draws on -- and every refusal that ends with the
shard still unlaunched. Stderr only; stdout carries the JSON envelope.
Shared by the blocking run (:mod:`sim_decks_split`) and ``--submit-only``
(:mod:`sim_decks_split_submit`).

A shard a refusal leaves unlaunched stays ``submitted`` in the shard map.
:data:`UNLAUNCHED_REMEDY` names how it is started: ``--attach`` launches
nothing, so the request is re-run with ``--submit-only``, which reuses the
map and the job id.
"""

from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from . import sim_batch, sim_batch_observer, sim_batch_shards, sim_batch_transport
from ._digest import sha256_file_required
from .sim_batch_cancel import terminal_or_cancelled
from .sim_batch_contract import CANCELLED_STATE
from .sim_batch_transport import PENDING_STATE
from .sim_errors import SimError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from .sim_batch import BatchConfig, BatchJobSpec, _ShardManifest

#: How a shard the map records as ``submitted`` (uploaded, never launched) is
#: started: ``--attach`` launches nothing.
UNLAUNCHED_REMEDY = (
    "re-run --submit-only with the same request and -o to launch it under the "
    "same job id, then --attach again"
)
INPUT_CHANGED_CODE = "batch_deck_inputs_changed"
#: A launch command ran and the map never recorded how it ended.
LAUNCH_UNKNOWN_CODE = "batch_launch_outcome_unknown"
STATUS_UNKNOWN_CODE = "batch_shard_status_unknown"
UNKNOWN_STATE = "unknown"
#: These fleet states prove a worker ran. A queue entry can be cancelled before launch.
WORKER_STATES = frozenset(
    sim_batch.BATCH_WAITING_STATES + sim_batch.BATCH_TERMINAL_STATES
) - {CANCELLED_STATE}
_KNOWN_STATES = WORKER_STATES | {PENDING_STATE, CANCELLED_STATE}
#: These fleet states prove a worker ran the job to its end.
ENDED_STATES = WORKER_STATES.intersection(sim_batch.BATCH_TERMINAL_STATES)


def read_shard_state(
    config: BatchConfig, job_id: str, *, missing_as_pending: bool = True
) -> str:
    """Read worker status for recovery. An unreadable object is inconclusive."""
    status = sim_batch._read_status(
        config, job_id, sim_batch._run_subprocess, missing_as_pending=missing_as_pending
    )
    state = (status or {}).get("state")
    return state if isinstance(state, str) and state in _KNOWN_STATES else UNKNOWN_STATE


def status_unknown_error(
    job_id: str, *, after_upload: BaseException | None = None
) -> sim_batch.BatchError:
    cause = "" if after_upload is None else f" after its upload failed ({after_upload})"
    return sim_batch.BatchError(
        f"could not determine fleet status for {job_id}{cause}; "
        "retry once status is readable",
        code=STATUS_UNKNOWN_CODE,
    )


def reported_fleet_state(report: dict[str, Any]) -> str | None:
    """The fleet state a collected deck report names for its job: the state
    the job ended in or, for a poll that ran out, the last one the poll read
    (``None`` when it never read one)."""
    remote = (report.get("environment") or {}).get("remote") or {}
    state = remote.get("state")
    return state if isinstance(state, str) else None


@dataclass(frozen=True)
class _VerifiedInput(sim_batch.BatchJobInput):
    sha256: str = field(kw_only=True)

    def materialize(self, inputs_root: str) -> None:
        super().materialize(inputs_root)
        if sha256_file_required(os.path.join(inputs_root, self.name)) != self.sha256:
            raise SimError(
                f"staged input {self.label} changed before upload",
                code=INPUT_CHANGED_CODE,
            )


def pin_staged_inputs(
    spec: BatchJobSpec, worker: dict[str, Any], digests: dict[str, str]
) -> tuple[BatchJobSpec, str]:
    """Hash the staged file bytes and the worker's mapping of files to decks."""
    inputs = []
    files = {}
    for item in spec.inputs:
        if item.local_path is not None:
            path = os.path.realpath(item.local_path)
            if path not in digests:
                try:
                    digests[path] = sha256_file_required(path)
                except OSError as exc:
                    raise SimError(
                        f"could not hash staged input {item.label}: {exc}",
                        code=INPUT_CHANGED_CODE,
                    ) from exc
            files[item.name] = digests[path]
            item = _VerifiedInput(
                item.name, item.label, local_path=path, sha256=digests[path]
            )
        inputs.append(item)
    return replace(spec, inputs=tuple(inputs)), sim_batch_shards._canonical_sha256(
        [worker, files]
    )


def job_may_still_run(phases: Sequence[str], polled: Sequence[str]) -> bool:
    """Whether a shard whose run ended in an error can still have a worker.

    ``phases`` are the launch phases the shard map was told, ``polled`` the
    fleet states the collection poll read. A launch command that ended without
    saying whether a worker started may have started one. A launch the fleet
    accepted, or a worker already on the job, keeps its worker until the fleet
    shows the job in a terminal state: a poll that raised on a status it could
    not classify, such as an explicit ``pending``, proves nothing about it.
    """
    if phases[-1:] == ["launching"]:
        return True
    return phases[-1:] == ["launched"] and not any(
        state in sim_batch.BATCH_TERMINAL_STATES for state in polled
    )


class LaunchSlots:
    """The ``max_concurrent_jobs`` launch slots of one blocking split run.

    A shard holds a slot from its upload until its job is collected or its
    failure is certain. A shard whose status could not be read, whose
    launch command ended without saying whether a worker started, or whose
    accepted launch the fleet has not shown ending, keeps its slot
    (``leave(keep=True)``): the fleet may count that job against the cap.
    ``enter`` waits for a slot a running shard can still free, and returns
    ``False`` once none can be freed -- the shards left over are deferred,
    each under the job id its map entry already holds.
    """

    def __init__(self, cap: int) -> None:
        self._free = cap
        self._running = 0
        self._changed = threading.Condition()

    def enter(self) -> bool:
        with self._changed:
            while self._free == 0 and self._running:
                self._changed.wait()
            if self._free == 0:
                return False
            self._free -= 1
            self._running += 1
            return True

    def leave(self, *, keep: bool) -> None:
        with self._changed:
            self._running -= 1
            self._free += 0 if keep else 1
            self._changed.notify_all()


def note_unlaunched_shard(index: int, job_id: str, state: str) -> None:
    """Tell a plain attach which shard needs a renewed submission."""
    phase = (
        "was submitted but never launched"
        if state == "submitted"
        else "is pending launch"
    )
    print(
        f"klt sim: notice: shard {index} ({job_id}) {phase}; {UNLAUNCHED_REMEDY}",
        file=sys.stderr,
    )


class SplitLaunchWatch:
    """One shard's S3 writes and the capacity-wait view of the whole run:
    what each phase tells the shard map and the launch-progress lines."""

    def __init__(self, total: int) -> None:
        self.watch = sim_batch._CapacityWatch(total)

    def submit(
        self,
        config: BatchConfig,
        job_id: str,
        spec: BatchJobSpec,
        *,
        manifest: _ShardManifest,
        index: int,
    ) -> str | None:
        """Upload shard ``index``'s job and record it ``submitted``. An
        upload that raised can still have taken effect; see
        :meth:`_upload_took_effect`. Returns the fleet state that showed it
        had (``None`` after an upload that did not raise), for the shard's
        :meth:`launch` to act on instead of a later read."""
        seen = None
        try:
            with sim_batch_transport.scope_sharded_metadata_env():
                sim_batch.submit_job(config, job_id, spec)
        except sim_batch.BatchError as exc:
            seen = self._upload_took_effect(config, job_id, index, exc)
            if seen is None:
                raise
        manifest.mark(index, "submitted")
        return seen

    def _upload_took_effect(
        self, config: BatchConfig, job_id: str, index: int, error: sim_batch.BatchError
    ) -> str | None:
        """The fleet state that shows a job whose upload raised is there.

        The acknowledgement may be all that was lost, so the shard's recorded
        job id is read before the shard gives up its ``max_concurrent_jobs``
        slot. A worker on the job, or a cancellation, means the upload took
        effect: the state is returned, and the shard's launch step acts on
        it -- records it and sends no command -- instead of reading a status
        object that may be gone by then. A status that cannot be read raises
        ``batch_shard_status_unknown`` -- the job may be running, so the slot
        stays reserved and nothing is launched. A job the fleet shows nothing
        of failed for certain: ``None``, and the caller raises the upload's
        own error.
        """
        state = read_shard_state(config, job_id)
        if state == UNKNOWN_STATE:
            raise status_unknown_error(job_id, after_upload=error) from error
        if state not in WORKER_STATES and state != CANCELLED_STATE:
            return None
        print(
            f"klt sim: notice: shard {index} ({job_id}): the upload reported an "
            f"error ({error}) but the fleet already shows the job {state}; "
            "not uploading it again",
            file=sys.stderr,
        )
        return state

    def phase(
        self,
        manifest: _ShardManifest,
        index: int,
        job_id: str,
        record_state: Callable[[str], None] | None = None,
    ) -> Callable[[str], None]:
        """``launch_job``'s ``on_phase`` for shard ``index``: the shard map's
        state and the launch-progress view's."""

        def _on_phase(state: str) -> None:
            manifest.mark(index, state)
            if record_state is not None:
                record_state(state)
            self.watch.phase(index, state, job_id)
            if state == "launched":
                self.watch.launched(index)

        return _on_phase

    def launch_kwargs(
        self, index: int, job_id: str, config: BatchConfig
    ) -> dict[str, Any]:
        """``launch_job`` keyword arguments: the refusal heartbeat, at the
        watch's cadence, naming the shard and the budget it waits on."""
        return {
            "on_refusal": lambda exc, _attempt: self.watch.refused(
                index, exc, job_id=job_id, capacity_wait_s=config.capacity_wait_s
            )
        }

    def launch(
        self,
        config: BatchConfig,
        job_id: str,
        *,
        manifest: _ShardManifest,
        index: int,
        record_state: Callable[[str], None] | None = None,
        known_state: str | None = None,
    ) -> str:
        """Launch shard ``index``'s submitted job and record it ``launched``.
        Return the observed state, which is pending when a launch was sent. Refusals
        leave the shard submitted for a re-run of ``--submit-only``.

        ``known_state`` is a worker state or a cancellation :meth:`submit`
        already saw on the job. It stands for the status read: that object
        can be gone by the time it would be read again, which reads as
        pending and would launch a job the fleet has run or cancelled."""
        on_phase = self.phase(manifest, index, job_id, record_state)
        observed = PENDING_STATE

        def should_launch() -> bool:
            nonlocal observed
            observed = known_state or read_shard_state(config, job_id)
            if observed == CANCELLED_STATE:
                on_phase(CANCELLED_STATE)
                terminal_or_cancelled(job_id, {"state": observed})
            if observed == UNKNOWN_STATE:
                self.watch.phase(index, UNKNOWN_STATE)
                raise status_unknown_error(job_id)
            return observed == PENDING_STATE

        try:
            with sim_batch_transport.scope_sharded_metadata_env():
                sim_batch.launch_job(
                    config,
                    job_id,
                    on_phase=on_phase,
                    should_launch=should_launch,
                    **self.launch_kwargs(index, job_id, config),
                )
            on_phase("launched")
            return observed
        except sim_batch.BatchError as exc:
            sim_batch_observer.report_awaiting_retry(job_id, False)
            if exc.code in sim_batch_transport._RETRYABLE_LAUNCH_CODES:
                self.watch.launch_abandoned(index, job_id, exc, config)
            raise

    def finished(self, index: int, *, collected: bool = True) -> None:
        """The shard reached the end of what this run does with it. A run
        that collects nothing (``--submit-only``) passes ``collected=False``
        so a launched shard keeps reading launched."""
        self.watch.finished(index, collected=collected)

    def close(self, manifest: _ShardManifest) -> None:
        """The end-of-run lines: the launch summary with the shards that
        never launched counted on their own, and how to launch them."""
        self.watch.summary()
        warn_unlaunched(manifest)


def warn_unlaunched(manifest: _ShardManifest) -> None:
    """Report submitted shards whose launch remains unconfirmed."""
    count = manifest.unlaunched()
    if not count:
        return
    print(
        f"klt sim: {count} deck shard(s) remain submitted without a confirmed launch; "
        "re-run the same request with --submit-only and the same -o to check "
        "their status and launch pending jobs under the same job ids, then "
        "--attach the shard map "
        f"(shard map: {manifest.path})",
        file=sys.stderr,
    )
