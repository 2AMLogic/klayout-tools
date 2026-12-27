"""Fleet-wide capacity-wait / launch-progress view of a sharded batch run,
and the one-line report of a capacity refusal a lone job's launch waits out.

Split from :mod:`klayout_tools.sim_batch` (file-size ratchet, issue #5567);
``sim_batch._CapacityWatch`` re-exports it.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING, Any

from ._broken_pipe import ignore_closed_stderr, print_best_effort
from .sim_batch_capacity import CapacityWaitLedger
from .sim_batch_contract import BatchError
from .sim_batch_observer import current_job_observer, report_awaiting_retry
from .sim_batch_refusal import RETRYABLE_LAUNCH_CODES as _RETRYABLE_LAUNCH_CODES
from .sim_batch_refusal import refusal_fields
from .sim_batch_staged import staged_job_message

if TYPE_CHECKING:
    from .sim_batch import BatchConfig, _ShardManifest
    from .sim_batch_capacity import CapacityWaitObserved
    from .sim_batch_capacity_retry import CapacityRetryPasses


def _progress(line: str) -> None:
    """One progress line on stderr (never stdout: that carries the JSON
    envelope). Delegates to :func:`sim_batch._progress`, resolved at call
    time so the module cycle is not tripped and there is one emitter for
    the whole of ``sim_batch`` (a monkeypatch of it is honored here too)."""
    from .sim_batch import _progress as _sim_batch_progress

    _sim_batch_progress(line)


def _heartbeat_interval_s() -> float:
    from .sim_batch import BATCH_HEARTBEAT_INTERVAL_S

    return BATCH_HEARTBEAT_INTERVAL_S


def refusal_reason(exc: BatchError, capacity_wait_s: float) -> str:
    """Why a capacity refusal ended a shard's launch with no retry to follow
    (issue #8558): the budget ran out after waiting, the run's run-wide
    deadline was already spent when the shard started, or no wait was set."""
    if capacity_wait_s <= 0:
        return "no capacity wait budget (one attempt)"
    if "exhausted" in str(exc):
        return f"capacity wait budget of {capacity_wait_s:g}s exhausted"
    return f"run-wide capacity wait budget of {capacity_wait_s:g}s exhausted"


def _refusal_evidence(exc: BatchError) -> tuple[str, ...]:
    """``limit <limit>`` for a refusal that carries one, then ``pool errors:
    <code>=<count>, ...`` for a Spot refusal that printed per-pool codes
    (issue #10848): the ``error.limit`` and ``error.pool_error_counts`` the
    ``--format json`` envelope reports for a run that has failed, for one
    that is still retrying. Read through :func:`refusal_fields`, so the error
    :func:`sim_batch.launch_job` raises once the wait budget is spent -- a
    fresh ``BatchError`` with no ``refusal`` of its own -- carries it too.
    Empty for a refusal with none, whose lines read as before. The counts
    are per error code; no subnet appears."""
    refusal = refusal_fields(exc)
    limit = refusal.get("limit")
    if not limit:
        return ()
    evidence = [f"limit {limit}"]
    counts = refusal.get("pool_error_counts") or {}
    if limit == "spot_pools" and counts:
        summary = ", ".join(f"{code}={count}" for code, count in counts.items())
        evidence.append(f"pool errors: {summary}")
    return tuple(evidence)


class _CapacityWatch:
    """Fleet-wide view of shards waiting out a capacity refusal (issue #4018).
    Each shard's :func:`launch_job` retries on its own thread; this folds
    their refusals into one stderr line -- ``K of M shards pending`` and the
    last refusal's code and limit -- printed when the set of waiting shards
    changes and otherwise at most once per :data:`sim_batch.BATCH_HEARTBEAT_INTERVAL_S`.
    """

    def __init__(
        self,
        total: int,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        emit: Callable[[str], None] | None = None,
    ) -> None:
        self.passes: CapacityRetryPasses | None = None
        self._history = CapacityWaitLedger()
        self._total = total
        self._monotonic = monotonic
        self._emit = emit if emit is not None else _progress
        self._lock = threading.Lock()
        self._waiting: set[int] = set()
        self._named: dict[int, tuple[str, str, float | None, tuple[str, ...]]] = {}
        self._finished = 0
        self._last_emit: float | None = None
        self._last_waiting: set[int] = set()
        self._states: dict[int, str] = {}
        self._launch_events = 0
        self._first_launch_at: float | None = None
        self._last_counts: tuple[int, int, int, int] = (0, 0, total, 0)
        self._last_progress: float | None = None
        self._final_emitted = False

    def seed(self, index: int, state: str | None) -> None:
        """Record the state a resumed shard starts in (no progress line)."""
        if state in ("launching", "launched", "collected"):
            with self._lock:
                self._states[index] = str(state)

    def phase(self, index: int, state: str, job_id: str | None = None) -> None:
        """Fold one shard lifecycle event into the launch-progress line
        (issue #4349): per-state counts and a launch-rate ETA on stderr,
        printed when the counts change, at most once per
        :data:`sim_batch.BATCH_HEARTBEAT_INTERVAL_S`, and once more when the last shard
        has launched. Single-shard runs print nothing.

        ``job_id`` (issue #9725) also tells a ``--batch-set`` observer that a
        shard whose launch was refused awaits its capacity retry, and that it
        no longer does once it launched."""
        if job_id is not None and state in ("launch_refused", "launched"):
            report_awaiting_retry(job_id, state == "launch_refused")
        with self._lock:
            if state in ("launch_refused", "launch_skipped"):
                state = "submitted"
            if state == "launched":
                self._launch_events += 1
                if self._first_launch_at is None:
                    self._first_launch_at = self._monotonic()
            self._states[index] = state
            self._progress_locked()

    def _counts(self) -> tuple[int, int, int, int]:
        values = list(self._states.values())
        launching = values.count("launching")
        launched = values.count("launched")
        collected = values.count("collected")
        pending = self._total - launching - launched - collected
        return launched, launching, pending, collected

    def _progress_locked(self) -> None:
        if self._total <= 1:
            return
        counts = self._counts()
        if counts == self._last_counts:
            return
        now = self._monotonic()
        final = counts[1] == 0 and counts[2] == 0 and not self._final_emitted
        if (
            not final
            and self._last_progress is not None
            and now - self._last_progress < _heartbeat_interval_s()
        ):
            return
        self._last_counts = counts
        self._last_progress = now
        self._final_emitted = self._final_emitted or final
        launched, launching, pending, collected = counts
        rate = self._rate_per_min(now)
        rate_text = "unknown" if rate is None else f"{rate:.1f}/min"
        self._emit(
            f"klt sim: shards {launched + collected}/{self._total} launched, "
            f"{launching} launching, {pending} pending, {collected} collected; "
            f"launch rate {rate_text}, ETA {self._eta_text(rate, pending + launching)}"
        )

    def _rate_per_min(self, now: float) -> float | None:
        if self._first_launch_at is None or self._launch_events < 2:
            return None
        elapsed = now - self._first_launch_at
        if elapsed <= 0:
            return None
        return (self._launch_events - 1) / elapsed * 60.0

    @staticmethod
    def _eta_text(rate: float | None, remaining: int) -> str:
        if remaining <= 0:
            return "0m"
        if not rate:
            return "unknown"
        hours, mins = divmod(max(1, round(remaining / rate)), 60)
        return f"{hours}h {mins}m" if hours else f"{mins}m"

    def refused(
        self,
        index: int,
        exc: BatchError,
        *,
        job_id: str | None = None,
        capacity_wait_s: float | None = None,
    ) -> None:
        """Report a refusal the shard is about to wait out.

        The line prints when the set of waiting shards is not the one last
        printed -- a shard's first refusal prints at once, even when it only
        takes the place of a waiter that launched, leaving the count unchanged
        -- and otherwise at most once per
        :data:`sim_batch.BATCH_HEARTBEAT_INTERVAL_S`.

        ``job_id`` and ``capacity_wait_s`` name the shard's job and the wait
        budget its launch draws on (issue #9976); the line then lists every
        named waiter, each with its own refusal code. A run that names none,
        as the corner fleet does, gets the line as before. A refusal that
        carries a limit adds it after its code, here and in each waiter's
        entry (issue #10848, :func:`_refusal_evidence`)."""
        with self._lock:
            self._waiting.add(index)
            code = exc.code or str(exc).splitlines()[0]
            evidence = _refusal_evidence(exc)
            if job_id is not None:
                self._named[index] = (job_id, code, capacity_wait_s, evidence)
            now = self._monotonic()
            if (
                self._last_emit is not None
                and self._waiting == self._last_waiting
                and now - self._last_emit < _heartbeat_interval_s()
            ):
                return
            self._last_emit = now
            self._last_waiting = self._waiting.copy()
            self._emit(
                "klt sim: waiting for capacity: "
                f"{self._total - self._finished} of {self._total} shards "
                f"pending, {len(self._waiting)} waiting on a launch "
                f"(last refusal: {', '.join((code, *evidence))})"
                f"{self._named_waiting_text()}"
            )

    def _named_waiting_text(self) -> str:
        """The tail of the waiting line that lists the named waiters, each
        with its job, its own refusal code and budget (issue #9976) and the
        limit its refusal carries (issue #10848); empty when no named shard
        is waiting."""
        named = [
            (index, *self._named[index])
            for index in sorted(self._waiting)
            if index in self._named
        ]
        if not named:
            return ""
        return "; waiting: " + ", ".join(
            f"shard {index} ({job}) [{', '.join((code, *evidence))}"
            + (f", capacity wait budget {budget:g}s" if budget is not None else "")
            + "]"
            for index, job, code, budget, evidence in named
        )

    def launch(
        self,
        config: BatchConfig,
        job_id: str,
        index: int,
        *,
        on_phase: Callable[[str], None],
        attached: _ShardManifest | None = None,
    ) -> tuple[str | None, CapacityWaitObserved | None]:
        """Track capacity and return the launch time and wait. A retained job
        with status or allocation evidence needs neither."""
        from . import sim_batch

        def on_refusal(exc: BatchError, _attempts: int) -> None:
            self.refused(
                index, exc, job_id=job_id, capacity_wait_s=config.capacity_wait_s
            )

        try:
            kwargs: dict[str, Any] = dict(on_refusal=on_refusal, history=self._history)
            if attached is not None:
                launched_at, observed = sim_batch._launch_attached_if_unlaunched(
                    config,
                    job_id,
                    runner=None,
                    now=sim_batch._utc_now,
                    notify=on_phase,
                    record=(attached.path, (attached, index)),
                    confirm_queued=True,
                    launch_kwargs=kwargs,
                )
            else:
                observed = sim_batch.launch_job(
                    config, job_id, on_phase=on_phase, **kwargs
                )
                launched_at = sim_batch._utc_now()
        except BatchError as exc:
            if exc.code in _RETRYABLE_LAUNCH_CODES:
                self.launch_abandoned(index, job_id, exc, config)
            raise
        self.launched(index)
        return launched_at, observed

    def launch_abandoned(
        self, index: int, job_id: str, exc: BatchError, config: BatchConfig
    ) -> None:
        """Name a shard whose launch ended in a capacity refusal (issue
        #8558), so it is never lost silently.

        :meth:`refused` only reports a refusal being waited out; one raised
        with no budget left to wait -- a run that set no ``capacity_wait_s``,
        or a shard reached after the run-wide deadline -- never reaches it.
        Every refusal that ends a shard's launch prints here, unthrottled:
        the shard, its job id, the refusal code, the limit the refusal
        carries when it has one (:func:`_refusal_evidence`, issue #10848),
        and why nothing was waited for (:func:`refusal_reason`, read off the
        run's ``config``). The shard stays ``submitted`` in the shard map, so
        a later ``--resume`` launches it, and is no longer waiting: a
        heartbeat printed after this line does not count it."""
        reason = refusal_reason(exc, config.capacity_wait_s)
        evidence = _refusal_evidence(exc)
        with self._lock:
            self._forget_waiting(index)
            self._emit(
                f"klt sim: shard {index} ({job_id}): launch refused [{exc.code}]"
                + (f" ({', '.join(evidence)})" if evidence else "")
                + f" -- {reason}; shard left submitted, not launched"
                + (self.passes.refusal_notice() if self.passes is not None else "")
            )

    def per_shard_budget(self, max_concurrent: int | None) -> bool:
        """Whether each shard's ``capacity_wait_s`` starts with its own
        launch (issue #8558): only under a ``max_concurrent_jobs`` cap below
        the shard count, which queues shards and dispatches them one at a
        time. With every shard in flight at once they all compete for the
        same fleet slots, and the run-wide deadline stands (#4018)."""
        return max_concurrent is not None and max(1, max_concurrent) < self._total

    def summary(self) -> None:
        """The end-of-run launch summary (issue #8558): the progress line
        once more, with shards that stayed ``submitted`` -- refused, never
        launched -- counted on their own instead of as ``pending``. The
        progress view's final line only prints once nothing is pending, so a
        run whose shards were refused ended on whatever line was last, and
        the shards it lost were not in it; it can also print *before* a
        refusal lands (a resumed run seeds a re-attached shard as
        ``launched``), so the summary reads the shards' states at the end of
        the run. Printed once when shards stay unlaunched; a run with none
        prints nothing new, and a shard still ``launching`` is not counted."""
        with self._lock:
            if self._total <= 1:
                return
            never_launched = list(self._states.values()).count("submitted")
            if not never_launched:
                return
            launched, launching, pending, collected = self._counts()
            self._emit(
                f"klt sim: shards {launched + collected}/{self._total} launched, "
                f"{launching} launching, {pending - never_launched} pending, "
                f"{never_launched} never launched, {collected} collected"
            )

    def launched(self, index: int) -> None:
        with self._lock:
            self._forget_waiting(index)

    def start_retry_pass(self, refused: Collection[int]) -> None:
        """Re-base the pending count for a ``--capacity-retries`` pass (#6535).

        :meth:`finished` runs once per shard *attempt*, so a shard re-run by a
        retry pass would be counted done a second time and the ``K of M
        shards pending`` line would drift to 0 and then below. Only the
        ``refused`` shards are outstanding in the new pass (every other shard
        already reached its terminal outcome), so ``_finished`` restarts at
        ``_total - len(refused)`` and each retry attempt's ``finished`` then
        counts it down once. Lifecycle states, launch-rate history and
        emission throttling are run-wide and left alone; waiting membership
        is rebuilt by the pass's own refusals."""
        with self._lock:
            self._finished = self._total - len(set(refused))
            self._waiting.clear()
            self._named.clear()

    def _forget_waiting(self, index: int) -> None:
        """The shard is no longer waiting on a launch (its caller holds the
        lock): drop its membership and what it was named by."""
        self._waiting.discard(index)
        self._named.pop(index, None)

    def finished(self, index: int) -> None:
        with self._lock:
            self._forget_waiting(index)
            self._finished += 1
            if self._states.get(index) == "launched":
                self._states[index] = "collected"
                self._progress_locked()


#: Longest provisioner reason one refusal line carries, in characters: room for
#: a message naming every pool, without letting one line fill a stderr pipe.
_REASON_LIMIT = 2000


def _one_line_reason(detail: str) -> str:
    """``detail`` as one bounded line a terminal can be given (issue #10649).

    The text is the provisioner's own, so each unprintable character (ESC,
    backspace, BEL) becomes a space and each run of whitespace one space. Past
    :data:`_REASON_LIMIT` the middle is dropped and counted: the message opens
    with what failed and ends with the limit klt read it as."""
    text = "".join(char if char.isprintable() else " " for char in detail)
    reason = " ".join(text.split())
    omitted = len(reason) - _REASON_LIMIT
    if omitted <= 0:
        return reason
    half = _REASON_LIMIT // 2
    return f"{reason[:half]} ... [{omitted} characters omitted] ... {reason[-half:]}"


class _SingleJobRefusal:
    """The stderr line for a capacity refusal a lone job's launch is about to
    wait out (issue #10649): what :class:`_CapacityWatch` prints for a run of
    shards, for a launch that runs alone (``--submit-only``, the one-job
    blocking path, a deck list, a command list) -- the ``on_refusal``
    :func:`launch_single_job` hands :func:`sim_batch.launch_job`.
    ``klt sim: waiting for capacity: job <id>: launch refused [<code>] --
    <the provisioner's reason>; attempt <n>, <left>s of <budget>s capacity
    wait left``, on the first refusal, again as soon as the reason changes,
    and otherwise at most once per :data:`sim_batch.BATCH_HEARTBEAT_INTERVAL_S`.
    A refusal that ends the launch is not reported here: nothing is waited
    out; :func:`launch_single_job` names the job it leaves instead (#11334).
    A line that cannot be written is dropped: a progress line never decides
    whether the job launches.
    """

    def __init__(
        self,
        job_id: str,
        capacity_wait_s: float,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        emit: Callable[[str], None] | None = None,
    ) -> None:
        self._job_id = job_id
        self._capacity_wait_s = capacity_wait_s
        self._monotonic = monotonic
        self._started = monotonic()
        self._emit = emit if emit is not None else _progress
        self._last_reason: str | None = None
        self._last_emit: float | None = None

    def __call__(self, exc: BatchError, attempts: int) -> None:
        """Report ``exc``, the refusal of launch attempt ``attempts`` (1-based)."""
        reason = _one_line_reason(exc.detail)
        now = self._monotonic()
        if (
            reason == self._last_reason
            and self._last_emit is not None
            and now - self._last_emit < _heartbeat_interval_s()
        ):
            return
        self._last_reason = reason
        self._last_emit = now
        with contextlib.suppress(OSError), ignore_closed_stderr():
            self._emit(
                "klt sim: waiting for capacity: "
                f"job {self._job_id}: launch refused [{exc.code}] -- {reason}; "
                f"attempt {attempts}, "
                f"{max(0.0, self._capacity_wait_s - (now - self._started)):.0f}s of "
                f"{self._capacity_wait_s:g}s capacity wait left"
            )


def launch_single_job(
    config: BatchConfig, job_id: str, **kwargs: Any
) -> CapacityWaitObserved:
    """:func:`sim_batch.launch_job` for a job that launches alone, with the
    single-job refusal line wired in (issue #10649): a capacity refusal the
    launch waits out prints :class:`_SingleJobRefusal`'s line before each
    backoff, its budget measured on the launch's own clock; a caller's own
    ``on_refusal`` (a fleet shard's watch) reports instead, nothing twice. A
    refusal that ends the launch names the job it leaves on the fleet (issue
    #11334) unless a set member owns the launch: the set names it when the
    member ends. Every other keyword is :func:`sim_batch.launch_job`'s own."""
    from . import sim_batch

    on_refusal: Callable[[BatchError, int], None] | None = kwargs.pop(
        "on_refusal", None
    )
    if on_refusal is not None:
        return sim_batch.launch_job(config, job_id, on_refusal=on_refusal, **kwargs)
    on_refusal = _SingleJobRefusal(
        job_id,
        config.capacity_wait_s,
        monotonic=kwargs.get("monotonic") or sim_batch.time.monotonic,
    )
    try:
        return sim_batch.launch_job(config, job_id, on_refusal=on_refusal, **kwargs)
    except BatchError as exc:
        if exc.code in _RETRYABLE_LAUNCH_CODES and current_job_observer() is None:
            print_best_effort(
                staged_job_message(
                    job_id, exc.code, refusal_reason(exc, config.capacity_wait_s)
                )
            )
        raise
