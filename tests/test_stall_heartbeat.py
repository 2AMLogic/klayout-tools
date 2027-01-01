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
import os
import select
import signal
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from klayout_tools import _stall_heartbeat as stall_heartbeat
from klayout_tools import lvs_timeout
from klayout_tools._stall_heartbeat import Stall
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
@pytest.mark.parametrize(
    "latest, suffix",
    [("net 'b': 2 terminals", " -- net 'b': 2 terminals"), (None, "")],
)
def test_the_forked_heartbeat_names_the_latest_stage_detail(capfd, latest, suffix):
    """Set and replaced after the fork (issue #11175's net name)."""
    timer = StageTimer(progress="heartbeat", heartbeat_s=_INTERVAL_S)
    with active_timer(timer), stage("resistance_graph"), heartbeat_paused():
        timer.stage_detail("net 'a': 1234 terminals")
        timer.stage_detail(latest)
        _hold_gil(_HOLD_S)
    lines = capfd.readouterr().err.splitlines()

    assert lines
    assert all(line.endswith(f"s total){suffix}") for line in lines)


@posix_only
def test_many_detail_updates_do_not_retire_a_child_that_cannot_read_them():
    """A loop over many small nets, with the child never scheduled."""
    timer = StageTimer(progress="heartbeat")
    with active_timer(timer), stage("resistance_graph"):
        stall = timer._stall
        os.kill(stall._pid, signal.SIGSTOP)
        for index in range(5000):
            timer.stage_detail(f"resistance graph on net 'n{index}': 2 terminals")
        assert timer._stall is stall


def test_a_long_stage_detail_is_cut_to_the_shared_room():
    """Even one whose every character takes the most bytes there are."""
    state = stall_heartbeat._State()
    current = ("compare", 1.5, (3, 9, "instances"), None)
    assert state.write(current, "\udcff" + "\U0001f600" * 10_000)

    cut = "\udcff" + "\U0001f600" * (stall_heartbeat._DETAIL_CHARS - 1)
    assert state.read() == (current, cut)


def test_a_half_written_state_leaves_the_one_before_it():
    """The parent descheduled between filling a slot and naming it."""
    state = stall_heartbeat._State()
    state.write(("a", 1.0, (1, 9, "nets"), None), "net 'a'")
    shared = state._map

    class Interrupted:
        def __setitem__(self, where, data):
            if where == slice(None, 8):
                raise InterruptedError
            shared[where] = data

    state._map = Interrupted()
    with pytest.raises(InterruptedError):
        state.write(("b", 2.0, (2, 9, "nets"), None), "net 'b'")
    state._map = shared

    assert state.read() == (("a", 1.0, (1, 9, "nets"), None), "net 'a'")


def test_a_state_rewritten_under_the_reader_is_read_again():
    """Two writes during one read: the second refills the slot being read."""
    state = stall_heartbeat._State()
    state.write(("a", 1.0, (1, 9, "nets"), None), "net 'a'")
    shared = state._map
    reads = []

    class Overtaken:
        def __getitem__(self, where):
            data = shared[where]
            reads.append(where)
            if len(reads) == 2:  # the length is read, the value is not yet
                state._map = shared
                state.write(("b", 2.0, (2, 9, "nets"), None), "net 'b'")
                state.write(("c", 3.0, (3, 9, "nets"), None), "a longer net 'c'")
                state._map = self
            return data

    state._map = Overtaken()

    assert state.read() == (("c", 3.0, (3, 9, "nets"), None), "a longer net 'c'")
    assert len(reads) > 4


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
@pytest.mark.parametrize("deadline", [True, False])
def test_a_block_that_reports_itself_keeps_the_forked_heartbeat_quiet(
    capfd, monkeypatch, deadline
):
    """The stage thread may report before the compare takes over and after it."""
    monkeypatch.setattr(lvs_timeout, "HEARTBEAT_INTERVAL_S", _INTERVAL_S)
    timer = Counting(progress=True, heartbeat_s=_INTERVAL_S, label="klt lvs")
    with active_timer(timer), stage("compare"):
        if deadline:
            lvs_timeout.run_with_deadline(
                lambda: not time.sleep(1.5), 10, {"cell": "TOP"}
            )
        else:
            with lvs_timeout.heartbeat({"cell": "TOP"}):
                time.sleep(1.5)
    lines = capfd.readouterr().err.splitlines()

    own = [line for line in lines if line.startswith("klt lvs: comparing netlists")]
    assert len(own) >= 2
    first = lines.index(own[0])
    assert lines == timer.written[:first] + own + timer.written[first:]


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
def test_narrated_stages_finish_while_the_heartbeat_child_is_stopped(capfd):
    timer = StageTimer(progress=True)
    with active_timer(timer):
        stall = timer._stall
        os.kill(stall._pid, signal.SIGSTOP)
        _, status = os.waitpid(stall._pid, os.WUNTRACED)
        assert os.WIFSTOPPED(status)
        try:
            for _ in range(15):
                with stage("fast"):
                    pass
            # The child could not run once. No close needed its reply or
            # retired it for missing one. All lines are already visible.
            assert timer._stall is stall
            assert capfd.readouterr().err.count("fast finished in ") == 15
        finally:
            os.kill(stall._pid, signal.SIGCONT)


@posix_only
def test_a_stuck_in_flight_heartbeat_is_retired_before_finished(monkeypatch, capfd):
    monkeypatch.setattr(stall_heartbeat, "MIN_STALL_S", 0.05)
    parent = os.getpid()
    reader, writer = os.pipe()

    class StuckWriter(StageTimer):
        def _emit(self, message):
            if os.getpid() != parent:
                os.write(writer, b"w")
                signal.pause()
            super()._emit(message)

    timer = StuckWriter(progress=True, heartbeat_s=0.02)
    try:
        with active_timer(timer):
            pid = timer._stall._pid
            with heartbeat_paused(), stage("slow"):
                assert select.select([reader], [], [], 5)[0]
                assert os.read(reader, 1) == b"w"
            with pytest.raises(ChildProcessError):
                os.waitpid(pid, os.WNOHANG)
    finally:
        os.close(reader)
        os.close(writer)
    lines = capfd.readouterr().err.splitlines()
    assert lines[-1].startswith("klt extract: slow finished in ")
    assert not any("still running" in line for line in lines)


@posix_only
def test_idle_children_exit_when_a_sibling_keeps_the_parent_pipes_open():
    script = textwrap.dedent(
        """
        import os, signal, time
        from klayout_tools.extract_progress import StageTimer

        outer, inner = (StageTimer(progress="heartbeat") for _ in range(2))
        outer.start()
        inner.start()
        if os.fork() == 0:
            # Hold both control writers after the parent dies. Only the
            # timers and their parent keep the capture pipes open.
            os.close(1)
            os.close(2)
            time.sleep(60)
            os._exit(0)
        print("ready", flush=True)
        signal.pause()
        """
    )
    caller = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        assert select.select([caller.stdout], [], [], 15)[0]
        assert caller.stdout.readline() == b"ready\n"
        caller.kill()
        caller.communicate(timeout=6)
        assert caller.returncode == -signal.SIGKILL
    finally:
        os.killpg(caller.pid, signal.SIGKILL)
        caller.wait()


@posix_only
def test_the_child_loop_applies_updates_before_emitting(monkeypatch):
    monkeypatch.setattr(stall_heartbeat, "MIN_STALL_S", 0.05)
    stream = io.StringIO()
    timer = StageTimer(progress="heartbeat", heartbeat_s=0.02, stream=stream)
    reader, writer = os.pipe()
    writing = threading.Lock()
    state = stall_heartbeat._State()
    stall = Stall(os.getpid(), writer, writing, state)
    child = threading.Thread(
        target=stall_heartbeat._run,
        args=(timer, reader, writing, state, 0.02, os.getppid()),
        daemon=True,
    )
    child.start()
    try:
        assert stall.send({"open": True})
        now = time.monotonic()
        for done in range(4):
            assert stall.set_state(("compare", now, (done, 9, "instances"), None), None)
        deadline = time.monotonic() + 5
        while not stream.getvalue() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert stall.send({"open": False}, closing=True)
        stream.write("finished\n")
    finally:
        os.close(writer)
        child.join(5)
        os.close(reader)
    assert not child.is_alive()
    *beats, finished = stream.getvalue().splitlines()
    assert finished == "finished"
    assert beats and all(line.endswith(" -- 3/9 instances") for line in beats)


@posix_only
def test_a_failed_fork_leaves_the_thread_reporting(monkeypatch, capfd):
    def unavailable():
        raise OSError("process limit")

    monkeypatch.setattr(os, "fork", unavailable)
    timer = StageTimer(progress=True)
    with active_timer(timer), stage("small"):
        assert timer._stall is None
    assert "small finished in" in capfd.readouterr().err


@posix_only
def test_a_string_subclass_leaves_the_thread_reporting(capfd):
    class Phase(str):
        pass

    with active_timer(StageTimer(progress=True)) as timer, stage("compare"):
        with heartbeat_paused():
            timer.stage_phase(Phase("matching"))
            assert timer._stall is None
        # Resuming restarts the timer with the same unencodable phase.
        assert timer._stall is None
        assert timer._heartbeat_line().endswith(" -- phase matching")
    assert "compare finished in" in capfd.readouterr().err


@posix_only
@pytest.mark.parametrize("lost", ["message", "state"])
def test_a_lost_update_retires_the_child_before_finish(capfd, lost):
    """A full pipe, or a state with no room in the shared memory: the child
    would go on to report what is no longer true."""
    timer = StageTimer(progress=True)
    name = "x" * stall_heartbeat._SLOT_BYTES if lost == "state" else "x"
    with active_timer(timer):
        pid = timer._stall._pid
        if lost == "message":
            os.kill(pid, signal.SIGSTOP)
            os.waitpid(pid, os.WUNTRACED)
            with pytest.raises(BlockingIOError):
                while True:
                    os.write(timer._stall._writer, b"\n")
        with stage(name):
            assert timer._stall is None
        with pytest.raises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
    assert "finished in" in capfd.readouterr().err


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


@posix_only
def test_the_forked_heartbeat_carries_the_phase_and_its_count(capfd):
    """Phase and count published after the fork (issue #12168)."""
    timer = StageTimer(progress="heartbeat", heartbeat_s=_INTERVAL_S)
    with active_timer(timer), stage("parasitics_compute"), heartbeat_paused():
        timer.stage_phase("ground_rc")
        timer.stage_count(3, 7, unit="nets")
        _hold_gil(_HOLD_S)
    counted = capfd.readouterr().err.splitlines()
    with active_timer(timer), stage("parasitics_compute"), heartbeat_paused():
        timer.stage_phase("ground_rc")
        timer.stage_count(7, 7, unit="nets")
        timer.stage_phase("unmodelled_overlaps")
        _hold_gil(_HOLD_S)
    uncounted = capfd.readouterr().err.splitlines()

    assert counted and uncounted
    assert all(
        line.endswith("s total) -- phase ground_rc -- 3/7 nets") for line in counted
    )
    assert all(
        line.endswith("s total) -- phase unmodelled_overlaps") for line in uncounted
    )


@posix_only
def test_a_hold_right_after_several_items_reports_the_last_count(capfd):
    """Quick items, then one that holds the lock (issue #12521): every update
    is on the line, however soon after the one before it came, and the count
    is the one the detail belongs to."""
    timer = StageTimer(progress="heartbeat", heartbeat_s=_INTERVAL_S)
    with active_timer(timer), stage("parasitics_compute"), heartbeat_paused():
        timer.stage_phase("ground_rc")
        for done in range(8):
            timer.stage_count(done, 7, unit="nets")
        timer.stage_phase("vertical_coupling")
        for done in range(3):
            timer.stage_count(done, 5, unit="net-levels")
            timer.stage_detail(f"item {done}")
        _hold_gil(_HOLD_S)
    lines = capfd.readouterr().err.splitlines()

    assert lines
    assert all(
        line.endswith("s total) -- phase vertical_coupling -- 2/5 net-levels -- item 2")
        for line in lines
    )


@posix_only
def test_a_hold_after_a_nested_stage_reports_the_outer_stage_s_own_count(capfd):
    """The nested stage counted too; closing it brings the outer count back."""
    timer = StageTimer(progress="heartbeat", heartbeat_s=_INTERVAL_S)
    with active_timer(timer), stage("outer"), heartbeat_paused():
        timer.stage_count(4, 6, unit="cells")
        with stage("inner"):
            timer.stage_count(1, 2, unit="nets")
        _hold_gil(_HOLD_S)
    lines = capfd.readouterr().err.splitlines()

    assert lines
    assert all(line.startswith("klt extract: outer still running (") for line in lines)
    assert all(line.endswith("s total) -- 4/6 cells") for line in lines)
