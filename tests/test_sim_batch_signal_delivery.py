"""When ``klt sim`` raises a caught SIGINT/SIGTERM around a batch launch
(issue #12145): not part-way through a change of record, but at once during
the fleet reads that record nothing.
"""

from __future__ import annotations

import signal

import pytest

from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools.sim_batch_attach_probe import UnlaunchedJob
from klayout_tools.sim_batch_contract import BatchClientInterrupted


def test_a_held_signal_is_raised_when_the_block_ends():
    reached = []
    with (
        pytest.raises(BatchClientInterrupted, match="stopped by SIGTERM"),
        launch_process.interrupts(lambda name: f"stopped by {name}", "job-1"),
    ):
        with launch_process.signals_held():
            signal.raise_signal(signal.SIGTERM)
            assert launch_process.stop_requested()  # the stop is not held back
            reached.append("held")
        reached.append("past the block")
    assert reached == ["held"]


def test_a_signal_during_the_reads_before_a_launch_is_not_held(monkeypatch):
    """A resumed job's fleet reads can take minutes and record nothing."""
    notified, reached = [], []
    job = UnlaunchedJob(
        None,
        "job-1",
        None,
        confirm_queued=False,
        record=("unused", None),
        notify=notified.append,
        client_abort=None,
    )

    def read():
        signal.raise_signal(signal.SIGTERM)
        reached.append("the read went on")

    monkeypatch.setattr(job, "check_allocation", read)
    with (
        pytest.raises(BatchClientInterrupted),
        launch_process.interrupts(lambda name: name, "job-1"),
        launch_process.signals_held(),
    ):
        job.on_phase("launching")
    assert reached == [] and notified == []
