"""Bounded in-invocation retry of capacity-refused shards (issue #5567).

A sharded ``klt sim --backend batch`` request that exhausts
``--wait-for-capacity`` on some shards reports those shards lost
(``lost_shard`` / ``batch_no_capacity``). ``--capacity-retries N`` -- the
single-request twin of ``--batch-set``'s member retry (#3520) -- makes up to
``N`` further passes over exactly those shards, *after* every sibling has
reached a terminal outcome (the condition the refusal clears on), with
doubling backoff between passes and a fresh capacity-wait budget per pass.
The recovered shards are spliced over their lost entries by shard index, so
the report is that of a run that never lost them. Shards lost for any other
reason are never retried. A ``--batch-set`` that closed the member ends the
passes: a shard it bars from launching keeps its recorded refusal (#12638).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from itertools import accumulate
from typing import TYPE_CHECKING, Any

from . import sim_batch_launch_process as launch_process
from .sim_batch_contract import BatchClientInterrupted, BatchError
from .sim_batch_observer import admit_dispatch
from .sim_batch_runner_version import held_back_corners
from .sim_errors import ShardDispatchClosed
from .sim_remote import _lost_shard_corner

if TYPE_CHECKING:
    from .sim import CornerPoint
    from .sim_batch import _BatchFleetRun

Merged = tuple[list[dict[str, Any]], str | None, dict[str, Any] | None]


class CapacityRetryPasses:
    """A blocking run's retry budget and the passes spent per shard index."""

    def __init__(self, limit: int, indexes: Iterable[int]) -> None:
        self.limit = limit
        self.number = 0
        self.counts = {str(index): 0 for index in indexes}
        self.refusals: dict[int, dict[str, Any]] = {}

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
                ", will retry after the other shards finish unless interrupted "
                "or the runner version is refused"
            )
        return ", no further capacity retry pass this run"


def record_refusal(
    fleet: _BatchFleetRun, index: int, job_id: str, error: BatchError
) -> None:
    """Keep the final launch error before the shard diagnostic adds probe results."""
    from .sim_batch_shard_map import LAST_REFUSAL

    reason = error.provisioner_reason or error.detail
    fleet.passes.refusals[index] = {"index": index, "job_id": job_id, "reason": reason}
    manifest = fleet.manifest
    if manifest is not None:
        key = str(index)
        with manifest._lock:
            row = manifest._entries.get(key, manifest.prior.get(key))
            if row and row["job_id"] == job_id and row.get("state") == "submitted":
                manifest._entries[key] = {**row, LAST_REFUSAL: reason}
                manifest._flush_locked()
    fleet.watch.launch_abandoned(index, job_id, error, fleet.config, detail=reason)


def with_refusals(
    environment: dict[str, Any] | None, fleet: _BatchFleetRun
) -> dict[str, Any] | None:
    """Report only jobs still refused after dispatch, including a blocking attach."""
    latest = fleet.passes.refusals
    refused = sorted(fleet.capacity_refused.intersection(latest))
    if not refused:
        return environment
    return {
        **(environment or {}),
        "capacity_refusals": [latest[i] for i in refused],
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
    """Run up to ``retries`` retry passes and return the re-merged
    ``(corners, engine_version, remote_environment)``."""
    from . import sim_batch

    passes = fleet.passes
    corners, engine_version, environment = merged
    environment = {**(environment or {}), "capacity_retry_passes": passes.counts}
    if not fleet.capacity_refused or passes.limit == 0:
        return corners, engine_version, environment
    offsets = list(accumulate(map(len, shards), initial=0))
    fleet_entries: list[dict[str, Any] | None] = (
        list(environment["fleet"]) if "fleet" in environment else [None] * len(shards)
    )
    while (
        passes.number < passes.limit
        and fleet.capacity_refused
        and not fleet.abort.is_set()
        and _dispatch_open()
    ):
        message = fleet.version_refusal.message
        if message is not None:
            for index in fleet.capacity_refused:
                corners[offsets[index] : offsets[index + 1]] = held_back_corners(
                    shards[index], fleet.measurements_spec, message
                )
            break
        try:
            passes.begin(fleet.capacity_refused, fleet.abortable_sleep)
            refused = sorted(fleet.capacity_refused)
            fleet.started = sim_batch.time.monotonic()
            fleet.budget_spent.clear()
            fleet.watch.start_retry_pass(refused)
            outcomes = _run_pass(
                fleet, shards, refused, fleet.config.max_concurrent_jobs
            )
        except (KeyboardInterrupt, BatchClientInterrupted) as exc:
            fleet.on_interrupt(exc)
            break
        for index, (result, error) in outcomes.items():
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


def _dispatch_open() -> bool:
    """Whether a batch set, if any, still lets this member launch a job."""
    try:
        admit_dispatch()
    except ShardDispatchClosed:
        return False
    return True


def _run_pass(
    fleet: _BatchFleetRun,
    shards: list[list[CornerPoint]],
    refused: list[int],
    max_concurrent: int | None,
) -> dict[int, tuple[Any, str | None]]:
    workers = max(1, len(refused))
    if max_concurrent is not None:
        workers = min(workers, max(1, max_concurrent))
    futures: dict[int, Future[Any]] = {}
    outcomes: dict[int, tuple[Any, str | None]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index in refused:
            retry = launch_process.scoped(fleet.retry_shard_points)
            futures[index] = pool.submit(retry, shards[index])
        try:
            for index, future in futures.items():
                with contextlib.suppress(ShardDispatchClosed):  # never launched
                    outcomes[index] = _outcome(future)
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
    except ShardDispatchClosed:
        raise
    except Exception as exc:  # "shard never returned"
        return None, str(exc)
