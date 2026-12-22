"""The stderr relay bounds its writes and its queued progress."""

import io
import os
import sys
import threading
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
