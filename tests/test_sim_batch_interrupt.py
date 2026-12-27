"""What raises the client's interrupt in ``klt sim``'s ``batch`` backend
(issue #11274): the abort check, the abortable sleep and the signal handler."""

from __future__ import annotations

import signal
import threading

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_launch_process as launch_process
from klayout_tools.sim_batch_contract import BatchClientInterrupted
from klayout_tools.sim_batch_interrupt import (
    _client_interrupted,
    _raise_client_interrupted,
)
from test_sim_batch import _FakeClock, _SbTime


def test_an_unaborted_run_sleeps_in_slices_and_an_aborted_one_is_interrupted(
    monkeypatch,
):
    clock = _FakeClock()
    monkeypatch.setattr(sb, "time", _SbTime(clock))
    abort = threading.Event()
    assert _client_interrupted(abort) is None
    assert sb._abortable_sleep(abort)(2.5) is None
    assert clock.sleeps == [1.0, 1.0, 0.5]

    abort.set()
    with pytest.raises(BatchClientInterrupted) as interrupted:
        sb._abortable_sleep(abort)(2.5)
    assert interrupted.value.code == sb.BATCH_INTERRUPTED_CODE
    assert clock.sleeps == [1.0, 1.0, 0.5]  # nothing slept once aborted
    with pytest.raises(BatchClientInterrupted):
        _client_interrupted(abort)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_the_signal_handler_names_the_signal(signum):
    with pytest.raises(BatchClientInterrupted) as interrupted:
        _raise_client_interrupted(signum, None)
    assert interrupted.value.signum == signum
    assert signal.Signals(signum).name in str(interrupted.value)


def test_a_handled_signal_interrupts_shards_before_the_run_is_aborted():
    """Issue #11158: the handler latches the stop, so a sleeping or gate-queued
    shard is interrupted without waiting for the run's ``abort``. The latch
    ends with its run."""
    abort = threading.Event()
    with launch_process.stop_scope():
        with pytest.raises(BatchClientInterrupted):
            _raise_client_interrupted(signal.SIGTERM, None)
        assert launch_process.stop_requested()
        with pytest.raises(BatchClientInterrupted):
            _client_interrupted(abort)
    assert not launch_process.stop_requested()
    _client_interrupted(abort)
