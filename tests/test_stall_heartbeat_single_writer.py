"""The forked process writes every heartbeat while it runs (issue #12521).

The heartbeat thread asks it for a line instead of writing one: two writers
could not keep their lines in order. On a stream two processes cannot share
there is no such process and the thread writes alone.
``tests/test_stall_heartbeat.py`` covers the process itself, and
``tests/test_extract_vertical_coupling_progress.py`` the order of the lines of
a real pass.
"""

from __future__ import annotations

import gzip
import io
import os
import threading
import time
from contextlib import redirect_stderr

import pytest

from klayout_tools import _stall_heartbeat as stall_heartbeat
from klayout_tools.extract_progress import StageTimer, active_timer, stage
from test_stall_heartbeat import (
    _HOLD_S,
    _INTERVAL_S,
    Counting,
    _hold_gil,
    posix_only,
)


def _wait_for_beats(timer: Counting, count: int) -> None:
    """Until the thread of this process has written ``count`` heartbeats."""
    deadline = time.monotonic() + 10
    while sum("still running" in line for line in timer.written) < count:
        assert time.monotonic() < deadline, timer.written
        time.sleep(0.005)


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


@posix_only
@pytest.mark.parametrize("progress", [True, "heartbeat"])
def test_a_compressed_stream_has_the_thread_as_its_only_writer(tmp_path, progress):
    """It has a descriptor, but a second process writing through a copy of the
    compressor leaves a file that no longer decompresses."""
    log = tmp_path / "stderr.gz"
    with gzip.open(log, "wt", encoding="utf-8") as stream, redirect_stderr(stream):
        timer = Counting(progress=progress, heartbeat_s=0.02)
        with active_timer(timer), stage("compare"):
            assert timer._stall is None
            _wait_for_beats(timer, 3)
    with gzip.open(log, "rt", encoding="utf-8") as written:
        assert written.read().splitlines() == timer.written


@posix_only
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_a_buffered_pipe_gets_its_earlier_text_once_and_first(encoding):
    """Nor does a byte-order mark come a second time."""
    read_end, write_end = os.pipe()
    with os.fdopen(read_end, "rb") as reader:
        with os.fdopen(write_end, "w", encoding=encoding) as stream:
            stream.write("prefix\n")
            timer = Counting(progress="heartbeat", heartbeat_s=0.02, stream=stream)
            with active_timer(timer), stage("compare"):
                _wait_for_beats(timer, 3)
        written = reader.read()
    text = "".join(f"{line}\n" for line in ["prefix", *timer.written])
    assert written == text.encode(encoding)


@posix_only
def test_a_byte_order_mark_is_written_once_by_a_line_buffered_stream():
    """``PYTHONIOENCODING=utf-8-sig``: the first line carries the mark, and
    each process would write its own first line."""
    read_end, write_end = os.pipe()
    with os.fdopen(read_end, "rb") as reader:
        with os.fdopen(write_end, "w", buffering=1, encoding="utf-8-sig") as stream:
            timer = Counting(progress=True, heartbeat_s=0.02, stream=stream)
            with active_timer(timer), stage("compare"):
                _wait_for_beats(timer, 1)
        written = reader.read()
    text = "".join(f"{line}\n" for line in timer.written)
    assert written == text.encode("utf-8-sig")


@posix_only
def test_an_unfinished_line_is_left_to_the_parent_while_the_lock_is_held():
    """Line-buffered, as stderr is: the child reports through the hold, and the
    text it inherited unwritten comes out once, from the parent."""
    read_end, write_end = os.pipe()
    with os.fdopen(read_end, "r", encoding="utf-8") as reader:
        with os.fdopen(write_end, "w", buffering=1, encoding="utf-8") as stream:
            stream.write("unfinished")
            timer = Counting(
                progress="heartbeat", heartbeat_s=_INTERVAL_S, stream=stream
            )
            with active_timer(timer), stage("compare"):
                _hold_gil(_HOLD_S)
        *beats, last = reader.read().splitlines()
    assert timer.written == []
    assert last == "unfinished"
    assert len(beats) >= 3
    assert all(
        line.startswith("klt extract: compare still running (") for line in beats
    )


@posix_only
def test_a_wrapper_that_changes_what_is_written_is_not_shared(tmp_path):
    class Numbered(io.TextIOWrapper):
        lines = 0

        def write(self, text):
            self.lines += 1
            return super().write(f"{self.lines} {text}")

    class Proxy:
        def __init__(self, stream):
            self._stream = stream

        def __getattr__(self, name):
            return getattr(self._stream, name)

    with (tmp_path / "stderr").open("wb") as raw:
        numbered = Numbered(raw, encoding="utf-8", line_buffering=True)
        for stream in (numbered, Proxy(numbered)):
            timer = StageTimer(progress=True, stream=stream)
            with active_timer(timer):
                assert timer._stall is None
        numbered.detach()


@posix_only
@pytest.mark.parametrize("buffering", [1, 8192])
def test_starting_never_waits_for_a_terminal_that_is_stopped(buffering):
    """Ctrl-S, with text still buffered: no line is due, so nothing may wait."""
    termios = pytest.importorskip("termios")
    master, slave = os.openpty()
    done = threading.Event()

    def run(stream):
        with active_timer(StageTimer(progress="heartbeat", stream=stream)):
            with stage("compare"):
                pass
        done.set()

    with (
        os.fdopen(master, "rb", buffering=0),
        os.fdopen(slave, "w", buffering=buffering) as stream,
    ):
        stream.write("pending")
        runner = threading.Thread(target=run, args=(stream,), daemon=True)
        termios.tcflow(slave, termios.TCOOFF)
        try:
            runner.start()
            finished = done.wait(10)
        finally:
            termios.tcflow(slave, termios.TCOON)
            runner.join(10)
        assert finished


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
