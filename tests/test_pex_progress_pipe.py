"""The stderr relay bounds its writes and its queued progress."""

import errno
import io
import os
import sys
import threading
import time
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from klayout_tools import pex_progress_pipe


def test_relay_bounds_each_encoded_write(monkeypatch):
    pipe_buf = 512
    text = "\U0001f680" * pipe_buf + "\nlast"
    sink = Mock(spec=io.BufferedWriter)
    monkeypatch.setattr(pex_progress_pipe.select, "PIPE_BUF", pipe_buf, raising=False)
    monkeypatch.setattr(
        pex_progress_pipe,
        "open",
        Mock(side_effect=[io.StringIO(text), nullcontext(sink)]),
        raising=False,
    )

    pex_progress_pipe._relay("ascii", "backslashreplace")

    writes = [call.args[0] for call in sink.write.call_args_list]
    assert all(len(chunk) <= pipe_buf for chunk in writes)
    assert b"".join(writes) == text.replace("\n", os.linesep).encode(
        "ascii", "backslashreplace"
    )
    assert sink.flush.call_count == len(writes)


def test_relay_reports_closed_consumer(monkeypatch):
    sink = Mock(spec=io.BufferedWriter)
    sink.flush.side_effect = BrokenPipeError
    monkeypatch.setattr(
        pex_progress_pipe,
        "open",
        Mock(side_effect=[io.StringIO("progress\n"), nullcontext(sink)]),
        raising=False,
    )

    with pytest.raises(SystemExit) as exc:
        pex_progress_pipe._relay("utf-8", "strict")

    assert exc.value.code == pex_progress_pipe._BROKEN_PIPE


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe readiness")
def test_stalled_sender_keeps_only_the_first_batches(monkeypatch):
    resume = threading.Event()
    send = pex_progress_pipe.ProgressPipe._send

    def send_after_offers(progress):
        resume.wait()
        send(progress)

    monkeypatch.setattr(pex_progress_pipe.ProgressPipe, "_send", send_after_offers)
    monkeypatch.setattr(pex_progress_pipe, "_GRACE", 10)
    limit = pex_progress_pipe._MAX_BATCHES
    lines = [f"[extracted] {index}\n" for index in range(limit + 2)]
    read_fd, write_fd = os.pipe()
    with (
        open(read_fd, "rb") as reader,
        open(write_fd, "w", encoding="utf-8-sig") as sink,
    ):
        progress = pex_progress_pipe.ProgressPipe(sink)
        try:
            for line in lines:
                progress.offer(line)
        finally:
            resume.set()
            reader_closed = progress.close()
        assert not reader_closed
        sink.write("diagnostic\n")
        sink.close()
        assert reader.read() == "".join([*lines[:limit], "diagnostic\n"]).replace(
            "\n", os.linesep
        ).encode("utf-8-sig")


def _slow_relay(monkeypatch, tmp_path):
    """Stand in for a relay that a loaded machine is slow to start: it outlasts
    the grace period before running the real one (#10638)."""
    relay = tmp_path / "slow_relay.py"
    relay.write_text(
        "import runpy, time\n"
        f"time.sleep({2 * pex_progress_pipe._GRACE})\n"
        f"runpy.run_path({pex_progress_pipe.__file__!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(pex_progress_pipe, "__file__", str(relay))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe readiness")
def test_slow_relay_delivers_its_lines(monkeypatch, tmp_path):
    _slow_relay(monkeypatch, tmp_path)
    read_fd, write_fd = os.pipe()
    with (
        open(read_fd, "rb") as reader,
        open(write_fd, "w", encoding="utf-8") as sink,
    ):
        progress = pex_progress_pipe.ProgressPipe(sink)
        progress.offer("[extracted] first\nsecond\n")
        progress.offer("[extracted] third\n")
        assert not progress.close()
        sink.close()
        lines = "[extracted] first\nsecond\n[extracted] third\n"
        assert reader.read() == lines.replace("\n", os.linesep).encode()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
def test_slow_relay_still_reports_a_reader_that_has_gone(monkeypatch, tmp_path):
    _slow_relay(monkeypatch, tmp_path)
    read_fd, write_fd = os.pipe()
    sink = open(write_fd, "w", encoding="utf-8")
    try:
        os.close(read_fd)
        progress = pex_progress_pipe.ProgressPipe(sink)
        progress.offer("nobody is reading\n")
        assert progress.close()
    finally:
        sink.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe readiness")
def test_slow_relay_is_abandoned_once_it_meets_a_stalled_reader(monkeypatch, tmp_path):
    _slow_relay(monkeypatch, tmp_path)
    lines = "[extracted] x\n" * 100_000
    read_fd, write_fd = os.pipe()
    with (
        open(read_fd, "rb") as reader,
        open(write_fd, "w", encoding="utf-8") as sink,
    ):
        progress = pex_progress_pipe.ProgressPipe(sink)
        progress.offer(lines)
        started = time.monotonic()
        assert not progress.close()
        abandoned_after = time.monotonic() - started
        sink.close()
        received = reader.read()

    assert received.startswith(lines[:64].encode())
    assert len(received) < len(lines)
    assert abandoned_after < pex_progress_pipe._STARTUP


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe readiness")
def test_relay_that_never_starts_is_killed_after_a_bounded_wait(monkeypatch, tmp_path):
    monkeypatch.setattr(pex_progress_pipe, "_STARTUP", 2 * pex_progress_pipe._GRACE)
    stuck = tmp_path / "stuck_relay.py"
    stuck.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    monkeypatch.setattr(pex_progress_pipe, "__file__", str(stuck))
    read_fd, write_fd = os.pipe()
    with open(write_fd, "w", encoding="utf-8") as sink:
        progress = pex_progress_pipe.ProgressPipe(sink)
        progress.offer("[extracted] never leaves\n")
        started = time.monotonic()
        assert not progress.close()
        abandoned_after = time.monotonic() - started
    os.close(read_fd)

    assert abandoned_after < 5


class _Unreadable:
    """A stream every write to fails with the given error."""

    def __init__(self, error):
        self.error = error

    def write(self, text):
        raise self.error


def test_interrupted_progress_separator_is_dropped_once_the_reader_has_gone():
    # Regression test for #10317: a relay klt had to kill leaves a line
    # separator owed, written ahead of the error envelope. Best effort like the
    # forwarding, a reader that has gone away takes it along instead of raising
    # ahead of the diagnostic it was to introduce.
    sink = _Unreadable(BrokenPipeError(errno.EPIPE, "Broken pipe"))
    pex_progress_pipe._interrupted[id(sink)] = sink

    pex_progress_pipe.finish_progress_line(sink)

    assert id(sink) not in pex_progress_pipe._interrupted


def test_interrupted_progress_separator_still_raises_any_other_write_error():
    sink = _Unreadable(OSError(errno.EIO, "I/O error"))
    pex_progress_pipe._interrupted[id(sink)] = sink

    with pytest.raises(OSError, match="I/O error"):
        pex_progress_pipe.finish_progress_line(sink)
