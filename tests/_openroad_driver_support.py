"""Driver-side harness for the OpenROAD container-lifetime tests.

``test_install_openroad_docker.py``'s parametrized signal regression and the
teardown checks beside it share this: launch the engine driver over the stub
Docker runtime, wait for the wrapper to report its container, deliver a group
signal once the driver is parked, and -- on a timeout -- report what the
teardown did instead of a bare ``TimeoutExpired`` (issue #9711).
"""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

import pytest

from klayout_tools._openroad_process import _KILL_GRACE_S

_SRC = Path(__file__).resolve().parent.parent / "src"
_RUNNING = "container.running"
_ACTIVITY = "docker.activity"
#: The procfs the liveness reads go through; a test repoints it at a
#: scratch tree to stand in for kernel task states it cannot stage on demand.
_PROCFS = Path("/proc")

_DRIVER = (
    "from klayout_tools._openroad_engine import run_openroad; "
    "run_openroad('stage.tcl', 'metrics.json', error_cls=RuntimeError, "
    "container_id_wait_s={poll_s})"
)

#: Seconds the driver gets to exit after its group is signalled. The engine's
#: own teardown is bounded by four sequential ``_KILL_GRACE_S`` waits
#: (ownership inspection, container kill, wrapper SIGTERM grace, SIGKILL
#: reap -- ``_openroad_process._kill_openroad_run``), so the harness must
#: outlast that whole path or it cuts off a cleanup the engine still considers
#: valid and reports it as a hang. A healthy driver exits ~15 ms after the
#: signal (Python 3.10.22, 2026-12-10).
DRIVER_EXIT_TIMEOUT_S = 4 * _KILL_GRACE_S + 10.0

_HANDSHAKE_TIMEOUT_S = 10.0
_PARK_TIMEOUT_S = 10.0
_SETTLE_S = 0.2


def _main_thread(pid: int) -> str:
    """The main thread's scheduler state and wait channel (Linux), else ``""``."""
    task = Path(f"/proc/{pid}/task/{pid}")
    try:
        state = (task / "stat").read_text().rsplit(")", 1)[-1].split()[0]
        wchan = (task / "wchan").read_text().strip()
    except (OSError, IndexError):
        return ""
    return f"state {state} in {wchan}" if wchan not in ("", "0") else f"state {state}"


def wait_until_parked(pid: int, timeout_s: float = _PARK_TIMEOUT_S) -> None:
    """Block until the driver's main thread sleeps, so a signal interrupts it.

    CPython runs a Python-level signal handler from the eval loop, so a signal
    delivered while the main thread is still in C code on its way into a
    blocking syscall is not handled until that syscall returns. SIGTERM a few
    microseconds before ``communicate()`` blocked in ``waitpid`` therefore
    tripped the driver's C handler yet left the wrapper running until the
    stub's hold expired (issue #9711: the old harness hung once in ~1200 runs
    and twice more with that window widened by instrumentation; the wakeup fd
    held the signal while the ``waitpid`` call never returned). An
    already-sleeping thread is woken by the signal and the ``EINTR`` reaches
    ``PyErr_CheckSignals``. Without ``/proc`` settle instead, as the
    wrapper-level test does.
    """
    stat = Path(f"/proc/{pid}/task/{pid}/stat")
    if not stat.exists():
        time.sleep(_SETTLE_S)
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            state = stat.read_text().rsplit(")", 1)[-1].split()[0]
        except (OSError, IndexError):
            return  # the driver exited
        if state == "S":
            return
        time.sleep(0.005)
    pytest.fail(
        f"driver {pid} never blocked waiting on the wrapper: main thread "
        f"{_main_thread(pid)}",
        pytrace=False,
    )


def _task_stat(pid: int) -> tuple[str, list[str]]:
    """``/proc/<pid>/stat`` as the task's comm and the fields after it."""
    comm, _, rest = (_PROCFS / f"{pid}/stat").read_text().rpartition(")")
    fields = rest.split()
    if not fields:
        raise IndexError(f"no fields after the comm of pid {pid}")
    return comm.rpartition("(")[2], fields


def alive(pid: int | None) -> bool:
    """Whether ``pid`` names a live process. A zombie does not count, and
    neither does ``X``: what procfs reports once the reaper has claimed a
    zombie and not yet let go of it (issue #10017). Neither can run again."""
    if pid is None:
        return False
    try:
        state = _task_stat(pid)[1][0]
    except (OSError, IndexError):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        return True
    return state not in ("Z", "X")


def describe(pid: int | None) -> str:
    """What the kernel says about ``pid`` now, for the report of a survivor:
    its state, parent, process group and session, or why it cannot be read."""
    if pid is None:
        return "no pid"
    try:
        comm, fields = _task_stat(pid)
    except OSError as exc:
        return f"pid {pid}: {errno.errorcode.get(exc.errno, exc.errno)}"
    except IndexError:
        return f"pid {pid}: unparsable stat"
    return (
        f"pid {pid} ({comm}): state {fields[0]}, ppid {fields[1]}, "
        f"pgrp {fields[2]}, session {fields[3]}"
    )


class DriverRun:
    """A driver launched over the stub runtime, with its teardown evidence."""

    def __init__(self, driver: subprocess.Popen, cwd: Path) -> None:
        self.driver = driver
        self.cwd = cwd
        self.running = cwd / _RUNNING
        self.activity = cwd / _ACTIVITY
        self.wrapper_pid: int | None = None
        #: Stub calls logged before the signal; ``calls()[calls_at_signal:]``
        #: are the teardown's.
        self.calls_at_signal = 0
        #: What each step of :meth:`reap` did, for the report of a survivor.
        self.teardown: list[str] = []

    @classmethod
    def start(
        cls, cwd: Path, env: Mapping[str, str], poll_s: float, prelude: str = ""
    ) -> DriverRun:
        """Run ``run_openroad`` in its own session; ``prelude`` is Python run
        first in the driver (ignore a signal, shrink a grace, ...)."""
        (cwd / "stage.tcl").write_text("exit")
        driver = subprocess.Popen(
            [sys.executable, "-c", prelude + _DRIVER.format(poll_s=poll_s)],
            env=dict(
                env,
                PATH=f"{cwd / 'dest'}{os.pathsep}{env['PATH']}",
                PYTHONPATH=str(_SRC),
                STUB_RUNNING=str(cwd / _RUNNING),
                DOCKER_ACTIVITY_LOG=str(cwd / _ACTIVITY),
            ),
            cwd=cwd,
            start_new_session=True,
        )
        return cls(driver, cwd)

    def wait_for_wrapper(
        self,
        container_id: str,
        *,
        recorded: bool,
        timeout_s: float = _HANDSHAKE_TIMEOUT_S,
    ) -> int:
        """Wait for the stub's running marker and the driver's container ID
        and return the wrapper's pid. ``recorded`` waits for the ID the driver
        polled at launch, covering a recorded launch ID; otherwise for the
        cidfile a cold pull populates after that poll expired.

        The pid is kept the moment the marker supplies it, not once the ID
        also appears: the wrapper leads its own session, so a handshake that
        times out still leaves it for :meth:`reap` to find.
        """
        named = "invocation.json" if recorded else "container.cid"
        deadline = time.monotonic() + timeout_s
        while True:
            if self.running.exists():
                self.wrapper_pid = int(self.running.read_text())
                if any(
                    container_id in p.read_text()
                    for p in self.cwd.glob(f"openroad-logs/*/{named}")
                ):
                    return self.wrapper_pid
            assert time.monotonic() < deadline, "wrapper never reported the container"
            time.sleep(0.02)

    def _stub_lines(self) -> list[str]:
        if not self.activity.exists():
            return []
        return self.activity.read_text().splitlines()

    def calls(self) -> list[str]:
        """Stub invocations so far, each tagged with who issued it."""
        issuers = {self.driver.pid: "engine", self.wrapper_pid: "wrapper trap"}
        calls = []
        for line in self._stub_lines():
            pgrp, _, argv = line.partition(" ")
            who = issuers.get(int(pgrp)) if pgrp.isdigit() else None
            words = " ".join(
                word if len(word) <= 16 else word[:12] + "…"
                for word in argv.split()[:2]
            )
            calls.append(f"[{who or f'pgrp {pgrp}'}] {words}")
        return calls

    def signal(self, sig: int, timeout_s: float = DRIVER_EXIT_TIMEOUT_S) -> float:
        """Signal the driver's group and return the seconds until it exited.

        A driver that outlives ``timeout_s`` fails with the teardown evidence.
        """
        wait_until_parked(self.driver.pid)
        self.calls_at_signal = logged = len(self._stub_lines())
        signalled = time.monotonic()
        os.killpg(self.driver.pid, sig)
        try:
            self.driver.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            pytest.fail(self._report(timeout_s, logged), pytrace=False)
        return time.monotonic() - signalled

    def _record(self) -> dict | str:
        path = next(self.cwd.glob("openroad-logs/*/invocation.json"), None)
        if path is None:
            return "absent"
        record = json.loads(path.read_text())
        return {
            key: record.get(key) for key in ("outcome", "returncode", "container_id")
        }

    def _report(self, timeout_s: float, logged: int) -> str:
        record = self._record()
        calls = self.calls()[logged:]
        lines = [
            f"driver still alive {timeout_s:g}s after the signal "
            f"(main thread {_main_thread(self.driver.pid)}); wrapper "
            f"{'alive' if alive(self.wrapper_pid) else 'exited'}, container "
            f"{'running' if self.running.exists() else 'removed'}",
            f"invocation record: {record}",
            "docker stub calls since the signal:",
            *([f"  {call}" for call in calls] or ["  <none>"]),
        ]
        unstarted = record == "absent" or record["outcome"] == "running"
        if unstarted and not calls:
            lines.append("  -> the driver never started its termination cleanup")
        return "\n".join(lines)

    def reap(self) -> None:
        """Emergency teardown: leave no driver, wrapper or stub behind.

        The wrapper's group is signalled whether or not the stub's running
        marker is still there -- the marker says what the stub last did, not
        whether anything under the wrapper survives. The group id is the
        wrapper's pid, which the kernel does not hand out again while any
        member lives, so an empty group is a harmless ``ESRCH``. Either way
        the outcome lands in :attr:`teardown`.
        """
        if self.driver.poll() is None:
            self.teardown.append(self._kill_group(self.driver.pid, "driver group"))
        else:
            self.teardown.append(
                f"driver {self.driver.pid} had exited with {self.driver.returncode}"
            )
        if self.wrapper_pid is not None:
            self.teardown.append(self._kill_group(self.wrapper_pid, "wrapper group"))
        self.driver.kill()
        self.driver.wait(timeout=5)

    @staticmethod
    def _kill_group(pgid: int, what: str) -> str:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError as exc:
            return f"{what} {pgid}: {errno.errorcode.get(exc.errno, exc.errno)}"
        return f"{what} {pgid}: SIGKILL sent"
