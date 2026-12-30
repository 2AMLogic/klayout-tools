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

from . import sim_batch_spawn
from .sim_batch_contract import BatchError
from .sim_batch_refusal import (
    BUDGET_EXPIRED_CODE,
    describe_limit,
    pool_error_counts,
    reported_limit,
)
from .sim_batch_transport import (
    _SERVICE_ERROR,
    _classify_credential_reason,
    _credential_detail,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from . import remote_transport
    from .sim_batch import BatchConfig

#: The least time a paid command is sent with under a deadline (or half of a
#: shorter budget). One cut off part way leaves the launch outcome unknown.
MIN_PAID_WINDOW_S = 30.0
#: Apply the minimum paid window after this much admission time. Expiry itself
#: is unconditional, including during the first launch record write.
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

# A launcher's "code" and "operation" fields are free text as far as this client
# can tell, so only these spellings are repeated; anything else gets fixed text.
_SERVICE_CODES = frozenset(
    """400 401 403 404 429 500 502 503 504 AccessDenied AuthFailure ExpiredToken
    InsufficientInstanceCapacity InternalError InternalFailure InvalidAccessKeyId
    InvalidClientTokenId InvalidIdentityToken InvalidParameterCombination
    InvalidParameterValue MaxSpotInstanceCountExceeded NoSuchBucket NoSuchKey
    NotFound RequestLimitExceeded RequestTimeout ServiceUnavailable
    SignatureDoesNotMatch SlowDown SpotMaxPriceTooLow Throttling
    ThrottlingException UnauthorizedException UnauthorizedOperation Unavailable
    UnfulfillableCapacity Unsupported VcpuLimitExceeded""".split()
)
_POOL_CODES = _SERVICE_CODES | frozenset(
    """InsufficientCapacity InsufficientFreeAddressesInSubnet
    SpotInstanceCountLimitExceeded""".split()
)
_OPERATIONS = frozenset(
    """AssumeRole AssumeRoleWithWebIdentity CreateFleet CreateTags DeleteObject
    DescribeFleets DescribeInstances DescribeLaunchTemplates DescribeSubnets
    GetCallerIdentity GetObject GetParameter HeadObject ListObjectsV2 PutObject
    RunInstances TerminateInstances""".split()
)
_OTHER_ERROR = "an unrecognized error"


class BatchLaunchBudgetExpired(BatchError):
    """The capacity wait budget ran out before a paid command could be sent, so
    the job is submitted and was not launched."""

    #: Read by ``sim_batch_observer.launch_phase``: the job is still unlaunched.
    not_launched = True

    def __init__(
        self, job_id: str, budget_s: float, phase: str, reported: list[str]
    ) -> None:
        said = f". The launcher reported: {'; '.join(reported)}" if reported else ""
        super().__init__(
            f"capacity wait budget of {budget_s:g}s exhausted before the launch of "
            f"job {job_id} could be sent ({phase}); the job is submitted and was "
            f"not launched{said}",
            code=BUDGET_EXPIRED_CODE,
            recovery_hint=(
                "Raise --wait-for-capacity or batch.capacity_wait_s to give the "
                "launch longer."
            ),
        )


def safe_diagnostics(stdout: str, stderr: str) -> list[str]:
    """What a launcher's output says that is safe to repeat: the fleet limit it
    names, per-pool and AWS API error codes, a credential failure, and a short
    fleet or an unconfirmed reservation. Fixed text, recognized codes and
    operations, and counts only."""
    text = f"{stderr}\n{stdout}"
    found: list[str] = []
    if limit := reported_limit(text):
        found.append(describe_limit(limit))
    if "waiting for the shared vCPU budget" in text:
        found.append("waiting for the shared vCPU budget")
    if short := _SHORT_FLEET.findall(text):
        found.append(f"fleet request short by {short[-1]} instance(s), asking again")
    if counts := pool_error_counts(stdout):
        known: dict[str, int] = {}
        for code, count in counts.items():
            name = code if code in _POOL_CODES else _OTHER_ERROR
            known[name] = known.get(name, 0) + count
        summary = ", ".join(f"{code}={count}" for code, count in known.items())
        found.append(f"pool errors: {summary}")
    for error in _SERVICE_ERROR.finditer(text):
        code, operation = error["code"], error["operation"]
        code = code if code in _SERVICE_CODES else "(unrecognized code)"
        suffix = f" ({operation})" if operation in _OPERATIONS else ""
        found.append(f"AWS API error {code}{suffix}")
    if credential := _classify_credential_reason(stderr):
        found.append(_credential_detail(credential))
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
        #: When the command's own timeout fired, ahead of stopping its group.
        self.expired_at: float | None = None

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


def shared_deadline(config: BatchConfig, shards: int, started: float) -> float | None:
    """Uncapped shards share the pass deadline. A cap that queues shards gives
    each admitted launch its own budget, starting after its upload."""
    cap = config.max_concurrent_jobs
    if config.capacity_wait_s <= 0 or (cap is not None and cap < shards):
        return None
    return started + config.capacity_wait_s


class LaunchBounds:
    """The deadline, progress and recovery bound of one ``launch_job`` call."""

    def __init__(
        self,
        config: BatchConfig,
        job_id: str,
        monotonic: Callable[[], float],
        shard: int | None = None,
        deadline: float | None = None,
    ) -> None:
        self.job_id = job_id
        self.monotonic = monotonic
        self.label = (
            f"job {job_id}" if shard is None else f"shard {shard} (job {job_id})"
        )
        self.budget_s = config.capacity_wait_s
        self._launch_limit_s = config.launch_timeout_s
        self.started = self.spoke = monotonic()
        self.deadline = deadline
        if deadline is None and self.budget_s > 0:
            self.deadline = self.started + self.budget_s
        self.attempt = 0
        #: When the last watched command ran, or will run, out of time.
        self.expired_at = self.started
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
        return min(self._launch_limit_s, max(floor, self._slowest_refusal_s))

    def refused(self, took_s: float) -> None:
        self._slowest_refusal_s = max(self._slowest_refusal_s, took_s)

    def checked_remaining(self, phase: str, *, paid: bool = True) -> float | None:
        """Remaining command time, raising if dispatch is no longer permitted."""
        left = self.remaining()
        if left is None:
            return None
        waited = self.budget_s - left >= PROMPT_S
        if left <= 0 or (paid and waited and left < self.window_s()):
            raise self.expired(phase)
        return left

    def expired(self, phase: str) -> BatchLaunchBudgetExpired:
        return BatchLaunchBudgetExpired(
            self.job_id, self.budget_s, phase, self.diagnostics
        )

    def observe(self, cause: BaseException | None) -> None:
        """Keep what a failed command's output says that is safe to repeat; a
        command stopped before its first progress tick has said it only there."""
        if isinstance(cause, subprocess.TimeoutExpired):
            said = safe_diagnostics(_text(cause.output), _text(cause.stderr))
        else:
            said = safe_diagnostics("", str(cause))
        self.diagnostics = list(dict.fromkeys(self.diagnostics + said))[
            :_MAX_DIAGNOSTICS
        ]

    def deadline_scope(
        self, phase: str = "waiting for a subprocess slot"
    ) -> contextlib.AbstractContextManager[None]:
        """Hold waits and commands made inside to the deadline."""
        if self.deadline is None:
            return contextlib.nullcontext()
        return sim_batch_spawn.Deadline(
            self.deadline,
            self.monotonic,
            lambda: self.expired(phase),
        ).active()

    def cap(self, timeout_s: float) -> float:
        """Limit a command or wait to the time left before dispatch expires."""
        left = self.remaining()
        if left is None:
            return timeout_s
        return min(timeout_s, max(left, 0.0))

    def say(self, news: str) -> None:
        self.spoke = self.monotonic()
        _emit(f"klt sim: {self.label}: {news}")

    def queued(self) -> None:
        """Called while waiting at the launch gate."""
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
    def watching(self, phase: str, limit_s: float, *, paid: bool) -> Iterator[float]:
        """Supply the dispatch timeout and report on the command as it runs."""
        command = _Command(self, phase, limit_s)
        with self.deadline_scope():
            token = _COMMAND.set(command)
            try:
                left = self.checked_remaining(phase, paid=paid)
                timeout_s = limit_s if left is None else min(limit_s, left)
                command.ends = self.monotonic() + timeout_s
                yield timeout_s
            finally:
                _COMMAND.reset(token)
                self.diagnostics = command.seen
                self.expired_at = (
                    command.ends if command.expired_at is None else command.expired_at
                )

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
        self, run: remote_transport.CommandRunner
    ) -> tuple[remote_transport.CommandRunner, float]:
        """``run`` cut off at the end of the recovery bound, and the seconds that
        leaves. The bound starts when the paid command ran out of time, so ending
        its process group counts against it. A wait for a subprocess slot ahead
        of the command does not."""
        overrun = max(0.0, self.monotonic() - self.expired_at)
        left = max(0.0, RECOVERY_BOUND_S - overrun)
        self.say(
            "the launch command did not answer in time; checking whether the fleet "
            f"launched the job (recovery, at most {left:.0f}s more)"
        )
        deadline = self.monotonic() + left

        return sim_batch_spawn.bounded_runner(run, deadline, self.monotonic), left


def capped_timeout(argv: list[str], timeout_s: float) -> float:
    """``timeout_s`` for a launcher about to start. Time spent waiting for a
    subprocess slot counts too: past the deadline it is not started at all."""
    command = _COMMAND.get()
    if command is None:
        return timeout_s
    left = command.bounds.checked_remaining(
        "waiting for a subprocess slot", paid="--apply" in argv
    )
    limit_s = timeout_s if left is None else min(timeout_s, left)
    # The command starts now, so its own time does too.
    command.ends = command.bounds.monotonic() + limit_s
    return limit_s


def communicate(process: subprocess.Popen[str], timeout_s: float) -> tuple[str, str]:
    """``process.communicate``, reporting on the watched launch as it goes. A
    retried ``communicate`` loses no output, and its timeout carries it."""
    command = _COMMAND.get()
    if command is None:
        return process.communicate(timeout=timeout_s)
    end = time.monotonic() + command.bounds.cap(timeout_s)
    while True:
        left = end - time.monotonic()
        try:
            return process.communicate(timeout=max(0.0, min(left, PROGRESS_POLL_S)))
        except subprocess.TimeoutExpired as exc:
            if time.monotonic() >= end:
                raise
            # A progress line must never end the supervision of a paid command.
            with contextlib.suppress(Exception):
                command.tick(exc.output, exc.stderr)


def stopping() -> None:
    """Say that the watched launcher is being stopped, before the wait for it."""
    if (command := _COMMAND.get()) is not None:
        command.expired_at = command.bounds.monotonic()
        command.bounds.say(f"{command.phase} ran out of time; stopping the launcher")


def never_sent(timeout_s: float) -> BatchLaunchBudgetExpired | None:
    """For a launcher confirmed never to have started: the budget expiry that
    stopped it, or ``None`` when the watched launch's deadline did not."""
    command = _COMMAND.get()
    if command is None or command.bounds.deadline is None:
        return None
    if timeout_s >= command.timeout_s:  # its own limit, not the deadline
        return None
    return command.bounds.expired(f"{command.phase} never started")


#: The launch this thread is admitting, for the reads that allow its command.
_ADMISSION: contextvars.ContextVar[LaunchBounds | None] = contextvars.ContextVar(
    "klt_sim_batch_launch_admission", default=None
)


@contextlib.contextmanager
def admitting(bounds: LaunchBounds | None) -> Iterator[None]:
    """Hold every :func:`admission_runner` read made inside to ``bounds``."""
    token = _ADMISSION.set(bounds)
    try:
        yield
    finally:
        _ADMISSION.reset(token)


def admission_runner(
    run: remote_transport.CommandRunner,
) -> remote_transport.CommandRunner:
    """``run``, cut off at the deadline of the launch being admitted, if any.
    Only reads use it: the launch's own records must still be written."""

    def admitted(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        bounds = _ADMISSION.get()
        if bounds is None or bounds.deadline is None:
            return run(argv, timeout_s)
        held = sim_batch_spawn.bounded_runner(run, bounds.deadline, bounds.monotonic)
        return held(argv, timeout_s)

    return admitted


@contextlib.contextmanager
def admission_deadline() -> Iterator[None]:
    """Hold a whole admission check (waits, backoffs, commands) to the admitted
    launch's deadline. Never around the launch's own record writes."""
    bounds, phase = _ADMISSION.get(), "checking that it still needs its launch"
    with contextlib.nullcontext() if bounds is None else bounds.deadline_scope(phase):
        yield


def admission_read(
    run: remote_transport.CommandRunner,
) -> remote_transport.CommandRunner:
    """:func:`admission_runner` for a read whose timeout would pass for an
    answer (the runner pointer): past the deadline it raises instead."""
    admitted = admission_runner(run)

    def read(argv: list[str], timeout_s: float) -> subprocess.CompletedProcess[str]:
        try:
            return admitted(argv, timeout_s)
        except subprocess.TimeoutExpired:
            sim_batch_spawn.check()
            raise

    return read
