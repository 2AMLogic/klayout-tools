"""Capacity-refused shards can launch while siblings run (#12554). Once
they finish, up to N further passes still have fresh wait budgets (#5567).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from concurrent import futures
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from itertools import accumulate
from typing import TYPE_CHECKING, Any, TypeVar

from . import sim_batch_launch_process as launch_process
from .sim_batch_contract import (
    BATCH_TERMINAL_STATES,
    BatchClientInterrupted,
    BatchError,
)
from .sim_batch_headroom import HeadroomWait
from .sim_batch_job_slots import JobSlots, job_keeps_slot
from .sim_batch_refusal import one_line_reason
from .sim_batch_runner_version import held_back_corners
from .sim_remote import _lost_shard_corner

if TYPE_CHECKING:
    from threading import Event

    from .sim import CornerPoint
    from .sim_batch import BatchConfig, _BatchFleetRun
    from .sim_batch_capacity import CapacityWaitTally
    from .sim_batch_capacity_watch import _CapacityWatch
    from .sim_decks_split import ShardOutcome
    from .sim_decks_split_failure import RunnerVersionRefusal
    from .sim_decks_split_plan import DeckJob
    from .sim_remote import ShardCompletions

Merged = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]
_T = TypeVar("_T")


class CapacityRetryPasses:
    """A blocking run's retry budget and the passes spent per shard index."""

    def __init__(self, limit: int, indexes: Iterable[int]) -> None:
        self.limit = limit
        self.number = 0
        self.counts = {str(index): 0 for index in indexes}
        # Each worker owns its index until its future completes. Both the
        # early offer and the next pass can then use the same submitted ID.
        self.refused: dict[int, tuple[str, BatchError, BatchConfig]] = {}

    def begin(self, refused: Collection[int], sleep: Callable[[float], None]) -> None:
        from ._broken_pipe import print_diagnostic
        from .sim_set import CAPACITY_RETRY_BACKOFF_S

        sleep(CAPACITY_RETRY_BACKOFF_S * 2**self.number)
        self.number += 1
        print_diagnostic(
            f"klt sim: capacity retry pass {self.number} of {self.limit} "
            f"for {len(refused)} shard(s)"
        )
        for index in refused:
            self.counts[str(index)] += 1

    def refusal_notice(self) -> str:
        if self.number < self.limit:
            return (
                ", will retry with backoff unless interrupted "
                "or the runner version is refused"
            )
        return ", no further capacity retry pass this run"


class CornerRetryPasses(CapacityRetryPasses):
    """First attempts take slots without waiting. Retries need a free slot."""

    def __init__(
        self, config: BatchConfig, indexes: Iterable[int], attach_only: bool
    ) -> None:
        super().__init__(0 if attach_only else config.capacity_retries, indexes)
        self.config = config
        self.slots = JobSlots(config.max_concurrent_jobs)
        self._paid: dict[int, str] = {}  # jobs whose launch may have succeeded
        self.deferred: set[int] = set()

    def can_reoffer(self) -> bool:
        return self.number < self.limit and self.config.max_concurrent_jobs != 1

    def report_deferred(self) -> None:
        """After early offers, print only this pass's last outstanding reasons."""
        from .sim_batch import _progress

        for index in sorted(self.deferred.intersection(self.refused)):
            job, error, _ = self.refused[index]
            detail = one_line_reason(_provisioner_reason(error))
            _progress(
                f"klt sim: shard {index} ({job}): last capacity refusal -- {detail}"
            )
        self.deferred.clear()

    def phase(self, index: int, state: str, job_id: str) -> None:
        if state in ("launching", "launched"):
            self._paid[index] = job_id
        elif state in ("launch_refused", "launch_skipped"):
            self._paid.pop(index, None)

    def settle(self, index: int, result: Merged | None) -> None:
        """As a worker ends, release its slot unless its job may still run: a
        poll can give up on a job that is still live."""
        job_id = self._paid.pop(index, None)
        environment = result[2] if result is not None else None
        ended = (environment or {}).get("state") in BATCH_TERMINAL_STATES

        def keep() -> bool:
            if job_id is None or ended or not self.limit:
                return False
            # Without a cap there is no slot to keep, so no status to read.
            capped = self.config.max_concurrent_jobs is not None
            return capped and job_keeps_slot(self.config, job_id)

        self.slots.release(keep)

    def held_result(
        self, fleet: _BatchFleetRun, index: int, points: list[CornerPoint]
    ) -> Merged:
        """Keep the original refusal when there is no slot for a retry."""
        _, refusal, _ = self.refused[index]
        note = (
            f"; not launched again: batch.max_concurrent_jobs = "
            f"{self.config.max_concurrent_jobs} is taken by job(s) that may still "
            "be running; run --resume once they have ended"
        )
        return refused_shard_result(points, fleet.measurements_spec, refusal, note)


@dataclass
class _Offer:
    """A shard's next timer or headroom check. No worker or job slot is
    occupied until the entire backoff completes."""

    tally: CapacityWaitTally
    delays: Iterator[float]
    due: float = 0
    slept: float = 0

    def advance(self) -> bool:
        """True when ready to launch. Exclude inventory reads from slept time."""
        from . import sim_batch

        delay = next(self.delays, None)
        if delay is None:
            return True
        self.due = sim_batch.time.monotonic() + delay
        self.slept += delay
        return False


def _offer(
    watch: _CapacityWatch, job: str, exc: BatchError, config: BatchConfig
) -> _Offer:
    from . import sim_batch

    tally = watch.history.tally(job)
    delay = sim_batch._capacity_backoff_s(
        tally.attempts, sim_batch.random.random, config.capacity_backoff_cap_s
    )
    wait = HeadroomWait(
        config,
        # A split dispatch handles signals without raising. Tie the status
        # command to its stop scope, just like a job transfer.
        launch_process.stoppable_transfers(job)(sim_batch._run_subprocess),
        sim_batch.time.sleep,
        sim_batch.time.monotonic,
        abort=partial(launch_process.refuse_if_stopped, job),
    )
    offer = _Offer(tally, wait.delays(exc, delay))
    offer.advance()
    return offer


def completions(
    pool: ThreadPoolExecutor,
    by_future: dict[Future[_T], int],
    *,
    watch: _CapacityWatch,
    cap: int | None,
    stopped: Callable[[], bool],
    retry: Callable[[int], _T],
    reserve: Callable[[int], bool],
) -> Iterator[Future[_T]]:
    """Yield each attempt and replace only refused futures, by shard index.

    All first attempts are submitted before entry. Even queued ones count
    against the cap here, so they always take precedence. Only a launched,
    uncollected sibling keeps offers alive. Refusals cannot sustain one
    another, and a completion wakes the dispatcher even during long backoff.
    """
    from . import sim_batch

    passes = watch.passes
    if passes is None or passes.number >= passes.limit or cap == 1:
        yield from by_future
        return
    active = set(by_future)
    workers = cap or len(active)
    waiting: dict[Future[_T], _Offer] = {}
    while active:
        timeout = None
        if waiting and len(active) < workers and not stopped():
            previous = min(waiting, key=lambda f: waiting[f].due)
            offer = waiting[previous]
            left = offer.due - sim_batch.time.monotonic()
            if left <= 0 and watch.running():
                # The headroom read can outlast the last collector.
                if not offer.advance() or stopped():
                    continue
                if watch.reoffer(partial(reserve, len(active))):
                    del waiting[previous]
                    offer.tally.slept(offer.slept)
                    future = pool.submit(retry, by_future[previous])
                    by_future[future] = by_future.pop(previous)
                    active.add(future)
                    continue
                # A kept slot outlives its worker. Keep the offer due until a
                # completion can free a real slot.
            else:
                # Launch and stop notifications need not finish a future.
                timeout = min(1.0, left) if left > 0 else 1.0
        done, active = futures.wait(
            active, timeout=timeout, return_when=futures.FIRST_COMPLETED
        )
        for future in done:
            yield future
            index = by_future[future]
            refusal = passes.refused.get(index)
            if refusal is not None and future.exception() is None:
                waiting[future] = _offer(watch, *refusal)


def corner_completions(
    fleet: _BatchFleetRun, shards: list[list[CornerPoint]]
) -> ShardCompletions | None:
    if not fleet.passes.can_reoffer():
        return None

    def retry(index: int) -> Merged:
        return fleet.retry_shard_points(shards[index], early=True)

    return partial(
        completions,
        watch=fleet.watch,
        cap=fleet.config.max_concurrent_jobs,
        stopped=lambda: (
            fleet.abort.is_set() or fleet.version_refusal.message is not None
        ),
        retry=launch_process.scoped(retry),
        reserve=fleet.passes.slots.reserve_spare,
    )


def _provisioner_reason(error: BatchError) -> str:
    return error.provisioner_reason or error.detail


def record_refusal(
    fleet: _BatchFleetRun, index: int, job_id: str, error: BatchError, *, early: bool
) -> None:
    """Keep the final launch error before the shard diagnostic adds probe results."""
    from .sim_batch_shard_map import LAST_REFUSAL

    reason: str | None = _provisioner_reason(error)
    manifest = fleet.manifest
    if manifest is not None:
        key = str(index)
        with manifest._lock:
            row = manifest._entries.get(key, manifest.prior.get(key))
            if row and row["job_id"] == job_id and row.get("state") == "submitted":
                manifest._entries[key] = {**row, LAST_REFUSAL: reason}
                manifest._flush_locked()
    # A blocking attach reports refusals too, even though its watch has no passes.
    fleet.passes.refused[index] = job_id, error, fleet.config
    if fleet.passes.can_reoffer():
        fleet.passes.deferred.add(index)
        reason = None
    fleet.watch.launch_abandoned(
        index, job_id, error, fleet.config, early=early, detail=reason
    )


def with_refusals(
    environment: dict[str, Any] | None, fleet: _BatchFleetRun
) -> dict[str, Any] | None:
    """Report only jobs still refused after dispatch, including a blocking attach."""
    fleet.passes.report_deferred()
    refused = fleet.passes.refused
    if not refused:
        return environment
    return {
        **(environment or {}),
        "capacity_refusals": [
            {"index": index, "job_id": job, "reason": _provisioner_reason(error)}
            for index, (job, error, _) in sorted(refused.items())
        ],
    }


def refused_shard_result(
    points: list[CornerPoint],
    measurements_spec: list[dict[str, Any]],
    error: BatchError,
    budget_note: str,
) -> Merged:
    """Keep the capacity refusal structured through either shard merge pass.

    The shard is still lost to this invocation until a later pass recovers it.
    A batch-set can use the cause to withdraw the queued job before resubmitting.
    """
    reason = f"shard lost: {error}{budget_note} [{error.code}]"
    corners = [_lost_shard_corner(p, measurements_spec, reason) for p in points]
    for corner in corners:
        corner["diagnostics"][0]["cause_code"] = error.code
    return corners, None, None


def retry_capacity_refused(
    fleet: _BatchFleetRun,
    shards: list[list[CornerPoint]],
    merged: Merged,
) -> Merged:
    """Merge each retry pass into the original shard results."""
    from . import sim_batch

    passes = fleet.passes
    corners, engine_version, environment = merged
    environment = {**(environment or {}), "capacity_retry_passes": passes.counts}
    if not passes.refused or passes.limit == 0:
        return corners, engine_version, environment
    offsets = list(accumulate(map(len, shards), initial=0))
    fleet_entries: list[dict[str, Any] | None] = (
        list(environment["fleet"]) if "fleet" in environment else [None] * len(shards)
    )
    while passes.number < passes.limit and passes.refused and not fleet.abort.is_set():
        message = fleet.version_refusal.message
        if message is not None or passes.slots.exhausted():
            for index in passes.refused:
                corners[offsets[index] : offsets[index + 1]] = (
                    held_back_corners(shards[index], fleet.measurements_spec, message)
                    if message is not None
                    else passes.held_result(fleet, index, shards[index])[0]
                )
            break
        try:
            passes.report_deferred()
            passes.begin(passes.refused, fleet.abortable_sleep)
            refused = sorted(passes.refused)
            fleet.started = sim_batch.time.monotonic()
            fleet.budget_spent.clear()
            fleet.watch.start_retry_pass(refused)
            outcomes = _run_pass(
                fleet, shards, refused, fleet.config.max_concurrent_jobs
            )
        except (KeyboardInterrupt, BatchClientInterrupted) as exc:
            fleet.on_interrupt(exc)
            break
        for index in refused:
            result, error = outcomes[index]
            lo, hi = offsets[index], offsets[index + 1]
            if result is None:
                corners[lo:hi] = [
                    _lost_shard_corner(
                        p, fleet.measurements_spec, f"shard lost: {error}"
                    )
                    for p in shards[index]
                ]
                continue
            shard_corners, shard_engine, shard_remote = result
            corners[lo:hi] = shard_corners
            fleet_entries[index] = shard_remote
            if shard_engine is not None and engine_version is None:
                engine_version = shard_engine
    if any(entry is not None for entry in fleet_entries):
        environment["fleet"] = fleet_entries
    return corners, engine_version, environment


def _run_pass(
    fleet: _BatchFleetRun,
    shards: list[list[CornerPoint]],
    refused: list[int],
    max_concurrent: int | None,
) -> dict[int, tuple[Any, str | None]]:
    workers = max(1, len(refused))
    if max_concurrent is not None:
        workers = min(workers, max(1, max_concurrent))
    outcomes: dict[int, tuple[Any, str | None]] = {}

    def run(index: int) -> Merged:
        if fleet.passes.slots.acquire():
            return fleet.retry_shard_points(shards[index])
        fleet.watch.finished(index)
        return fleet.passes.held_result(fleet, index, shards[index])

    with ThreadPoolExecutor(max_workers=workers) as pool:
        retry = launch_process.scoped(run)
        by_future = {pool.submit(retry, i): i for i in refused}
        complete = corner_completions(fleet, shards)
        try:
            for future in complete(pool, by_future) if complete else by_future:
                outcomes[by_future[future]] = _outcome(future)
        except (KeyboardInterrupt, BatchClientInterrupted):
            # An interrupted pass contributes nothing: ``outcomes`` is dropped
            # with this frame and the caller skips the splice, so the shards
            # this pass was retrying keep their ``lost_shard`` entries and stay
            # resumable. The caller records the interrupt.
            fleet.abort.set()
            raise
    return outcomes


def _outcome(future: Future[Any]) -> tuple[Any, str | None]:
    try:
        return future.result(), None
    except Exception as exc:  # "shard never returned"
        return None, str(exc)


def _settle_interrupted_wave(
    wave: list[DeckJob],
    futures: dict[int, Future[ShardOutcome]],
    results: dict[int, ShardOutcome],
    run_one: Callable[[DeckJob, bool], ShardOutcome],
) -> None:
    """Drain active collectors and retain prior outcomes for unstarted retries."""
    for queued in futures.values():
        queued.cancel()
    for job in wave:
        future = futures.get(job.index)
        if future is not None and not future.cancelled():
            results[job.index] = future.result()
        elif job.index not in results:
            # The dispatch guard produces an interrupted outcome without uploading.
            results[job.index] = run_one(job, False)


def run_deck_waves(
    prepared: list[DeckJob],
    run_one: Callable[[DeckJob, bool], ShardOutcome],
    passes: CapacityRetryPasses,
    refusal: RunnerVersionRefusal,
    watch: _CapacityWatch,
    interrupted: Event,
    slots: JobSlots,
) -> dict[int, ShardOutcome]:
    """Offer refused jobs in spare slots, then retry under fresh budgets."""
    from . import sim_batch

    jobs = {job.index: job for job in prepared}
    cap = prepared[0].config.max_concurrent_jobs or len(prepared)

    def stopped() -> bool:
        return bool(
            refusal.message or interrupted.is_set() or launch_process.stop_requested()
        )

    with ThreadPoolExecutor(max_workers=max(1, min(cap, len(prepared)))) as pool:
        results: dict[int, ShardOutcome] = {}
        wave = prepared
        while wave:
            futures: dict[Future[ShardOutcome], int] = {}
            try:
                if results:
                    indices = [j.index for j in wave]
                    passes.begin(indices, watch.sleep or sim_batch.time.sleep)
                    watch.start_retry_pass(indices)
                for job in wave:
                    futures[pool.submit(run_one, job, False)] = job.index
                for future in completions(
                    pool,
                    futures,
                    watch=watch,
                    cap=cap,
                    stopped=stopped,
                    retry=lambda i: run_one(jobs[i], True),
                    reserve=slots.reserve_spare,
                ):
                    results[futures[future]] = future.result()
            except (KeyboardInterrupt, BatchClientInterrupted):
                interrupted.set()
                _settle_interrupted_wave(
                    wave, {i: f for f, i in futures.items()}, results, run_one
                )
                break
            if passes.number >= passes.limit or stopped():
                break
            wave = [j for j in prepared if j.index in passes.refused]
    return {i: results[i] for i in jobs}
