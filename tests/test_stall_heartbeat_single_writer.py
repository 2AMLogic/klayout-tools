"""The forked process writes every heartbeat while it runs (issue #12521).

The heartbeat thread asks it for a line instead of writing one: two writers
could not keep their lines in order. ``tests/test_stall_heartbeat.py`` covers
the process itself, and ``tests/test_extract_vertical_coupling_progress.py``
the order of the lines of a real pass.
"""

from __future__ import annotations

import io
import time

import pytest

from klayout_tools import _stall_heartbeat as stall_heartbeat
from klayout_tools.extract_progress import StageTimer, active_timer, stage
from test_stall_heartbeat import _INTERVAL_S, Counting, posix_only


@posix_only
def test_a_running_thread_gets_one_line_per_interval_from_the_child(capfd):
    """One writer (issue #12521): the thread asks and the child writes, without
    waiting for a stall and without adding lines of its own."""
    timer = Counting(progress=True, heartbeat_s=_INTERVAL_S, label="klt lvs")
    started = time.monotonic()
    with active_timer(timer), stage("compare"):
        time.sleep(1.5)
    took = time.monotonic() - started
    lines = capfd.readouterr().err.splitlines()

    assert timer.written == [lines[0], lines[-1]]
    beats = lines[1:-1]
    assert 3 <= len(beats) <= took / _INTERVAL_S
    assert beats[0].startswith("klt lvs: compare still running (0s in stage")
    assert all(line.startswith("klt lvs: compare still running (") for line in beats)


@posix_only
def test_text_a_file_still_buffers_is_written_once(tmp_path):
    """The child starts with a copy of the buffer and flushes its own line."""
    log = tmp_path / "stderr"
    with log.open("w", encoding="utf-8") as stream:
        stream.write("written before the run\n")
        timer = StageTimer(progress="heartbeat", heartbeat_s=0.02, stream=stream)
        with active_timer(timer), stage("compare"):
            deadline = time.monotonic() + 10
            while "still running" not in log.read_text(encoding="utf-8"):
                assert time.monotonic() < deadline
                time.sleep(0.01)
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "written before the run"
    assert all("compare still running (" in line for line in lines[1:])


@pytest.mark.parametrize("progress", [True, "heartbeat"])
def test_a_stage_change_replaces_a_requested_line_only_when_narrated(progress):
    """Stages that change faster than the child wakes must not silence the
    heartbeat-only mode; the narrated one has just written the change."""
    timer = StageTimer(progress=progress, stream=io.StringIO())
    state = stall_heartbeat._State()
    state.write(("inner", time.monotonic(), None, None), None)
    beat = stall_heartbeat._Beat(timer, state, _INTERVAL_S)
    beat.update({"open": True})
    assert beat.due > time.monotonic()
    beat.update({"beat": True})
    assert beat.due <= time.monotonic()
    beat.update({"open": True})
    assert (beat.due <= time.monotonic()) is (progress == "heartbeat")

    # Written once. The next one is the thread's to ask for, until it stalls.
    beat.update({"beat": True})
    beat.emit()
    assert timer._stream.getvalue().count("inner still running") == 1
    assert beat.due > time.monotonic() + 2 * _INTERVAL_S
    # Nobody asked for this one: the thread is stalled, so the child goes on.
    beat.emit()
    assert beat.due <= time.monotonic() + _INTERVAL_S
    beat.update({"beat": True})
    beat.update({"open": False})
    assert beat.due == float("inf")


@posix_only
def test_the_child_has_left_the_outer_stage_before_a_started_line(capfd):
    """Else `outer still running` could follow `inner started`."""
    shared: list[tuple[str, str]] = []

    class Watching(StageTimer):
        def _emit(self, message):
            if " started (" in message:
                current, _detail = self._stall._state.read()
                shared.append((message.split()[0], current[0]))
            super()._emit(message)

    with active_timer(Watching(progress=True)), stage("outer"):
        with stage("inner"):
            pass
    assert shared == [("outer", "outer"), ("inner", "inner")]
    assert "inner started (" in capfd.readouterr().err
