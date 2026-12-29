"""Synchronisation of the retained-job watcher and the batch-set scheduler."""

import threading
from unittest.mock import Mock

from klayout_tools import sim_batch
from klayout_tools.sim_set_slot_watch import watch_held_slot
from klayout_tools.sim_set_tracker import _ShardTracker


def test_slot_watch_releases_scheduler_lock_and_stops_when_queue_drains(monkeypatch):
    condition = threading.Condition(threading.Lock())
    stop = threading.Event()
    fleet = object()
    tracker = Mock(spec=_ShardTracker)
    tracker.unfinished_snapshot.return_value = (fleet, {"first": {}, "second": {}})

    def read_status(config, job_id, run):
        assert config is fleet
        assert job_id == "first"
        assert condition.acquire(blocking=False)
        try:
            # The scheduler can admit a different slot and drain the queue
            # while this abandoned member still has a fleet read in progress.
            stop.set()
        finally:
            condition.release()
        return {"state": "cancelled"}

    monkeypatch.setattr(sim_batch, "_read_status", read_status)

    watch_held_slot(
        tracker,
        condition=condition,
        stop=stop,
        poll_interval_s=1,
        slot_is_held=lambda: True,
    )

    tracker.on_state.assert_called_once_with("first", "cancelled")
