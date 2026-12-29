"""The forked, time-limited call the pin audit runs in (issue #11743).

Coverage cannot see inside the forked child, so the functions the child runs
are also called here, with their process-wide effects stubbed.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from klayout_tools import _bounded_call

fork_only = pytest.mark.skipif(not _bounded_call.CAN_LIMIT, reason="needs os.fork")


def _call(func, limit_s=30.0, notes=None, on_note=None):
    received = [] if notes is None else notes
    return _bounded_call.call_with_time_limit(
        func, limit_s, on_note=on_note or received.append
    )


class _Writer:
    def __init__(self):
        self.sent = []

    def send(self, value):
        self.sent.append(value)


@fork_only
def test_result_and_notes_come_back_from_the_child():
    notes: list = []

    def work(note):
        note("first")
        note(os.getpid())
        return {"answer": 42}

    assert _call(work, notes=notes) == {"answer": 42}
    assert notes[0] == "first"
    assert notes[1] != os.getpid()


@fork_only
def test_exception_of_the_child_is_raised_here():
    def work(note):
        raise KeyError("gone")

    with pytest.raises(KeyError, match="gone"):
        _call(work)


@fork_only
def test_child_that_dies_is_an_error_not_a_result():
    with pytest.raises(RuntimeError, match="ended without a result"):
        _call(lambda note: os._exit(3))


@fork_only
def test_call_past_its_limit_is_killed():
    started = time.monotonic()

    with pytest.raises(_bounded_call.TimeLimitExceeded):
        _call(lambda note: time.sleep(120), limit_s=0.2)

    assert time.monotonic() - started < 60


def test_result_larger_than_the_pipe_buffer_comes_back_whole():
    assert _call(lambda note: list(range(200_000))) == list(range(200_000))


@fork_only
def test_message_that_stops_half_way_ends_at_the_limit(monkeypatch):
    def half(self, value):
        self._sink.write(_bounded_call._HEADER.pack(1 << 20) + b"partial")
        time.sleep(120)

    monkeypatch.setattr(_bounded_call._Sender, "send", half)  # forked with it
    started = time.monotonic()

    with pytest.raises(_bounded_call.TimeLimitExceeded):
        _call(lambda note: None, limit_s=0.5)

    assert time.monotonic() - started < 60


@fork_only
def test_result_delivered_after_the_limit_is_not_accepted():
    def work(note):
        note("first")
        return list(range(200_000))  # more than the pipe holds

    with pytest.raises(_bounded_call.TimeLimitExceeded):
        _call(work, limit_s=1.0, on_note=lambda value: time.sleep(1.5))


@pytest.mark.parametrize("answered", [True, False])
def test_worker_the_host_already_reaped_is_not_signalled(monkeypatch, answered):
    def reaped(*args):
        raise ChildProcessError

    signalled: list = []
    monkeypatch.setattr(os, "waitpid", reaped, raising=False)
    monkeypatch.setattr(os, "WNOHANG", 1, raising=False)
    monkeypatch.setattr(_bounded_call, "_kill", lambda *a: signalled.append(a))

    _bounded_call._end(12345, None, answered=answered)

    assert signalled == []


@fork_only
def test_caller_that_ignores_sigchld_gets_the_result_and_sends_no_signal(monkeypatch):
    signalled: list = []
    monkeypatch.setattr(_bounded_call, "_kill", lambda *a: signalled.append(a))
    previous = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        assert _call(lambda note: 7) == 7
    finally:
        signal.signal(signal.SIGCHLD, previous)
    assert signalled == []


@pytest.mark.parametrize("pidfd", [None, 9])
def test_kill_goes_through_the_pidfd_where_there_is_one(monkeypatch, pidfd):
    sent: list = []
    monkeypatch.setattr(signal, "SIGKILL", 9, raising=False)
    monkeypatch.setattr(os, "kill", lambda *a: sent.append(("pid", *a)))
    monkeypatch.setattr(
        signal,
        "pidfd_send_signal",
        lambda *a: sent.append(("pidfd", *a)),
        raising=False,
    )

    _bounded_call._kill(4321, pidfd)

    assert sent == [("pid", 4321, 9) if pidfd is None else ("pidfd", 9, 9)]


def test_no_pidfd_where_the_platform_has_none(monkeypatch):
    monkeypatch.delattr(os, "pidfd_open", raising=False)

    assert _bounded_call._open_pidfd(os.getpid()) is None


@fork_only
def test_output_the_caller_had_buffered_is_written_once():
    code = (
        "import sys\n"
        "from klayout_tools import _bounded_call\n"
        "sys.stdout.write('header\\n')\n"
        "_bounded_call.call_with_time_limit(\n"
        "    lambda note: sys.stdout.flush(), 30, on_note=print\n"
        ")\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}

    done = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )

    assert done.stdout == "header\n"


def test_without_fork_the_call_runs_here(monkeypatch):
    monkeypatch.setattr(_bounded_call, "CAN_LIMIT", False)
    notes: list = []

    assert _call(lambda note: note("a") or os.getpid(), notes=notes) == os.getpid()
    assert notes == ["a"]


def test_child_answers_with_its_notes_then_its_return_value():
    writer = _Writer()

    _bounded_call._answer(lambda note: note(1) or 2, writer)

    assert writer.sent == [("note", 1), ("return", 2)]


def test_child_answers_with_the_exception_it_raised():
    writer = _Writer()
    error = ValueError("bad")

    def work(note):
        raise error

    _bounded_call._answer(work, writer)

    assert writer.sent == [("raise", error)]


def test_exception_that_cannot_be_pickled_is_named_by_a_stand_in():
    class Local(Exception):
        pass

    writer = _Writer()

    def work(note):
        raise Local("held")

    _bounded_call._answer(work, writer)

    [(kind, stand_in)] = writer.sent
    assert kind == "raise"
    assert type(stand_in) is RuntimeError
    assert str(stand_in) == "Local: held"


@fork_only
@pytest.mark.parametrize("parent_alive", [True, False])
def test_child_is_bound_to_its_parent(monkeypatch, parent_alive):
    calls: list = []
    libc = SimpleNamespace(prctl=lambda *args: calls.append(("prctl", *args)))
    monkeypatch.setattr(signal, "signal", lambda *args: calls.append(args))
    monkeypatch.setattr(signal, "alarm", lambda s: calls.append(("alarm", s)))
    monkeypatch.setattr(_bounded_call.ctypes, "CDLL", lambda name: libc)
    monkeypatch.setattr(os, "getppid", lambda: 100)
    monkeypatch.setattr(os, "_exit", lambda code: calls.append(("exit", code)))

    _bounded_call._bind_to_parent(100 if parent_alive else 101, 2.5)

    expected = [
        (signum, signal.SIG_DFL)
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGALRM)
    ]
    expected.append(("alarm", 8))
    if sys.platform == "linux":
        expected.append(("prctl", 1, signal.SIGKILL))
    if not parent_alive:
        expected.append(("exit", 1))
    assert calls == expected
