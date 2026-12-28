"""The heartbeat a native call holding the interpreter lock still gets
(issue #11647).

``StageTimer`` reports from a thread, which cannot run while KLayout holds
the interpreter lock -- for the whole of ``NetlistComparer.compare()``. On
a descriptor stream a forked child writes the stage's ``still running`` line
once the thread has been silent too long. ``ctypes.PyDLL`` calls a C function
with the lock held, which stands in for such a call without a netlist.
"""

from __future__ import annotations

import ctypes
import io
import json
import os
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from klayout_tools import _stall_heartbeat as stall_heartbeat
from klayout_tools import lvs_timeout
from klayout_tools._stall_heartbeat import ACK_TIMEOUT_S, Stall
from klayout_tools.extract_progress import (
    StageTimer,
    active_timer,
    heartbeat_paused,
    stage,
)

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs fork")

#: Seconds the C call holds the interpreter lock: past the stall threshold
#: with room for several heartbeats at the interval the tests use.
_HOLD_S = 2
_INTERVAL_S = 0.2
_STALL_S = 1.0  # `_stall_heartbeat.MIN_STALL_S`: longer than 3 intervals here
#: A pid no process has: above the default pid maximum.
_NO_SUCH_PID = 2**22 + 7


def _hold_gil(seconds: int) -> None:
    ctypes.PyDLL(None).sleep(seconds)


class Counting(StageTimer):
    """Records every line this process writes through the timer; a line the
    forked heartbeat writes is not among them."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.written: list[str] = []

    def _emit(self, message):
        super()._emit(message)
        self.written.append(f"{self._label}: {message}")


@posix_only
def test_a_held_lock_still_gets_a_heartbeat_naming_the_stage(capfd):
    timer = Counting(progress=True, heartbeat_s=_INTERVAL_S, label="klt lvs")
    with active_timer(timer), stage("compare"), heartbeat_paused():
        # The thread is stopped for the block, as for the native compare.
        _hold_gil(_HOLD_S)
    lines = capfd.readouterr().err.splitlines()

    assert timer.written[0] == "klt lvs: compare started (0s total)"
    assert timer.written[-1] == lines[-1]
    assert lines[-1].startswith("klt lvs: compare finished in ")
    assert len(timer.written) == 2  # the thread was paused: every beat is the child's
    beats = lines[1:-1]
    assert len(beats) >= 3
    # The first line waits for the thread's silence to be a stall, then one
    # comes per interval; none lands after the stage's `finished` line.
    assert beats[0].startswith("klt lvs: compare still running (1s in stage")
    assert all(line.startswith("klt lvs: compare still running (") for line in beats)


@posix_only
def test_a_held_lock_with_the_thread_running_gets_the_same_lines(capfd):
    timer = Counting(progress="heartbeat", heartbeat_s=_INTERVAL_S, label="klt lvs")
    with active_timer(timer), stage("compare"):
        _hold_gil(_HOLD_S)
    lines = capfd.readouterr().err.splitlines()

    assert lines and all(
        line.startswith("klt lvs: compare still running (") for line in lines
    )
    # The thread could not run for the hold: most lines are the child's.
    assert len(lines) - len(timer.written) >= 3


@posix_only
def test_an_in_memory_stream_keeps_the_thread_alone():
    stream = io.StringIO()
    timer = StageTimer(progress=True, heartbeat_s=_INTERVAL_S, stream=stream)

    with active_timer(timer), stage("compare"):
        assert timer._stall is None
        _hold_gil(1)

    lines = stream.getvalue().splitlines()
    assert lines[0] == "klt extract: compare started (0s total)"
    assert lines[-1].startswith("klt extract: compare finished in ")
    # Nothing but the thread could write, and it could not until the hold
    # ended: at most its one line from right after it got the lock back.
    assert len(lines[1:-1]) <= 1


@posix_only
def test_a_stage_the_thread_reports_stays_the_thread_s_alone(capfd):
    """Thread beats report to the child, which then never writes a line."""
    timer = Counting(progress=True, heartbeat_s=_INTERVAL_S, label="klt lvs")
    with active_timer(timer), stage("compare"):
        time.sleep(1.5)
    lines = capfd.readouterr().err.splitlines()

    assert len(lines) >= 5
    assert lines == timer.written


@posix_only
def test_a_block_that_reports_itself_keeps_the_forked_heartbeat_quiet(
    capfd, monkeypatch
):
    """`options.compare_timeout_s` writes its own line from the waiting
    parent; that line reports for the stage, so no second one comes."""
    monkeypatch.setattr(lvs_timeout, "HEARTBEAT_INTERVAL_S", _INTERVAL_S)
    timer = Counting(progress=True, heartbeat_s=_INTERVAL_S, label="klt lvs")
    with active_timer(timer), stage("compare"):
        lvs_timeout.run_with_deadline(lambda: not time.sleep(1.5), 10, {"cell": "TOP"})
    lines = capfd.readouterr().err.splitlines()

    own = [line for line in lines if line.startswith("klt lvs: comparing netlists")]
    assert len(own) >= 2
    assert not [line for line in lines if "still running" in line]
    assert [line for line in lines if line not in own] == timer.written


@posix_only
def test_the_child_is_reaped_when_the_timer_closes():
    timer = StageTimer(progress="heartbeat", heartbeat_s=_INTERVAL_S)
    timer.start()
    pid = timer._stall._pid
    assert os.waitpid(pid, os.WNOHANG) == (0, 0)  # alive, not a zombie yet

    timer.close()

    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@posix_only
def test_a_child_that_vanishes_is_not_waited_for_again():
    """A close acknowledges with the child before `finished`; a child that
    cannot answer costs one bounded wait and is dropped, not asked again."""
    timer = StageTimer(progress=True, heartbeat_s=_INTERVAL_S)
    timer.start()
    os.kill(timer._stall._pid, 9)
    os.waitpid(timer._stall._pid, 0)
    started = time.monotonic()

    with active_timer(timer), stage("compare"):
        pass
    first = time.monotonic() - started

    assert timer._stall is None
    timer.close()
    assert first < 2 * ACK_TIMEOUT_S + _INTERVAL_S


@posix_only
def test_the_child_stops_once_its_parent_is_gone():
    """A parent killed without closing its timer leaves no heartbeat behind."""
    script = textwrap.dedent(
        """
        import os
        from klayout_tools.extract_progress import StageTimer, active_timer, stage

        timer = StageTimer(progress="heartbeat", heartbeat_s=0.05)
        timer.start()
        with active_timer(timer), stage("compare"):
            print(timer._stall._pid, flush=True)
            os._exit(3)  # no close: the child is on its own
        """
    )
    run = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    pid = int(run.stdout)

    assert run.returncode == 3
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, 9)
    pytest.fail("the heartbeat child outlived its parent")


@posix_only
def test_the_child_loop_reads_its_pipe_and_beats_in_place(monkeypatch):
    """The loop the forked child runs, driven on the pipes a fork gives it:
    a stage opened for it is acknowledged, a count reaches its line, a beat
    comes once nothing reports, and the parent's end closing ends it."""
    monkeypatch.setattr(stall_heartbeat, "MIN_STALL_S", 0.05)
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", heartbeat_s=0.02, stream=stream)
    from_parent, to_child = os.pipe()
    from_child, to_parent = os.pipe()
    child = threading.Thread(
        target=stall_heartbeat._run,
        args=(timer, from_parent, to_parent, 0.02),
        daemon=True,
    )
    child.start()

    def send(message: dict) -> None:
        os.write(to_child, json.dumps(message).encode() + b"\n")

    send({"seq": 7, "current": ["compare", time.monotonic(), None], "ack": True})
    assert os.read(from_child, 16) == b"7\n"
    send({"seq": 8, "count": [3, 9, "instances"]})
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not stream.getvalue():
        time.sleep(0.01)
    os.close(to_child)
    child.join(10)

    assert not child.is_alive()
    lines = stream.getvalue().splitlines()
    assert lines
    assert all(
        line.startswith("klt extract: compare still running (")
        and line.endswith(" -- 3/9 instances")
        for line in lines
    )


@posix_only
def test_an_acknowledgement_nobody_writes_is_not_waited_for():
    parent_read, child_write = os.pipe()
    stall = Stall(_NO_SUCH_PID, parent_read, child_write)
    os.close(child_write)  # the child's end is gone: nothing will answer

    assert stall.acknowledged(1) is False
    stall.stop()  # nothing to kill or reap under that pid: no error
    stall.stop()  # a second close finds nothing left and raises nothing


@posix_only
def test_a_child_reaped_by_someone_else_is_closed_cleanly():
    """`close` kills and reaps its child; one a host's SIGCHLD handler has
    already reaped is no error, and the thread goes with it."""
    timer = StageTimer(progress="heartbeat", heartbeat_s=_INTERVAL_S)
    timer.start()
    stall = timer._stall
    pid = stall._pid
    os.kill(pid, 9)
    os.waitpid(pid, 0)  # reaped by someone else first

    timer.close()

    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not any(
        thread.name == "klt-extract-heartbeat" for thread in threading.enumerate()
    )
