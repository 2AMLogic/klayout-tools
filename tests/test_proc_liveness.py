"""``helpers.proc_liveness.alive`` on a process that exits while it is being
checked (issue #11445).

The teardown tests check a grandchild right after the call returns, while
it is typically a zombie awaiting its reaper. A check that first probes
with ``kill(pid, 0)`` and then reads procfs must take the reaper landing
between the two as "gone", not as "alive"."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from helpers import proc_liveness

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="reads procfs")


@pytest.fixture
def sleeper():
    proc = subprocess.Popen(["sleep", "30"])
    yield proc
    proc.kill()  # a no-op once it has exited
    proc.wait()  # leave neither a sleeper nor a zombie behind


def _state(pid: int) -> str:
    with open(f"/proc/{pid}/stat") as fh:
        return fh.read().rsplit(")", 1)[1].split()[0]


def test_a_live_process_is_alive(sleeper):
    assert proc_liveness.alive(sleeper.pid)


def test_an_exited_zombie_counts_as_gone(sleeper):
    sleeper.kill()
    deadline = time.monotonic() + 30
    while _state(sleeper.pid) != "Z" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert _state(sleeper.pid) == "Z"  # still listed, no longer running
    assert not proc_liveness.alive(sleeper.pid)


def test_a_reaped_process_is_gone(sleeper):
    sleeper.kill()
    sleeper.wait()
    assert not proc_liveness.alive(sleeper.pid)


@pytest.mark.parametrize("reaped", ["before the open", "after the open"])
def test_a_process_reaped_between_the_probe_and_the_read_is_gone(
    monkeypatch, sleeper, reaped
):
    """The reaper wins the race for ``/proc/<pid>/stat``: the read finds no
    entry at all, or an entry that was released after it was opened."""
    real_open = open

    def reaping_open(path, *args, **kwargs):
        stat = str(path) == f"/proc/{sleeper.pid}/stat"
        if stat and reaped == "before the open":
            sleeper.kill()
            sleeper.wait()
        handle = real_open(path, *args, **kwargs)
        if stat:
            sleeper.kill()
            sleeper.wait()
        return handle

    monkeypatch.setattr(proc_liveness, "open", reaping_open, raising=False)
    assert not proc_liveness.alive(sleeper.pid)


def test_without_procfs_a_process_that_answers_the_probe_is_alive(monkeypatch, sleeper):
    """The same ``ENOENT``, but the process is right there: nothing to read,
    so the probe's answer stands (the check must not go vacuous)."""

    def no_procfs(path, *args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", path)

    monkeypatch.setattr(proc_liveness, "open", no_procfs, raising=False)
    assert proc_liveness.alive(sleeper.pid)
