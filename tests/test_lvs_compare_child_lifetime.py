"""The processes behind an LVS compare deadline end with their caller (#10604).

KLayout's comparer holds the GIL for its whole run, so the stand-in here does
too: nothing written in Python can run in the comparing process meanwhile.
"""

from __future__ import annotations

import ctypes
import multiprocessing
import os
import select
import signal
import subprocess
import sys
import time
from contextlib import suppress

import pytest

from klayout_tools import lvs_timeout
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_timeout import CompareTimeout, run_with_deadline

pytestmark = pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)

_CALLER = """
import ctypes
import signal
from klayout_tools.lvs_timeout import run_with_deadline

# Ignored when the test run itself was started that way, as by `nohup ... &`.
signal.signal(signal.SIGINT, signal.default_int_handler)

def compare():
    print("comparing", flush=True)
    ctypes.PyDLL(None).sleep(60)

run_with_deadline(compare, 60, {})
"""


def _native_compare() -> bool:
    ctypes.PyDLL(None).sleep(60)
    return True


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL, signal.SIGINT])
def test_killed_caller_leaves_no_process_behind(signum):
    caller = subprocess.Popen(
        [sys.executable, "-c", _CALLER], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        assert caller.stdout.readline() == b"comparing\n"
        os.kill(caller.pid, signum)
        # Every process of the run holds these pipes, so they reach their end
        # only once the last one is gone.
        caller.communicate(timeout=20)
    finally:
        caller.kill()
    assert caller.returncode != 0


def test_interrupt_before_the_wait_begins_reaps_the_worker():
    """A Ctrl-C can land once the supervisor's exit is registered but before
    anything waits for the result (issue #11923). Raise it exactly there."""
    script = """
import contextlib
import ctypes
import os
import signal
from klayout_tools import lvs_timeout

# Only a supervisor that is told to stop can end within the test's patience.
lvs_timeout._TERMINATE_GRACE_S = 120
# Ignored when the test run itself was started that way, as by `nohup ... &`.
signal.signal(signal.SIGINT, signal.default_int_handler)
started, report = os.pipe()

def compare():
    os.write(report, str(os.getpid()).encode())
    ctypes.PyDLL(None).sleep(60)

enter_context = contextlib.ExitStack.enter_context

def interrupt_after_registering(stack, context):
    # Entering a generator context manager drops its ``func``.
    forks = getattr(context, "func", None) is lvs_timeout._fork_child.__wrapped__
    entered = enter_context(stack, context)
    if forks:
        print(os.read(started, 32).decode(), flush=True)  # the worker is up
        signal.raise_signal(signal.SIGINT)
    return entered

contextlib.ExitStack.enter_context = interrupt_after_registering
lvs_timeout.run_with_deadline(compare, 60, {})
"""
    caller = subprocess.Popen(
        [sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    worker_pid = None
    try:
        readable, _, _ = select.select([caller.stdout], [], [], 15)
        assert readable
        worker_pid = int(caller.stdout.readline())
        _, stderr = caller.communicate(timeout=20)
        assert caller.returncode != 0
        assert b"KeyboardInterrupt" in stderr
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)
    finally:
        caller.kill()
        if worker_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(worker_pid, signal.SIGKILL)
        caller.wait()


def test_a_supervisor_that_must_be_killed_takes_the_worker_with_it(monkeypatch):
    monkeypatch.setattr(lvs_timeout, "_TERMINATE_GRACE_S", 0.2)
    pids = multiprocessing.get_context("fork").Array("i", 2, lock=False)
    alive, held = os.pipe()  # every process forked from here holds ``held``

    def compare():
        pids[:] = [os.getppid(), os.getpid()]
        os.kill(os.getppid(), signal.SIGSTOP)  # deaf to "stop" from here on
        return _native_compare()

    try:
        with pytest.raises(CompareTimeout):
            run_with_deadline(compare, 1, {})
        os.close(held)
        held = None
        # End of file: neither the supervisor nor the worker is left.
        assert select.select([alive], [], [], 10)[0]
    finally:
        for pid in pids:
            if pid > 0:
                with suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        os.close(alive)
        if held is not None:
            os.close(held)


def _assert_group_sigterm_reaps_the_worker(script):
    """Run ``script``, a caller in a session of its own whose worker prints
    its PID, and SIGTERM the caller's group once that worker is up: the caller
    ends as its handler says, with the worker gone, before any cleanup."""
    caller = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    worker_pid = None
    try:
        readable, _, _ = select.select([caller.stdout], [], [], 15)
        assert readable
        worker_pid = int(caller.stdout.readline())
        os.killpg(caller.pid, signal.SIGTERM)
        _, stderr = caller.communicate(timeout=5)
        assert caller.returncode == 128 + signal.SIGTERM, stderr
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)
    finally:
        caller.kill()
        if worker_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(worker_pid, signal.SIGKILL)
        caller.wait()


def test_group_termination_with_a_host_handler_reaps_the_worker():
    script = """
import os
import signal
import time
from klayout_tools.lvs_timeout import run_with_deadline

signal.signal(signal.SIGTERM, lambda signum, frame: os._exit(128 + signum))

def compare():
    # Model a native compare that cannot act on SIGTERM while it is running.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    print(os.getpid(), flush=True)
    time.sleep(60)

run_with_deadline(compare, 60, {})
"""
    _assert_group_sigterm_reaps_the_worker(script)


def test_group_termination_pending_in_the_caller_reaps_the_worker():
    """The signal that trips the host's handler does not always interrupt the
    caller's wait for the result (issue #12515). CPython runs a Python-level
    handler only from the eval loop, so one left pending while the main thread
    is in a blocking poll is not run until that poll returns: with one poll
    per heartbeat, 30 s here, while the supervisor and the worker held the
    caller's pipes open. Make the state on demand: the kernel gives the
    group's SIGTERM to a thread that does not block it, so with the main
    thread blocking it only a sibling thread takes the signal, and the
    handler is pending in the main thread throughout its wait."""
    script = """
import os
import signal
import threading
import time
from klayout_tools.lvs_timeout import run_with_deadline

signal.signal(signal.SIGTERM, lambda signum, frame: os._exit(128 + signum))

def compare():
    # Model a native compare that cannot act on SIGTERM while it is running.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    print(os.getpid(), flush=True)
    time.sleep(60)

signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
taking = threading.Event()

def sibling():
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    taking.set()
    time.sleep(120)

threading.Thread(target=sibling, daemon=True).start()
taking.wait()
run_with_deadline(compare, 60, {})
"""
    _assert_group_sigterm_reaps_the_worker(script)


def test_normal_exit_during_a_daemon_threads_compare_reaps_the_worker():
    script = """
import ctypes
import os
import sys
import threading
from klayout_tools.lvs_timeout import run_with_deadline

def compare():
    print(os.getpid(), flush=True)
    ctypes.PyDLL(None).sleep(60)

threading.Thread(target=run_with_deadline, args=(compare, 60, {}), daemon=True).start()
sys.stdin.readline()
"""
    caller = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        readable, _, _ = select.select([caller.stdout], [], [], 15)
        assert readable
        worker_pid = int(caller.stdout.readline())
        # Let the main thread return normally while the native call holds the GIL.
        _, stderr = caller.communicate(input=b"\n", timeout=5)
        assert caller.returncode == 0, stderr
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)
    finally:
        with suppress(ProcessLookupError):
            os.killpg(caller.pid, signal.SIGKILL)
        caller.wait()


def test_killed_caller_ends_compare_while_a_forked_sibling_holds_the_pipe():
    script = """
import ctypes
import multiprocessing
import os
import threading
import time
from klayout_tools.lvs_timeout import run_with_deadline

ctx = multiprocessing.get_context("fork")
comparing = ctx.Event()

def compare():
    comparing.set()
    ctypes.PyDLL(None).sleep(60)

def sibling():
    print("sibling ready", flush=True)
    os.close(1)
    os.close(2)
    time.sleep(60)

def fork_during_compare():
    comparing.wait()
    ctx.Process(target=sibling).start()

threading.Thread(target=fork_during_compare).start()
run_with_deadline(compare, 60, {})
"""
    caller = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        readable, _, _ = select.select([caller.stdout], [], [], 15)
        assert readable and caller.stdout.readline() == b"sibling ready\n"
        caller.kill()
        # Only the caller, supervisor and compare still hold stdout/stderr.
        # Their pipes must reach EOF while the sibling is still asleep.
        caller.communicate(timeout=5)
        assert caller.returncode == -signal.SIGKILL
    finally:
        os.killpg(caller.pid, signal.SIGKILL)
        caller.wait()


def test_deadline_ends_the_compare_while_another_fork_holds_the_pipe(monkeypatch):
    """A process forked by another thread inherits the caller's end, so
    closing it does not reach the child: the child has to be told."""
    context = multiprocessing.get_context("fork")
    real_pipe = context.Pipe
    copies: list[int] = []
    pids = context.Array("i", 2, lock=False)

    def compare():
        pids[:] = [os.getppid(), os.getpid()]
        return _native_compare()

    def pipe(*args):
        ends = real_pipe(*args)
        copies.append(os.dup(ends[0].fileno()))
        return ends

    monkeypatch.setattr(context, "Pipe", pipe)
    started = time.monotonic()
    try:
        with pytest.raises(CompareTimeout):
            run_with_deadline(compare, 1, {})
    finally:
        for copy in copies:
            os.close(copy)

    assert len(copies) == 1
    assert time.monotonic() - started < 4  # less than the grace before a kill
    for pid in pids:
        assert pid > 0
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_compare_process_that_dies_is_an_error():
    with pytest.raises(LvsError, match="exited without a result"):
        run_with_deadline(lambda: os._exit(1), 60, {})


def test_compare_exception_reaches_the_caller():
    def compare():
        raise RuntimeError("native compare failed")

    with pytest.raises(LvsError, match="RuntimeError: native compare failed"):
        run_with_deadline(compare, 60, {})


def test_daemonic_worker_gets_an_lvs_error(monkeypatch):
    """``multiprocessing.Pool`` workers may not start processes."""
    process = multiprocessing.current_process()
    monkeypatch.setitem(process._config, "daemon", True)

    with pytest.raises(LvsError, match="daemonic"):
        run_with_deadline(lambda: True, 60, {})
