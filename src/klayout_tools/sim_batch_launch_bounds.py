"""The bounds of one ``klt sim`` batch launch (issue #12243).

``--wait-for-capacity`` / ``batch.capacity_wait_s`` used to bound only the loop
around the paid ``launch --apply`` calls, so one stuck call ran for its own
``batch.launch_timeout_s`` (900 s) however short the wait was, and said nothing
while it did. For a ``klt sim`` launch with a positive budget, :class:`LaunchBounds`
now holds one monotonic deadline over the whole admission phase: the launch
gate, the launch report, every paid attempt and the backoff between them. It
also prints what an in-flight launcher has said so far, and bounds the recovery
that follows a paid command cut off by its timeout.

Only recognized diagnostics are repeated (:func:`safe_diagnostics`): fixed text
plus AWS error codes and counts. Raw provisioner output is never printed here.

The launcher's process code asks :func:`communicate` and :func:`capped_timeout`
for the launch this thread is making (:meth:`LaunchBounds.watching`), so this
module imports neither it nor :mod:`klayout_tools.sim_batch` at module scope.
"""

from __future__ import annotations

import contextlib
import contextvars
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from .sim_batch_contract import BatchError
from .sim_batch_refusal import (
    BUDGET_EXPIRED_CODE,
    describe_limit,
    pool_error_counts,
    reported_limit,
)
from .sim_batch_transport import (
    _CREDENTIAL_FAILURE_DETAILS,
    _SERVICE_ERROR,
    _classify_credential_reason,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig

#: The least time a paid command is sent with under a deadline (or half of a
#: shorter budget). One cut off part way leaves the launch outcome unknown.
MIN_PAID_WINDOW_S = 30.0
#: Until this much of the budget is spent, and with no queue or failed command
#: behind it, nothing has been waited for: the client's own set-up does not end a
#: launch, so its first command is sent however short the budget is.
PROMPT_S = 1.0
#: What may follow a paid command that timed out: ending its process group and
#: the reads that look for the job. The documented bound is 60 s; the margin
#: covers the reads' own process start and end.
RECOVERY_BOUND_S = 55.0
#: Seconds between two progress lines about a launch that has nothing new to
#: say. Below 30 s so that a silent launcher is reported within 30 s.
PROGRESS_INTERVAL_S = 25.0
#: How often an in-flight launcher's output is looked at.
PROGRESS_POLL_S = 1.0
#: Most distinct diagnostics kept for one launcher command.
_MAX_DIAGNOSTICS = 6

_SHORT_FLEET = re.compile(r"\bshort by (\d+) \S+ re-requesting\b")


class BatchLaunchBudgetExpired(BatchError):
    """The capacity wait budget ran out before a paid command could be sent, so
    the job is submitted and was not launched."""

    #: Read by ``sim_batch_observer.launch_phase``: the job is still unlaunched.
    not_launched = True

    def __init__(self, job_id: str, budget_s: float, phase: str) -> None:
        super().__init__(
            f"capacity wait budget of {budget_s:g}s exhausted before the launch of "
            f"job {job_id} could be sent ({phase}); the job is submitted and was "
            "not launched",
            code=BUDGET_EXPIRED_CODE,
            recovery_hint=(
                "Raise --wait-for-capacity or batch.capacity_wait_s to give the "
                "launch longer."
            ),
        )


def safe_diagnostics(stdout: str, stderr: str) -> list[str]:
    """What a launcher's output says that is safe to repeat: the fleet limit it
    names, per-pool and AWS API error codes, a credential failure, and a short
    fleet or an unconfirmed reservation. Fixed text, codes and counts only."""
    text = f"{stderr}\n{stdout}"
    found: list[str] = []
    if limit := reported_limit(text):
        found.append(describe_limit(limit))
    if "waiting for the shared vCPU budget" in text:
        found.append("waiting for the shared vCPU budget")
    if short := _SHORT_FLEET.findall(text):
        found.append(f"fleet request short by {short[-1]} instance(s), asking again")
    if counts := pool_error_counts(stdout):
        summary = ", ".join(f"{code}={count}" for code, count in counts.items())
        found.append(f"pool errors: {summary}")
    for error in _SERVICE_ERROR.finditer(text):
        operation = error["operation"]
        suffix = f" ({operation})" if operation else ""
        found.append(f"AWS API error {error['code']}{suffix}")
    if credential := _classify_credential_reason(stderr):
        found.append(_CREDENTIAL_FAILURE_DETAILS[credential])
    if "cannot confirm this launch's" in text:
        found.append("the launch's vCPU reservation could not be confirmed")
    return list(dict.fromkeys(found))[:_MAX_DIAGNOSTICS]


def _text(output: bytes | str | None) -> str:
    if isinstance(output, bytes):
        return output.decode("utf-8", errors="replace")
    return output or ""


def _emit(line: str) -> None:
    """One progress line on stderr, through ``sim_batch``'s own emitter."""
    from .sim_batch import _progress

    _progress(line)


class _Command:
    """One launcher command in flight: what it has said and when we spoke."""

    def __init__(self, bounds: LaunchBounds, phase: str, timeout_s: float) -> None:
        self.bounds = bounds
        self.phase = phase
        self.ends = bounds.monotonic() + timeout_s
        self.timeout_s = timeout_s
        self.seen: list[str] = []

    def tick(self, stdout: bytes | str | None, stderr: bytes | str | None) -> None:
        """Report a new diagnostic at once, else one line per interval."""
        found = safe_diagnostics(_text(stdout), _text(stderr))
        new = [item for item in found if item not in self.seen]
        self.seen += new
        if new:
            self._say(f"the provisioner reports: {'; '.join(new)}")
        elif self.bounds.monotonic() - self.bounds.spoke >= PROGRESS_INTERVAL_S:
            self._say(
                f"the launcher has not returned; it last reported: {self.seen[-1]}"
                if self.seen
                else "the launcher has not answered and the cause is unknown"
            )

    def _say(self, news: str) -> None:
        elapsed = self.bounds.monotonic() - self.bounds.started
        self.bounds.say(
            f"{self.phase} in flight, {elapsed:.0f}s elapsed, {self._time_left()}; "
            f"{news}"
        )

    def _time_left(self) -> str:
        now = self.bounds.monotonic()
        attempt = (
            f"{max(0.0, self.ends - now):.0f}s of this command's "
            f"{self.timeout_s:g}s limit left"
        )
        if self.bounds.deadline is None:
            return attempt
        return (
            f"{max(0.0, self.bounds.deadline - now):.0f}s of the "
            f"{self.bounds.budget_s:g}s capacity wait budget left"
        )


#: The launcher command this thread is running, for :func:`communicate`.
_COMMAND: contextvars.ContextVar[_Command | None] = contextvars.ContextVar(
    "klt_sim_batch_launch_command", default=None
)


class LaunchBounds:
    """The deadline, progress and recovery bound of one ``launch_job`` call."""

    def __init__(
        self,
        config: BatchConfig,
        job_id: str,
        monotonic: Callable[[], float],
        shard: int | None = None,
    ) -> None:
        self.job_id = job_id
        self.monotonic = monotonic
        self.label = (
            f"job {job_id}" if shard is None else f"shard {shard} (job {job_id})"
        )
        window_s = config.capacity_wait_s
        #: The budget as configured, which a shard's share of it may be less than.
        self.budget_s = max(config.capacity_wait.requested_s, window_s)
        self.started = self.spoke = monotonic()
        self.deadline = self.started + window_s if window_s > 0 else None
        #: A run-wide budget ran out before this launch: nothing is sent.
        self.spent = config.capacity_spent
        if self.spent:
            self.deadline = self.started
        #: Set once the launch has queued or had a command fail.
        self._waited = False
        self.attempt = 0
        self._slowest_refusal_s = 0.0
        self.diagnostics: list[str] = []

    def remaining(self) -> float | None:
        """Seconds left before the deadline; ``None`` without one."""
        return None if self.deadline is None else self.deadline - self.monotonic()

    def window_s(self) -> float:
        """The least time another paid command is sent with: the floor, or as
        long as the slowest refused one took, if longer."""
        if self.deadline is None:
            return 0.0
        floor = min(MIN_PAID_WINDOW_S, self.budget_s / 2)
        return max(floor, self._slowest_refusal_s)

    def refused(self, took_s: float) -> None:
        self._slowest_refusal_s = max(self._slowest_refusal_s, took_s)

    def check(self, phase: str, *, paid: bool = True) -> None:
        """Raise :class:`BatchLaunchBudgetExpired` when no further command may
        be sent: the deadline passed (unless only set-up spent it), or too
        little is left for a paid one."""
        left = self.remaining()
        if left is None:
            return
        if left <= 0:
            expired = not self._unwaited()
        else:
            waited = self.budget_s - left >= PROMPT_S
            expired = paid and waited and left < self.window_s()
        if expired:
            raise BatchLaunchBudgetExpired(self.job_id, self.budget_s, phase)

    def _unwaited(self) -> bool:
        """Whether only the client's own set-up has spent the budget so far."""
        left = self.remaining()
        if left is None or self.spent or self._waited:
            return False
        return self.budget_s - left < PROMPT_S

    def cap(self, timeout_s: float) -> float:
        """``timeout_s``, or what is left before the deadline if that is less. A
        budget under :data:`PROMPT_S` that only set-up has spent is still whole."""
        left = self.remaining()
        if left is None:
            return timeout_s
        if self.budget_s < PROMPT_S and self._unwaited():
            left = self.budget_s
        return min(timeout_s, max(left, 0.0))

    def say(self, news: str) -> None:
        self.spoke = self.monotonic()
        _emit(f"klt sim: {self.label}: {news}")

    def queued(self) -> None:
        """Called while waiting at the launch gate."""
        self._waited = True
        if self.monotonic() - self.spoke < PROGRESS_INTERVAL_S:
            return
        left = self.remaining()
        budget = (
            ""
            if left is None
            else f", {max(0.0, left):.0f}s of the {self.budget_s:g}s "
            "capacity wait budget left"
        )
        self.say(
            f"queued behind other launches, {self.monotonic() - self.started:.0f}s "
            f"elapsed{budget}; no launch command has been sent for this attempt"
        )

    @contextlib.contextmanager
    def watching(self, phase: str, timeout_s: float) -> Iterator[None]:
        """Report on, and bound, the launcher command run inside this block."""
        command = _Command(self, phase, timeout_s)
        token = _COMMAND.set(command)
        try:
            yield
        except BaseException:
            self._waited = True  # a failed command is time waited on the fleet
            raise
        finally:
            _COMMAND.reset(token)
            self.diagnostics = command.seen

    def timeout_note(self, cause: subprocess.TimeoutExpired, limit_s: float) -> str:
        """What is known about a paid command cut off by its timeout."""
        found = list(
            dict.fromkeys(
                self.diagnostics
                + safe_diagnostics(_text(cause.output), _text(cause.stderr))
            )
        )[:_MAX_DIAGNOSTICS]
        note = (
            f"The launcher reported before it was stopped: {'; '.join(found)}"
            if found
            else "The launcher reported no cause before it was stopped"
        )
        if self.budget_bounded(cause, limit_s):
            note += (
                f". The {self.budget_s:g}s capacity wait budget ended this attempt "
                f"before its {limit_s:g}s per-launch limit"
            )
        return note

    def budget_bounded(self, cause: subprocess.TimeoutExpired, limit_s: float) -> bool:
        """Whether the deadline, not the per-launch limit, cut the command off."""
        return self.deadline is not None and cause.timeout < limit_s

    def recovery_runner(
        self, run: remote_transport.CommandRunner, sent_at: float, timeout_s: float
    ) -> tuple[remote_transport.CommandRunner, float]:
        """``run`` cut off at the end of the recovery bound, and the seconds that
        leaves. The bound starts when the paid command ran out of time, so ending
        its process group counts against it."""
        overrun = max(0.0, self.monotonic() - (sent_at + timeout_s))
        left = max(0.0, RECOVERY_BOUND_S - overrun)
        self.say(
            "the launch command did not answer in time; checking whether the fleet "
            f"launched the job (recovery, at most {left:.0f}s more)"
        )
        deadline = self.monotonic() + left

        def _bounded(
            argv: list[str], limit_s: float
        ) -> subprocess.CompletedProcess[str]:
            remaining = deadline - self.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, 0)
            return run(argv, min(limit_s, remaining))

        return _bounded, left


def capped_timeout(argv: list[str], timeout_s: float) -> float:
    """``timeout_s`` for a launcher about to start. Time spent waiting for a
    subprocess slot counts too: past the deadline it is not started at all."""
    command = _COMMAND.get()
    if command is None:
        return timeout_s
    command.bounds.check("waiting for a subprocess slot", paid="--apply" in argv)
    return command.bounds.cap(timeout_s)


def communicate(process: subprocess.Popen[str], timeout_s: float) -> tuple[str, str]:
    """``process.communicate``, reporting on the watched launch as it goes. A
    retried ``communicate`` loses no output, and its timeout carries it."""
    command = _COMMAND.get()
    if command is None:
        return process.communicate(timeout=timeout_s)
    end = time.monotonic() + timeout_s
    while True:
        left = end - time.monotonic()
        try:
            return process.communicate(timeout=max(0.0, min(left, PROGRESS_POLL_S)))
        except subprocess.TimeoutExpired as exc:
            if time.monotonic() >= end:
                raise
            command.tick(exc.output, exc.stderr)


def stopping() -> None:
    """Say that the watched launcher is being stopped, before the wait for it."""
    if (command := _COMMAND.get()) is not None:
        command.bounds.say(f"{command.phase} ran out of time; stopping the launcher")
