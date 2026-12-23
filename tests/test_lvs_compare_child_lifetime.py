"""The processes behind an LVS compare deadline end with their caller (#10604).

KLayout's comparer holds the GIL for its whole run, so the stand-in here does
too: nothing written in Python can run in the comparing process meanwhile.
"""

from __future__ import annotations

import ctypes
import multiprocessing
import os
import signal
import subprocess
import sys
import time

import pytest

from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_timeout import CompareTimeout, run_with_deadline

pytestmark = pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)

_CALLER = """
import ctypes
from klayout_tools.lvs_timeout import run_with_deadline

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


def test_deadline_ends_the_compare_while_another_fork_holds_the_pipe(monkeypatch):
    """A process forked by another thread inherits the caller's end, so
    closing it does not reach the child: the child has to be told."""
    context = multiprocessing.get_context("fork")
    real_pipe = context.Pipe
    copies: list[int] = []

    def pipe(*args):
        ends = real_pipe(*args)
        copies.append(os.dup(ends[0].fileno()))
        return ends

    monkeypatch.setattr(context, "Pipe", pipe)
    started = time.monotonic()
    try:
        with pytest.raises(CompareTimeout):
            run_with_deadline(_native_compare, 0.2, {})
    finally:
        for copy in copies:
            os.close(copy)

    assert len(copies) == 1
    assert time.monotonic() - started < 4  # less than the grace before a kill
    assert multiprocessing.active_children() == []


def test_compare_process_that_dies_is_an_error():
    with pytest.raises(LvsError, match="exited without a result"):
        run_with_deadline(lambda: os._exit(1), 60, {})


def test_daemonic_worker_gets_an_lvs_error(monkeypatch):
    """``multiprocessing.Pool`` workers may not start processes."""
    process = multiprocessing.current_process()
    monkeypatch.setitem(process._config, "daemon", True)

    with pytest.raises(LvsError, match="daemonic"):
        run_with_deadline(lambda: True, 60, {})
