"""Fleet-wide capacity-wait / launch-progress view of a sharded batch run.

Split from :mod:`klayout_tools.sim_batch` (file-size ratchet, issue #5567);
``sim_batch._CapacityWatch`` re-exports it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Collection
from typing import TYPE_CHECKING

from .sim_batch_observer import report_awaiting_retry

if TYPE_CHECKING:
    from .sim_batch import BatchConfig
    from .sim_batch_contract import BatchError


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
    if "exhausted" in str(exc):
        return f"capacity wait budget of {capacity_wait_s:g}s exhausted"
    if capacity_wait_s > 0:
        return f"run-wide capacity wait budget of {capacity_wait_s:g}s exhausted"
    return "no capacity wait budget (one attempt)"


class _CapacityWatch:
    """Fleet-wide view of shards waiting out a capacity refusal (issue #4018).

    Each shard's :func:`launch_job` retries on its own thread; this folds
    their refusals into one stderr line -- ``K of M shards pending`` and the
    last refusal's code -- printed when the set of waiting shards changes
    and otherwise at most once per :data:`sim_batch.BATCH_HEARTBEAT_INTERVAL_S`.
    """

    def __init__(
        self,
        total: int,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        emit: Callable[[str], None] | None = None,
    ) -> None:
        self._total = total
        self._monotonic = monotonic
        self._emit = emit if emit is not None else _progress
        self._lock = threading.Lock()
        self._waiting: set[int] = set()
        #: The job id and wait budget of each waiting shard a caller named
        #: (issue #9904). A run that names none keeps its line as before.
        self._waiting_jobs: dict[int, str] = {}
        self._waiting_budgets: dict[int, float] = {}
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
            if state in ("launch_refused", "launch_not_started"):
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
        """Report a refusal the shard is about to wait out. A caller that
        knows the shard's job and the budget it draws on (the split deck
        list, issue #9904) passes ``job_id`` and ``capacity_wait_s``, and the
        line names every waiting shard so and that budget; the corner fleet
        run passes neither and its line is unchanged."""
        with self._lock:
            self._waiting.add(index)
            if job_id is not None:
                self._waiting_jobs[index] = job_id
            if capacity_wait_s is not None:
                self._waiting_budgets[index] = capacity_wait_s
            now = self._monotonic()
            if (
                self._last_emit is not None
                and self._waiting == self._last_waiting
                and now - self._last_emit < _heartbeat_interval_s()
            ):
                return
            self._last_emit = now
            self._last_waiting = self._waiting.copy()
            reason = exc.code or str(exc).splitlines()[0]
            self._emit(
                "klt sim: waiting for capacity: "
                f"{self._total - self._finished} of {self._total} shards "
                f"pending, {len(self._waiting)} waiting on a launch "
                f"(last refusal: {reason}{self._waiting_detail_locked()})"
            )

    def _waiting_detail_locked(self) -> str:
        """The tail of the waiting line for a run that named its waiting
        shards: each with its job id, then the capacity-wait budget they
        are drawing on. Empty for a run that did not."""
        waiting = [i for i in sorted(self._waiting) if i in self._waiting_jobs]
        if not waiting:
            return ""
        shards = ", ".join(f"shard {i} ({self._waiting_jobs[i]})" for i in waiting)
        budgets = sorted(
            {self._waiting_budgets[i] for i in waiting if i in self._waiting_budgets}
        )
        budget = (
            f"; capacity wait budget {'/'.join(f'{b:g}' for b in budgets)}s"
            if budgets
            else ""
        )
        return f"; waiting: {shards}{budget}"

    def launch_abandoned(
        self, index: int, job_id: str, exc: BatchError, config: BatchConfig
    ) -> None:
        """Name a shard whose launch ended in a capacity refusal (issue
        #8558), so it is never lost silently.

        :meth:`refused` only reports a refusal being waited out; one raised
        with no budget left to wait -- a run that set no ``capacity_wait_s``,
        or a shard reached after the run-wide deadline -- never reaches it.
        Every refusal that ends a shard's launch prints here, unthrottled:
        the shard, its job id, the refusal code, and why nothing was waited
        for (:func:`refusal_reason`, read off the run's ``config``). The shard
        stays ``submitted`` in the shard map, so a later ``--resume`` launches
        it."""
        reason = refusal_reason(exc, config.capacity_wait_s)
        self._emit(
            f"klt sim: shard {index} ({job_id}): launch refused [{exc.code}] "
            f"-- {reason}; shard left submitted, not launched"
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
        launched -- counted on their own instead of as ``pending``.

        The progress view's final line only prints once nothing is pending,
        so a run whose shards were refused ended on whatever line was last,
        and the shards it lost were not in it. That line can also print
        *before* a refusal lands: a resumed run seeds a re-attached shard as
        ``launched``, so collecting the others reads as nothing pending, and
        only then is its expired job's replacement launch refused. The
        summary therefore reads the shards' states at the end of the run, not
        whether the final line already printed. Printed once at the end of a
        run that leaves shards unlaunched; a run with none prints nothing
        new (the progress view's lines stand, and a shard still ``launching``
        at the end -- its outcome unknown -- is not one of these)."""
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
            self._waiting_jobs.clear()
            self._waiting_budgets.clear()

    def _forget_waiting(self, index: int) -> None:
        self._waiting.discard(index)
        self._waiting_jobs.pop(index, None)
        self._waiting_budgets.pop(index, None)

    def finished(self, index: int, *, collected: bool = True) -> None:
        """The shard reached the end of what this run does with it. Unless
        ``collected`` is ``False`` (a ``--submit-only`` that collects
        nothing, issue #9904), a launched shard then reads collected."""
        with self._lock:
            self._forget_waiting(index)
            self._finished += 1
            if collected and self._states.get(index) == "launched":
                self._states[index] = "collected"
                self._progress_locked()
