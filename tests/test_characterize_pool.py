"""Batch-backend per-cell concurrency for ``klt characterize`` (issue #5351).

Helpers only -- no simulator. Lives apart from ``test_characterize.py`` so
that file stays under its file-size ratchet.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any
from unittest.mock import patch

import pytest

from klayout_tools import characterize, characterize_pool


def test_batch_pool_size_only_parallel_for_multi_cell_batch(monkeypatch):
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    size = characterize_pool.batch_pool_size
    wait = {"batch": {"capacity_wait_s": 600}}
    assert size(1, "batch", wait) == 1
    assert size(8, "local", wait) == 1
    assert size(8, None, wait) == 1
    assert size(8, "batch", wait) == characterize_pool.BATCH_CELL_CONCURRENCY
    assert size(2, None, {"backend": "batch", **wait}) == 2
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")
    assert size(3, None, wait) == 3


def test_batch_pool_size_serial_without_capacity_wait(monkeypatch):
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    size = characterize_pool.batch_pool_size
    assert size(8, "batch", {}) == 1
    assert size(8, "batch", {"batch": {}}) == 1
    assert size(8, "batch", {"batch": {"capacity_wait_s": 0}}) == 1


def test_batch_pool_size_cli_capacity_wait_enables_pool(monkeypatch):
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    size = characterize_pool.batch_pool_size
    assert size(8, "batch", {}, 600) == characterize_pool.BATCH_CELL_CONCURRENCY
    assert size(8, "batch", {}, 0) == 1
    assert size(8, "local", {}, 600) == 1


def test_run_cells_serial_off_batch(monkeypatch):
    monkeypatch.delenv("KLT_SIM_BACKEND", raising=False)
    order = []

    def run_one(i):
        order.append(i)
        return {"i": i}

    out = characterize_pool.run_cells(run_one, 3, "local", {})
    assert [r["i"] for r in out] == [0, 1, 2]
    assert order == [0, 1, 2]


def test_run_cells_concurrently_overlaps_and_keeps_order():
    lock = threading.Lock()
    active = peak = 0

    def run_one(i):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with lock:
            active -= 1
        return {"i": i}

    out = characterize_pool.run_cells_concurrently(run_one, 8, 4)
    assert [r["i"] for r in out] == list(range(8))
    assert peak == 4


def _complete_future(
    future: Future[dict[str, Any]],
    fn: Callable[[int], dict[str, Any]],
    index: int,
) -> None:
    try:
        result = fn(index)
    except BaseException as exc:
        future.set_exception(exc)
    else:
        future.set_result(result)


class _ControlledExecutor:
    def __init__(
        self,
        max_workers: int,
        *,
        immediate: set[int],
        running: set[int],
    ) -> None:
        self.max_workers = max_workers
        self._immediate = immediate
        self._running_indices = running
        self.futures: list[Future[dict[str, Any]]] = []
        self._running: list[
            tuple[int, Callable[[int], dict[str, Any]], Future[dict[str, Any]]]
        ] = []
        self._queued: list[
            tuple[int, Callable[[int], dict[str, Any]], Future[dict[str, Any]]]
        ] = []
        self.running_at_shutdown: list[int] = []
        self.cancelled_at_shutdown: list[int] = []

    def __enter__(self) -> _ControlledExecutor:
        return self

    def submit(
        self, fn: Callable[[int], dict[str, Any]], index: int
    ) -> Future[dict[str, Any]]:
        future: Future[dict[str, Any]] = Future()
        self.futures.append(future)
        if index in self._immediate:
            assert future.set_running_or_notify_cancel()
            _complete_future(future, fn, index)
        elif index in self._running_indices:
            assert future.set_running_or_notify_cancel()
            self._running.append((index, fn, future))
        else:
            self._queued.append((index, fn, future))
        return future

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> bool:
        self.running_at_shutdown = [
            index for index, _, future in self._running if future.running()
        ]
        self.cancelled_at_shutdown = [
            index for index, future in enumerate(self.futures) if future.cancelled()
        ]
        for index, fn, future in self._running:
            _complete_future(future, fn, index)
        for index, fn, future in self._queued:
            if future.set_running_or_notify_cancel():
                _complete_future(future, fn, index)
        return False


def test_run_cells_concurrently_failure_cancels_pending_and_lowest_index_wins():
    started: list[int] = []
    executors: list[_ControlledExecutor] = []

    def make_executor(max_workers: int) -> _ControlledExecutor:
        executor = _ControlledExecutor(
            max_workers=max_workers,
            immediate={2},
            running={0, 1},
        )
        executors.append(executor)
        return executor

    def run_one(i: int) -> dict[str, Any]:
        started.append(i)
        if i == 2:
            raise characterize.CharacterizeError("cell 'c2': boom")
        if i == 1:
            raise characterize.CharacterizeError("cell 'c1': boom")
        return {"i": i}

    with patch.object(characterize_pool, "ThreadPoolExecutor", make_executor):
        with pytest.raises(characterize.CharacterizeError, match="cell 'c1'"):
            characterize_pool.run_cells_concurrently(run_one, 6, 3)

    assert len(executors) == 1
    executor = executors[0]
    assert executor.max_workers == 3
    assert executor.running_at_shutdown == [0, 1]
    assert executor.cancelled_at_shutdown == [3, 4, 5]
    assert [future.cancelled() for future in executor.futures] == [
        False,
        False,
        False,
        True,
        True,
        True,
    ]
    assert sorted(started) == [0, 1, 2]
