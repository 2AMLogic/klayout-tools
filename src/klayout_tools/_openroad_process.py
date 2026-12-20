"""Wait for and clean up an isolated OpenROAD process group and its container."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager


class _PendingSignal:
    """Hold the first signal until Popen has returned a process we can clean up."""

    def __init__(self) -> None:
        self.signum: int | None = None
        self.armed = False

    def handle(self, signum: int, frame) -> None:
        if self.signum is None:
            self.signum = signum
            if self.armed:
                self.arm()

    def arm(self) -> None:
        self.armed = True
        if self.signum == signal.SIGINT:
            raise KeyboardInterrupt
        if self.signum is not None:
            raise SystemExit(128 + self.signum)


@contextmanager
def _termination_signals() -> Iterator[Callable[[], None]]:
    """Unwind the main-thread stage on termination, then restore signal status."""
    pending = _PendingSignal()
    if os.name != "posix" or threading.current_thread() is not threading.main_thread():
        yield pending.arm
        return

    installed = {}
    try:
        for sig, default in (
            (signal.SIGTERM, signal.SIG_DFL),
            (signal.SIGHUP, signal.SIG_DFL),
            (signal.SIGINT, signal.default_int_handler),
        ):
            # Respect an embedding application's handler or ignored signal.
            if signal.getsignal(sig) == default:
                installed[sig] = signal.signal(sig, pending.handle)
        yield pending.arm
    finally:
        for sig, previous in installed.items():
            signal.signal(sig, previous)
        # SIGINT already propagates as KeyboardInterrupt after arming.
        if pending.signum is not None and (
            pending.signum != signal.SIGINT or not pending.armed
        ):
            signal.raise_signal(pending.signum)


#: Seconds the driver waits for the engine before re-entering that wait
#: (issue #9715). A caller's stage deadline can shorten this interval.
#:
#: CPython runs a Python-level signal handler only from the eval loop. The C
#: handler just trips a flag, so a termination signal that arrives while the
#: main thread is already inside C code on its way into a blocking syscall
#: is not acted on until that syscall returns. The driver used to block for
#: the whole stage in one wait, so SIGTERM / SIGHUP / Ctrl-C landing in that
#: window reproduced the #5726 failure: no container kill and no
#: ``interrupted`` record until the engine exited by itself. Re-entering the
#: wait every :data:`~_WAIT_INTERVAL_S` bounds that deferral to one interval.
_WAIT_INTERVAL_S = 1.0


def _linux_group_has_live_members(pgid: int) -> bool:
    """Inspect the group when killpg(0) also sees unreaped zombies."""
    try:
        with os.scandir("/proc") as entries:
            for entry in entries:
                if not entry.name.isdecimal():
                    continue
                try:
                    if os.getpgid(int(entry.name)) != pgid:
                        continue
                    with open(f"{entry.path}/stat", "rb") as stat:
                        # comm can contain spaces or parentheses. Fields after
                        # its closing parenthesis start at state (field 3).
                        fields = stat.read().rsplit(b")", 1)[1].split()
                except (FileNotFoundError, ProcessLookupError):
                    continue  # The process was reaped during the scan.
                if int(fields[2]) != pgid:
                    continue
                # A zombie thread-group leader can still have live threads
                # (num_threads, field 20).
                if fields[0] not in (b"Z", b"X") or int(fields[17]) > 1:
                    return True
    except (OSError, IndexError, ValueError):
        # If procfs cannot be inspected, keep the conservative killpg result.
        return True
    return False


def _group_has_live_members(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # The group exists even if we lack permission to signal it.
    return sys.platform != "linux" or _linux_group_has_live_members(pgid)


def _communicate(
    proc: subprocess.Popen, deadline: float | None = None
) -> tuple[str | bytes | None, str | bytes | None]:
    """``proc.communicate()`` re-entered at every expiry of the wait interval.

    Each call blocks for at most :data:`~_WAIT_INTERVAL_S`, so the eval loop
    gets the main thread back that often and runs the handler
    :func:`_termination_signals` armed. Retrying after ``TimeoutExpired`` is
    supported by ``Popen.communicate``: the output read so far is kept, and
    the call that finally sees the engine exit returns the complete streams,
    file-backed or pipe-backed alike.

    A runner's own timeout or the stage deadline ends the wait. On POSIX a
    bounded stage also waits for children still writing after their wrapper exited.
    """
    while True:
        wait_s = _WAIT_INTERVAL_S
        if deadline is not None:
            wait_s = max(0.0, min(wait_s, deadline - time.monotonic()))
        try:
            stdout, stderr = proc.communicate(timeout=wait_s)
            break
        except subprocess.TimeoutExpired as exc:
            if exc.timeout is None or exc.timeout > wait_s:
                raise
            if deadline is not None and time.monotonic() >= deadline:
                raise
    # A successful communicate may wake at the deadline even when the
    # process exited earlier. Check for remaining work before timing out.
    if deadline is not None and os.name == "posix":
        while _group_has_live_members(proc.pid):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(proc.args, wait_s, stdout, stderr)
            time.sleep(min(remaining, 0.05))
    return stdout, stderr


#: Seconds :func:`_kill_openroad_run` waits after the process-group SIGTERM
#: before escalating to SIGKILL -- enough for the wrapper's EXIT/INT/TERM
#: handler to run its own ``docker kill``.
_KILL_GRACE_S = 5.0


def _kill_container(container_id: str, invocation_id: str) -> None:
    """Best-effort ``docker kill`` of a recorded container; never raises.

    Runs as a subprocess rather than through the group kill because a
    container belongs to no process group of this caller (issue #5726).
    ``docker`` may be absent (the engine cannot know whether ``openroad``
    is a wrapper) -- that failure is as silent as every other
    best-effort step here.
    """
    try:
        owner = subprocess.run(
            [
                "docker",
                "container",
                "inspect",
                "--format",
                '{{ index .Config.Labels "org.klayout-tools.openroad-invocation" }}',
                container_id,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=_KILL_GRACE_S,
        )
        if owner.returncode or owner.stdout.strip() != invocation_id.encode("ascii"):
            return
        subprocess.run(
            ["docker", "kill", container_id],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=_KILL_GRACE_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        pass


def _kill_openroad_run(
    proc: subprocess.Popen, container_id: str | None, invocation_id: str
) -> None:
    """Kill a running engine invocation as thoroughly as possible.

    The child runs under ``start_new_session=True``, so its process group
    (pgid == ``proc.pid``) contains only the wrapper shell and the docker
    client it spawned -- never this process's own group. Three steps, each
    alone sufficient for a working setup, together covering the rest:

    1. SIGTERM to that group: the wrapper's own EXIT/INT/TERM handler
       ``docker kill``s its container on it.
    2. A direct ``docker kill`` of the recorded id: covers an installed
       wrapper whose handler failed. Older wrappers without an invocation
       label receive only the process-group signals.
    3. SIGKILL escalation after :data:`_KILL_GRACE_S`, then a final reap.
    """
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    if container_id:
        _kill_container(container_id, invocation_id)
    try:
        proc.wait(timeout=_KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
    # A reaped wrapper may still have children that ignored the group's SIGTERM.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    if proc.returncode is None:
        try:
            proc.wait(timeout=_KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            pass
