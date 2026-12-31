"""Whether a retained batch job is still waiting for its launch (issues #3896,
#11287); split out of :mod:`sim_batch_reattach` to keep it under its
file-size ceiling."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import sim_batch_launch_process as launch_process
from . import sim_batch_launch_record, sim_batch_observer, sim_batch_receipt
from .sim_batch_contract import (
    BATCH_TERMINAL_STATES,
    BATCH_WAITING_STATES,
    CANCELLED_STATE,
    BatchError,
)
from .sim_batch_launch_bounds import (
    LaunchBounds,
    admission_deadline,
    admission_runner,
    admitting,
)
from .sim_batch_launch_seen import CancelledUnlaunched, observed_state

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig, _ShardManifest


class AllocationIdentified(Exception):
    """An instance for the re-attached job was identified before a paid launch."""


def _attached_job_started(
    config: BatchConfig,
    job_id: str,
    run: remote_transport.CommandRunner,
    *,
    confirm_queued: bool,
    sharded: bool,
    on_entry: bool,
) -> bool | None:
    """Return None if a retained deck job's allocation remains uncertain.

    Raises :class:`CancelledUnlaunched` for a shard job found cancelled
    ``on_entry``, before this client tried to launch it (#11999). One cancelled
    later, during this run's own wait, is polled like any other and not
    submitted again."""
    from . import sim_batch_cancel

    if confirm_queued:
        # Workers can boot before status exists. Probe status on both sides
        # of the live inventory read, as for queued-only withdrawal.
        state = sim_batch_cancel.withdrawal_state(config, job_id, run)
        if state == sim_batch_cancel.PENDING_STATE:
            return False
        if state in (
            sim_batch_observer.INSTANCE_LISTED_STATE,
            *BATCH_WAITING_STATES,
            *BATCH_TERMINAL_STATES,
        ):
            return True
        return None
    if sharded:  # the shard map records that no launch was attempted
        # Only a confirmed missing object shows that: a failed read raises.
        status = sim_batch_launch_record.published_status(config, job_id, run)
        if (
            on_entry
            and observed_state(status) == CANCELLED_STATE
            and sim_batch_launch_record.instance_listed(config, job_id, run) is False
        ):
            if hook := sim_batch_observer.observed_state_hook(job_id):
                hook(CANCELLED_STATE)  # no poll will: a batch set sees it ended
            raise CancelledUnlaunched(job_id)
        return status is not None
    return sim_batch_launch_record.status_published(config, job_id, run)


class UnlaunchedJob:
    """Launch admission for one retained job. The fleet is probed on entry and
    again before a later launch command, because a backoff or a wait at the
    launch gate outdates the previous answer."""

    def __init__(
        self,
        config: BatchConfig,
        job_id: str,
        run: remote_transport.CommandRunner,
        *,
        confirm_queued: bool,
        record: tuple[str, tuple[_ShardManifest, int] | None],
        notify: Callable[[str], None],
        client_abort: Callable[[], None] | None,
    ) -> None:
        self._config = config
        self._job_id = job_id
        self._run = admission_runner(run)
        self._confirm_queued = confirm_queued
        self._record = record
        self._notify = notify
        self._client_abort = client_abort
        self._waited = False
        self._on_entry = True

    def _identified(self) -> bool:
        return sim_batch_receipt.attached_allocation_confirmed(
            self._config, self._job_id, *self._record
        )

    def check_allocation(self) -> None:
        if self._identified():
            raise AllocationIdentified

    def admit(
        self,
        admit_dispatch: Callable[..., None] | None,
        launch_kwargs: dict[str, Any],
    ) -> None:
        """The checks ahead of the launch, held to the deadline it will keep: a
        fleet's shared one, else one that starts now. ``launch_kwargs`` takes it
        on to :func:`sim_batch.launch_job`."""
        from . import sim_batch

        bounds = LaunchBounds(
            self._config,
            self._job_id,
            launch_kwargs.get("monotonic") or sim_batch.time.monotonic,
            launch_kwargs.get("shard"),
            launch_kwargs.get("deadline"),
        )
        launch_kwargs["deadline"] = bounds.deadline
        with admitting(bounds), admission_deadline():
            self.confirm_unstarted()
            if admit_dispatch is not None:
                admit_dispatch(self.confirm_unstarted)

    @admission_deadline()
    def confirm_unstarted(self) -> None:
        """Return only if the fleet shows the job still needs its launch.
        An inconclusive read keeps the submission instead of paying twice."""
        on_entry, self._on_entry = self._on_entry, False
        started = _attached_job_started(
            self._config,
            self._job_id,
            self._run,
            confirm_queued=self._confirm_queued,
            sharded=self._record[1] is not None,
            on_entry=on_entry,
        )
        if started or self._identified():
            raise AllocationIdentified
        if started is None:
            raise BatchError(
                f"Cannot confirm batch job {self._job_id} is queued without an "
                "instance. Keeping the submission for --resume.",
                code=sim_batch_launch_record.STATUS_UNREADABLE_CODE,
            )

    def queued(self) -> None:
        """``launch_job`` calls ``abort`` only while queued at its launch gate."""
        self._waited = True
        if self._client_abort is not None:
            self._client_abort()

    def on_phase(self, state: str) -> None:
        if state == "launch_refused":
            self._waited = True
        elif state == "launching":
            # Recheck before recording every launch phase, including after backoff.
            # Nothing is recorded yet, so an interrupt need not wait out the reads.
            with launch_process.signals_held(False):
                self.check_allocation()
                if self._waited:
                    self.confirm_unstarted()
                    self._waited = False
        self._notify(state)
