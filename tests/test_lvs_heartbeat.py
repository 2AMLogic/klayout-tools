"""Lifecycle of the stderr heartbeat between LVS compare passes."""

import math
import threading
from contextlib import nullcontext

import pytest

from klayout_tools import lvs_timeout


@pytest.mark.parametrize("raise_in_body", [False, True], ids=["normal", "exception"])
def test_heartbeat_joins_responsive_worker(monkeypatch, raise_in_body):
    heartbeat = lvs_timeout.heartbeat({})
    worker = heartbeat._thread
    real_join = worker.join
    timeouts = []

    def record_join(timeout=None):
        timeouts.append(timeout)
        real_join(timeout)

    monkeypatch.setattr(worker, "join", record_join)
    expected = (
        pytest.raises(ValueError, match="compare failed")
        if raise_in_body
        else nullcontext()
    )
    with expected, heartbeat:
        if raise_in_body:
            raise ValueError("compare failed")

    assert len(timeouts) == 1
    timeout = timeouts[0]
    assert timeout is not None and 0 < timeout < math.inf
    assert not worker.is_alive()


def test_heartbeat_returns_while_stderr_write_is_blocked(monkeypatch):
    writing = threading.Event()
    release = threading.Event()

    def blocked_beat(started, context):
        writing.set()
        release.wait(5)  # Watchdog so an unbounded join fails instead of hanging.

    monkeypatch.setattr(lvs_timeout, "_beat", blocked_beat)
    monkeypatch.setattr(lvs_timeout, "HEARTBEAT_INTERVAL_S", 0.001)
    heartbeat = lvs_timeout.heartbeat({})
    try:
        with heartbeat:
            assert writing.wait(5)
        assert heartbeat._stop.is_set()
        assert heartbeat._thread.is_alive()
    finally:
        heartbeat._stop.set()
        release.set()
        heartbeat._thread.join(5)
    assert not heartbeat._thread.is_alive()
