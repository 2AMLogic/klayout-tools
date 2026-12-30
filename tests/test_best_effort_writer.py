"""The writer behind those progress lines
(``_broken_pipe.print_best_effort``): not waiting for a reader must cost
nothing else (issue #10881).

A line there is no room for is skipped or cut between two characters, a
descriptor other processes share keeps its mode, and a stream's own encoder
and wrapping still apply. ``test_periodic_stderr_full_pipe`` covers the
commands that write through it.
"""

from __future__ import annotations

import contextlib
import gzip
import io
import os
import select
import socket
import subprocess
import sys

import pytest

from klayout_tools._broken_pipe import accepts_line, print_best_effort
from test_erc_progress import _fill
from test_periodic_stderr_full_pipe import _LONG, _ROOM, _child_env, posix_pipes


def _as_stderr(monkeypatch, stream) -> None:
    """Make ``stream`` this process's own stderr, the one stream whose lines
    may go straight to its descriptor."""
    monkeypatch.setattr(sys, "stderr", stream)
    monkeypatch.setattr(sys, "__stderr__", stream)


def _without_procfs(monkeypatch) -> None:
    """Refuse the procfs reopen, as a platform without ``/proc`` does."""
    real_open = os.open

    def refuse(path, *args, **kwargs):
        if str(path).startswith("/proc/self/fd/"):
            raise FileNotFoundError(path)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse)


@posix_pipes
@pytest.mark.parametrize("procfs", [True, False], ids=["procfs", "no-procfs"])
@pytest.mark.parametrize("own", [True, False], ids=["stderr", "other-stream"])
def test_a_line_is_skipped_while_stderr_is_full_and_resumes_once_read(
    monkeypatch, procfs, own
):
    if not procfs:
        _without_procfs(monkeypatch)
    read_end, write_end = os.pipe()
    with open(read_end, "rb") as reader, open(write_end, "w") as stream:
        monkeypatch.setattr(sys, "stderr", stream)
        if own:
            _as_stderr(monkeypatch, stream)
        filled = _fill(write_end)

        assert not accepts_line(stream)
        print_best_effort("klt sim: skipped")
        assert reader.read(filled) == b"x" * filled

        assert accepts_line(stream)
        print_best_effort("klt sim: delivered")
        assert reader.readline() == b"klt sim: delivered\n"
        # The mode other descriptors share is left as it was.
        assert os.get_blocking(write_end)


@posix_pipes
@pytest.mark.parametrize("path", ["stderr", "no-procfs", "other-stream"])
def test_a_line_too_long_for_the_room_left_is_cut_not_waited_for(monkeypatch, path):
    if path == "no-procfs":
        _without_procfs(monkeypatch)
    read_end, write_end = os.pipe()
    try:
        with open(write_end, "w", closefd=False) as stream:
            if path != "other-stream":
                _as_stderr(monkeypatch, stream)
            filled = _fill(write_end)
            assert len(os.read(read_end, _ROOM)) == _ROOM
            assert accepts_line(stream)

            print_best_effort(_LONG, stream)

            held = os.read(read_end, filled)
            assert 0 < len(held.lstrip(b"x")) < len(_LONG)
            # What follows a cut line starts on a line of its own.
            print_best_effort("klt sim: next", stream)
            print_best_effort("klt sim: last", stream)
            assert os.read(read_end, filled) == b"\nklt sim: next\nklt sim: last\n"
            assert os.get_blocking(write_end)
    finally:
        os.close(write_end)
        os.close(read_end)


@posix_pipes
def test_a_cut_line_still_decodes_for_a_text_reader():
    # The room left ends inside one of the three-byte characters.
    assert (_ROOM - 2) % 3
    child = (
        "from klayout_tools._broken_pipe import print_best_effort\n"
        "print_best_effort('uu' + '\\u754c' * 3000)\n"
    )
    read_end, write_end = os.pipe()
    with open(read_end, encoding="utf-8") as reader:
        try:
            _fill(write_end)
            assert len(os.read(read_end, _ROOM)) == _ROOM
            subprocess.run(
                [sys.executable, "-c", child],
                stderr=write_end,
                env=_child_env(PYTHONIOENCODING="utf-8"),
                timeout=60,
                check=True,
            )
        finally:
            os.close(write_end)
        line = reader.read().lstrip("x")

    assert line.startswith("uu\u754c") and set(line[2:]) == {"\u754c"}
    assert len(line) < 3002


@posix_pipes
@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig"])
def test_read_lines_keep_the_stream_encoder_state(encoding):
    child = (
        "import sys\n"
        "from klayout_tools._broken_pipe import print_best_effort\n"
        "print_best_effort('one')\n"
        "print('two', file=sys.stderr, flush=True)\n"
        "print_best_effort('x' * 30000)\n"
    )

    run = subprocess.run(
        [sys.executable, "-c", child],
        capture_output=True,
        env=_child_env(PYTHONIOENCODING=encoding),
        timeout=60,
        check=True,
    )

    # One byte-order mark at most: a second would survive decoding.
    assert run.stderr.decode(encoding) == f"one\ntwo\n{'x' * 30000}\n"


def test_a_file_backed_stream_is_written_through_itself(tmp_path):
    path = tmp_path / "progress.log.gz"
    with gzip.open(path, "wt") as stream:
        print_best_effort("klt erc: run started", stream)
        print_best_effort("klt erc: run done", stream)

    with gzip.open(path, "rt") as log:
        assert log.read() == "klt erc: run started\nklt erc: run done\n"


@pytest.mark.parametrize("buffered", [False, True], ids=["write-through", "buffered"])
def test_a_line_and_its_newline_leave_in_one_write(buffered):
    # A write-through stream over an unbuffered file passes every `write`
    # straight on, so another writer's line can land before a newline sent on
    # its own (issue #12196). A buffered one must be flushed before returning.
    writes = []

    class Raw(io.RawIOBase):
        def writable(self):
            return True

        def write(self, data):
            writes.append(bytes(data))
            return len(data)

    stream = io.TextIOWrapper(
        io.BufferedWriter(Raw()) if buffered else Raw(),
        encoding="utf-8",
        newline="",
        write_through=not buffered,
    )

    print_best_effort("line", stream)

    assert writes == [b"line\n"]


def test_a_line_for_a_missing_stderr_is_dropped(monkeypatch, capsys):
    # To `print`, `file=None` means stdout, where a JSON report must stay whole.
    monkeypatch.setattr(sys, "stderr", None)

    print_best_effort("klt erc: run started")

    assert capsys.readouterr().out == ""


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_a_refused_line_leaves_nothing_buffered():
    # Leaving the block closes the stream, which raises for a remainder.
    with open("/dev/full", "w") as stream:
        before = os.fstat(stream.fileno()).st_rdev

        print_best_effort("klt erc: run started", stream)

        # The stream keeps its descriptor: a full disk may free up.
        assert os.fstat(stream.fileno()).st_rdev == before


@posix_pipes
def test_a_line_is_skipped_while_a_stderr_socket_is_full(monkeypatch):
    reader, writer = socket.socketpair()
    with reader, writer, open(writer.fileno(), "w", closefd=False) as stream:
        _as_stderr(monkeypatch, stream)
        writer.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while True:
                writer.send(b"x" * _ROOM)
        writer.setblocking(True)

        print_best_effort("klt sim: skipped")

        assert os.get_blocking(writer.fileno())


@posix_pipes
def test_a_stderr_socket_keeps_its_mode_while_a_line_is_written(monkeypatch):
    reader, writer = socket.socketpair()
    with reader, writer, open(writer.fileno(), "w", closefd=False) as stream:
        writer.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, _ROOM)
        _as_stderr(monkeypatch, stream)
        real_select = select.select
        modes = []

        def during(*args):
            # What a process sharing this socket sees in mid-line.
            modes.append(os.get_blocking(writer.fileno()))
            return real_select(*args)

        monkeypatch.setattr(select, "select", during)

        print_best_effort("x" * 131072)

        assert modes and all(modes)
        assert os.get_blocking(writer.fileno())
        assert 0 < len(reader.recv(1 << 20)) < 131072
