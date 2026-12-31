"""Launch-step failures of ``klt sim``'s ``batch`` backend.

How an exit of 2am's ``batch-fleet-provision.sh launch`` is classified, the
read-only launch report, which refusals leave a submitted job safe to launch
again, the backoff a refused launch sleeps out (with the fleet's headroom
read between its slices, issue #11399), and the gate that bounds this process's
launcher commands (issue #11975) and runs them one at a time once the fleet has
refused one for capacity (issue #11274). The classification and the report moved
here unchanged from :mod:`klayout_tools.sim_batch_transport` (file-size
ratchet); the reservation refusal, its retry bound and the report's credential
replay are issue #10485.
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
from collections.abc import Callable, Iterator
from functools import partial
from typing import TYPE_CHECKING

from . import remote_transport, sim_batch_observer, sim_batch_spawn, sim_batch_transport
from . import sim_batch_launch_process as launch_process
from .sim_batch_contract import (
    _BATCH_LAUNCH_TIMEOUT_S,
    BatchClientInterrupted,
    BatchError,
)
from .sim_batch_headroom import HeadroomWait
from .sim_batch_launch_bounds import BatchLaunchBudgetExpired, LaunchBounds
from .sim_batch_refusal import RETRYABLE_LAUNCH_CODES as _RETRYABLE_LAUNCH_CODES
from .sim_batch_refusal import capacity_code, capacity_limit
from .sim_batch_transport import (
    _TRANSIENT_CREDENTIAL_REASONS,
    BATCH_LAUNCH_CREDENTIALS_CODE,
    BATCH_RESERVATION_UNCONFIRMED_CODE,
    CREDENTIAL_RETRY_DELAYS,
    LAUNCH_LIMIT_EXHAUSTED,
    LAUNCH_LIMIT_UNSUPPORTED,
    BatchCredentialError,
    _classify_credential_reason,
    _run_checked,
)
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig


#: The launcher's own reservation refusal: its ``fail`` prints ``error: <text>``
#: on a line of its own and exits 1, and the reservation is written before any
#: fleet request. Only that line with that exit shows that the launch stopped
#: before asking for an instance. The same words as a warning, quoted inside a
#: later error, or beside any other exit (a signal included) leave the outcome
#: unknown, and a launch whose outcome is unknown is never made again.
_RESERVATION_REFUSAL_LINE = re.compile(
    r"^error: cannot confirm this launch's (?:vCPU )?reservation under "
    r"[^\n]*refusing to launch",
    re.MULTILINE,
)
_RESERVATION_REFUSAL_EXIT = 1

#: Re-launches of one job after unconfirmed reservations, per ``launch_job``
#: call. The script discards the failed write's own error, so the refusal
#: cannot tell a lookup that timed out from a write that will never be
#: allowed: the bound keeps the second kind from spending a long wait budget.
RESERVATION_RETRY_LIMIT = 3

#: What the refusal leaves out, appended to the error that ends the launch.
RESERVATION_HINT = (
    "The fleet does not report why that write failed. A timed-out EC2 instance "
    "metadata (IMDS) credential lookup on this host is a possible cause, as are "
    "S3 throttling and a denied write. Check host IMDS availability and "
    "consider raising AWS_METADATA_SERVICE_TIMEOUT or "
    "AWS_METADATA_SERVICE_NUM_ATTEMPTS (a launch sets both to 10 when unset). "
    "The refused launch requested no instance."
)


def _reservation_refused(stderr: str, returncode: int) -> bool:
    """Whether the launcher ended on its own reservation refusal, which is the
    only evidence that this launch requested no instance."""
    return returncode == _RESERVATION_REFUSAL_EXIT and bool(
        _RESERVATION_REFUSAL_LINE.search(stderr)
    )


def _classify_launch_failure(stderr: str, returncode: int) -> str | None:
    """Exit 76 is terminal. Known refusals keep their stderr-based codes,
    exit 75 covers temporary capacity refusals with unfamiliar wording, and
    identifiable credential/IMDS failures get :data:`BATCH_LAUNCH_CREDENTIALS_CODE`.

    An unconfirmed reservation is :data:`BATCH_RESERVATION_UNCONFIRMED_CODE`
    even beside a credential lookup that timed out, because the refusal itself
    places the stop before any fleet request. A permanent credential error
    beside it stays a credential failure: launching again cannot clear it.
    Reservation text that is not the launcher's own refusal
    (:func:`_reservation_refused`) gets no code of its own, so it is classified
    as it was before issue #10485 and is not launched again."""
    if returncode == 76:
        return LAUNCH_LIMIT_EXHAUSTED
    limit = capacity_limit(stderr, returncode)
    if limit is not None:
        return capacity_code(limit)
    reason = _classify_credential_reason(stderr)
    if _reservation_refused(stderr, returncode) and (
        reason is None or reason in _TRANSIENT_CREDENTIAL_REASONS
    ):
        return BATCH_RESERVATION_UNCONFIRMED_CODE
    if reason is not None:
        return BATCH_LAUNCH_CREDENTIALS_CODE
    return None


def _verify_launch_limit(
    config: BatchConfig,
    argv: list[str],
    run: remote_transport.CommandRunner,
    abort: Callable[[], None] | None = None,
    bounds: LaunchBounds | None = None,
) -> None:
    limit = config.max_launch_attempts
    if limit is None:
        return
    phase = "reading the launch report"
    delays = iter(CREDENTIAL_RETRY_DELAYS)
    while True:
        try:
            # argv[3] is the job id
            with hold_launch(argv[3], abort, paid=False, bounds=bounds):
                watching = (
                    contextlib.nullcontext(_BATCH_LAUNCH_TIMEOUT_S)
                    if bounds is None
                    else bounds.watching(
                        "launch report", _BATCH_LAUNCH_TIMEOUT_S, paid=False
                    )
                )
                with watching as timeout_s:
                    report = _run_checked(
                        run,
                        argv,
                        timeout_s,
                        "batch-fleet-provision.sh launch report",
                        classify=_classify_launch_failure,
                        launch_profile=config.image_profile,
                        redact=config.bucket,
                    )
            break
        except (BatchClientInterrupted, BatchLaunchBudgetExpired):
            raise
        except (BatchError, UnicodeError) as exc:
            if bounds is not None:  # past the deadline, that is what ended it
                bounds.observe(exc.__cause__ or exc)
                bounds.checked_remaining(phase, paid=False)
            # The report launches nothing, so a lookup that timed out is replayed.
            transient = isinstance(exc, BatchCredentialError) and exc.transient
            delay = next(delays, None) if transient else None
            if delay is not None:
                sim_batch_transport.sleep(
                    delay if bounds is None else bounds.cap(delay)
                )
                continue
            if isinstance(exc, BatchError) and (
                exc.code in _RETRYABLE_LAUNCH_CODES
                or exc.code == BATCH_LAUNCH_CREDENTIALS_CODE
            ):
                raise
            raise BatchError(
                f"could not verify max_launch_attempts={limit}: {exc}",
                code=LAUNCH_LIMIT_UNSUPPORTED,
            ) from exc
    # The fleet can append a parenthesized explanation after the count.
    count = rf"launch attempts: [0-9]+ of {limit}(?: \(.*\))?"
    if not any(
        re.fullmatch(count, line.strip()) for line in (report.stdout or "").splitlines()
    ):
        raise BatchError(
            f"fleet launch report did not confirm max_launch_attempts={limit}",
            code=LAUNCH_LIMIT_UNSUPPORTED,
        )


def is_refusal(exc: BaseException) -> bool:
    """Whether ``exc`` is a refusal that left its job unlaunched."""
    codes = (BATCH_RESERVATION_UNCONFIRMED_CODE, *_RETRYABLE_LAUNCH_CODES)
    return isinstance(exc, BatchError) and exc.code in codes


class RefusalWait:
    """One ``launch_job`` call's wait for refusals that left its job unlaunched.

    A capacity refusal (:data:`_RETRYABLE_LAUNCH_CODES`) may be waited out for
    as long as ``config.capacity_wait_s`` allows. An unconfirmed reservation
    draws on the same budget and is also bound to
    :data:`RESERVATION_RETRY_LIMIT` re-launches. Any other failure, including
    a credential failure during the paid launch, ends the launch at once: it
    does not establish that the fleet requested nothing.
    """

    def __init__(
        self,
        config: BatchConfig,
        monotonic: Callable[[], float],
        on_phase: Callable[[str], None],
        run: remote_transport.CommandRunner,
        sleep: Callable[[float], None],
        abort: Callable[[], None] | None = None,
        *,
        bounds: LaunchBounds | None = None,
    ) -> None:
        self._budget_s = config.capacity_wait_s
        self._monotonic = monotonic
        self._on_phase = on_phase
        self._deadline = (
            monotonic() + self._budget_s if bounds is None else bounds.deadline
        )
        self._unconfirmed = 0
        if bounds is not None and bounds.deadline is not None:
            run = sim_batch_spawn.bounded_runner(run, bounds.deadline, monotonic)
        self._headroom = HeadroomWait(config, run, sleep, monotonic, abort)

    def remaining_s(self, exc: BatchError, attempts: int, need_s: float = 0.0) -> float:
        """The budget left to sleep in before launching the same job again,
        keeping ``need_s`` of it for that launch itself.

        ``attempts`` is the number of launches made so far. Raises ``exc``
        when it is not such a refusal or no wait was asked for, and ``exc``
        with the spent bound named once the budget or the reservation retry
        limit runs out. Every refusal reports ``launch_refused`` first, which
        returns a shard map entry to ``submitted``."""
        unconfirmed = exc.code == BATCH_RESERVATION_UNCONFIRMED_CODE
        if not is_refusal(exc):
            raise exc
        self._on_phase("launch_refused")
        hint = RESERVATION_HINT if unconfirmed else exc.recovery_hint
        if self._budget_s <= 0:
            if not unconfirmed:
                raise exc
            raise BatchError(exc.detail, code=exc.code, recovery_hint=hint) from exc
        self._unconfirmed += unconfirmed
        if self._unconfirmed > RESERVATION_RETRY_LIMIT:
            spent = f"retry limit of {RESERVATION_RETRY_LIMIT} reached"
        else:
            assert self._deadline is not None
            remaining = (self._deadline - need_s) - self._monotonic()
            if remaining > 0:
                return remaining
            spent = f"capacity wait budget of {self._budget_s:g}s exhausted"
        raise self._spent(exc, spent, attempts) from exc

    def exhausted(self, exc: BatchError, attempts: int) -> BatchError:
        """The refusal ``exc`` as the end of a launch whose deadline passed
        before it could be tried again: it keeps its classification."""
        spent = f"capacity wait budget of {self._budget_s:g}s exhausted"
        return self._spent(exc, spent, attempts)

    def _spent(self, exc: BatchError, spent: str, attempts: int) -> BatchError:
        unconfirmed = exc.code == BATCH_RESERVATION_UNCONFIRMED_CODE
        return BatchError(
            f"{exc.detail} ({spent} after {attempts} launch attempt(s))",
            code=exc.code,
            recovery_hint=RESERVATION_HINT if unconfirmed else exc.recovery_hint,
        )

    def backoff(self, exc: BatchError, delay: float) -> float:
        """Sleep ``delay`` before the next launch of the same job, or less:
        after a refusal for the shared vCPU budget that names its hold, the
        sleep ends once a reading of the fleet's headroom leaves room for it
        (:class:`~klayout_tools.sim_batch_headroom.HeadroomWait`, #11399).
        Returns the seconds slept; ``abort`` raises instead once the client
        was interrupted, so no launch follows."""
        return self._headroom.backoff(exc, delay)


# --------------------------------------------------------------------------- #
# Launch gate (issues #11274, #11975)
# --------------------------------------------------------------------------- #

#: CLI processes one ``klt`` process runs at once (``sim_batch._SPAWN_SEMAPHORE``):
#: without it a ``--hosts 96`` run keeps ~96 ``aws`` processes alive on the
#: submitting host. At least 2, so a launcher never holds the only one.
SPAWN_SLOTS = max(2, min(os.cpu_count() or 1, 8))

#: Overrides :func:`launch_limit`'s default.
MAX_LAUNCHES_ENV = "KLT_BATCH_MAX_LAUNCHES"

#: How long a queued launch waits before it is admitted again.
GATE_POLL_S = 1.0


def launch_limit() -> int:
    """How many launcher commands this process runs at once (issue #11975):
    half of :data:`SPAWN_SLOTS` (4 from 8 CPUs up), or
    ``$KLT_BATCH_MAX_LAUNCHES``. Each launcher is a local shell process tree
    making many cloud calls, so it is bounded apart from the running jobs. A
    launcher takes a subprocess slot while it runs, so the override is lowered
    to one less than :data:`SPAWN_SLOTS`: a status poll always has a slot."""
    raw = os.environ.get(MAX_LAUNCHES_ENV, "").strip()
    if not raw:
        return SPAWN_SLOTS // 2
    if not raw.isdecimal() or int(raw) < 1:
        raise SimError(f"${MAX_LAUNCHES_ENV} must be a positive integer (got {raw!r})")
    return min(int(raw), SPAWN_SLOTS - 1)


class LaunchGate:
    """At most :func:`launch_limit` launcher commands at once (issue #11975),
    and one at a time once a launch has been refused for capacity (issue
    #11274).

    Every ``launch --apply`` takes a reservation of the largest configured
    instance type before the provisioner reads the fleet's inventory, and
    every other launch counts that hold while it decides. So the members of a
    ``--batch-set``, or the shards of one request, each retrying on its own
    thread, refuse one another while vCPU sits unused and load the submitting
    host. Once any launch in this process is refused for capacity, whatever the
    limit, later commands wait here and run one at a time until a paid launch
    succeeds: that opens the gate again. A ``profile_vcpu_slice`` refusal
    closes it too: another profile's launches then only run in turn, and the
    first that succeeds reopens it. Any other outcome leaves the gate as it is.

    The gate is held only around a launcher command, never around a backoff
    sleep or a status poll, so a launched job does not count and a queued
    launch holds no reservation. Queued commands run in arrival order, so one
    job's retries cannot keep another from its attempt. While one waits it is
    admitted again every :data:`GATE_POLL_S` (the launch admission check, then
    ``abort``): a member the set has closed, or a client that was interrupted,
    leaves the queue without launching. A launch command that fails, times out
    or is interrupted releases the gate.

    The gate is per process: it orders this client's own launches and none
    across clients or hosts, which is the fleet's own admission.
    """

    def __init__(self, poll_s: float = GATE_POLL_S, limit: int | None = None) -> None:
        self._poll_s = poll_s
        self._limit = limit
        self._cond = threading.Condition()
        self._serial = False
        self._active = 0
        self._queued: list[object] = []

    @property
    def closed(self) -> bool:
        """Whether a capacity refusal has closed the gate."""
        with self._cond:
            return self._serial

    @property
    def held(self) -> bool:
        """Whether a launch command is running under the gate."""
        with self._cond:
            return self._active > 0

    @contextlib.contextmanager
    def hold(
        self,
        abort: Callable[[], None] | None = None,
        *,
        paid: bool = True,
        on_queue: Callable[[bool], None] | None = None,
        bounds: LaunchBounds | None = None,
    ) -> Iterator[None]:
        """Run one launcher command; only a ``paid`` one that succeeds reopens
        the gate. ``abort`` raises once its client was interrupted; it is only
        ever called while waiting, so a launch that never queues is not held to
        it. ``on_queue`` is told ``True`` when the command has to wait and
        ``False`` when it no longer does."""
        self._queue(abort, on_queue, bounds)
        try:
            yield
        except BatchError as exc:
            if exc.code in _RETRYABLE_LAUNCH_CODES:
                with self._cond:
                    self._serial = True
            raise
        else:
            if paid:
                with self._cond:
                    self._serial = False
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify_all()

    def _queue(
        self,
        abort: Callable[[], None] | None,
        on_queue: Callable[[bool], None] | None,
        bounds: LaunchBounds | None,
    ) -> None:
        """Take a place under the gate, after every command queued before."""
        limit = launch_limit() if self._limit is None else self._limit
        ticket = object()
        waiting = False
        with self._cond:
            self._queued.append(ticket)
        try:
            while True:
                with self._cond:
                    room = self._active < (1 if self._serial else limit)
                    if room and self._queued[0] is ticket:
                        self._active += 1
                        return
                    if waiting:
                        self._cond.wait(
                            self._poll_s if bounds is None else bounds.cap(self._poll_s)
                        )
                if not waiting:
                    waiting = True
                    if on_queue is not None:
                        on_queue(True)
                    continue  # look again before the first wait
                sim_batch_observer.admit_launch()
                if abort is not None:
                    abort()
        finally:
            with self._cond:
                self._queued.remove(ticket)
                self._cond.notify_all()
            if waiting and on_queue is not None:
                on_queue(False)


_launch_gate = LaunchGate()


def hold_launch(
    job_id: str,
    abort: Callable[[], None] | None = None,
    *,
    paid: bool = True,
    bounds: LaunchBounds | None = None,
) -> contextlib.AbstractContextManager[None]:
    """This process's :class:`LaunchGate`, held around one launcher command for
    ``job_id``: ``paid`` for ``launch --apply``, not for the report-only form.
    A queued command leaves without running once the run is stopped, ``abort``
    raises, or the launch's ``bounds`` run out."""

    def _while_queued() -> None:
        launch_process.refuse_if_stopped(job_id)
        if bounds is not None:
            bounds.queued()
            bounds.checked_remaining("queued at the launch gate", paid=paid)
        if abort is not None:
            abort()

    return _launch_gate.hold(
        _while_queued,
        paid=paid,
        bounds=bounds,
        on_queue=partial(sim_batch_observer.report_launch_queued, job_id),
    )
