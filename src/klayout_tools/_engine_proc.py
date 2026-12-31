"""Run an engine subprocess in its own process group and reap the whole tree.

``subprocess.run(..., timeout=...)`` kills only the direct child. For yosys
that leaves the ``yosys-abc -s`` grandchild behind as an orphan (issue #5871),
holding a pipe end and host resources on a shared worker.

:func:`run_in_group` keeps calling :func:`subprocess.run` (so existing test
mocks of ``subprocess.run`` keep working) but starts the child as its own
session leader and ``killpg``s the group on every exit path: normal return,
timeout, non-zero exit, and ``KeyboardInterrupt``/any other ``BaseException``.
Exceptions are re-raised unchanged, so callers' ``TimeoutExpired`` / ``OSError``
handling is untouched.

:func:`run_with_group_stop` is the form for a command a *user* declared (``klt
signoff``, issue #11165). It differs in two ways: the group is stopped with a
signal it can handle first and SIGKILL only after a grace period, so the
command can clean up; and only a timeout or an interrupt stops it -- a command
that finishes by itself is left as it is.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from typing import IO, Any

from ._openroad_process import (
    _communicate,
    _group_has_live_members,
    _termination_signals,
)

#: Seconds :func:`run_with_group_stop` waits after each signal for the group
#: to empty before sending the next one.
TERM_GRACE_S = 5.0

_POLL_S = 0.05
_REAL_POPEN = subprocess.Popen


def _signal_group(pgid: int, name: str) -> None:
    """Send signal ``name`` to group ``pgid``. Never raises, never hits our own."""
    if not hasattr(os, "killpg") or pgid <= 1:
        return
    try:
        if pgid == os.getpgrp():
            return
        os.killpg(pgid, getattr(signal, name))
    except OSError:  # ProcessLookupError: group already gone; EPERM: not ours
        pass


def _kill_group(pgid: int) -> None:
    """SIGKILL process group ``pgid``."""
    _signal_group(pgid, "SIGKILL")


def _group_gone(proc: subprocess.Popen) -> bool:
    """Reap ``proc`` if it has exited, then report whether its group is empty."""
    return proc.poll() is not None and not _group_has_live_members(proc.pid)


def _await_group(proc: subprocess.Popen, wait_s: float) -> None:
    """Wait up to ``wait_s`` for ``proc``'s group to empty.

    The pipes are drained meanwhile, so a signal handler that prints cannot
    block on a full one.
    """
    drained = False
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline and not _group_gone(proc):
        if drained:
            time.sleep(_POLL_S)
            continue
        try:
            _REAL_POPEN.communicate(proc, timeout=_POLL_S)
            drained = True
        except subprocess.TimeoutExpired:
            pass
        except ValueError:  # text mode: the stop cut a character in half
            drained = True


def _stop_group(proc: subprocess.Popen, grace_s: float, names: list[str]) -> None:
    """Send ``proc``'s group each of ``names`` in turn, then SIGKILL the rest.

    Each signal gets up to ``grace_s``. The SIGKILL is sent however the waits
    end, including by an interrupt that arrives during one.
    """
    try:
        for name in names:
            _signal_group(proc.pid, name)
            _await_group(proc, grace_s)
    finally:
        _signal_group(proc.pid, "SIGKILL")
        _REAL_POPEN.kill(proc)  # a child that moved itself out of the group
        # Delivery is asynchronous: do not return while a member still runs.
        _await_group(proc, grace_s)


_local = threading.local()
_install_lock = threading.Lock()
_install_refs = 0


class _RecordingPopen(_REAL_POPEN):
    """Popen that records its pid on the calling thread's active recorder.

    Under :func:`run_with_group_stop` it also carries that call's
    ``(grace_s, arm)``, which turns ``kill`` -- what :func:`subprocess.run`
    calls on a timeout or an interrupt, before any caller sees either -- into
    a stop of the whole group.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._group_stop = getattr(_local, "group_stop", None)
        super().__init__(*args, **kwargs)
        pids = getattr(_local, "pids", None)
        if pids is not None:
            pids.append(self.pid)

    def communicate(self, *args: Any, **kwargs: Any) -> Any:
        if self._group_stop is not None:
            self._group_stop[1]()  # a signal held during the spawn raises here
        return super().communicate(*args, **kwargs)

    def kill(self) -> None:
        if self._group_stop is None or not hasattr(os, "killpg"):
            super().kill()
            return
        names = ["SIGTERM"]
        # Ctrl-C is passed on as itself first: a Python child (a nested ``klt``
        # with engines in groups of their own) unwinds on SIGINT, not SIGTERM.
        # ``subprocess.run`` calls this from the ``except`` block that caught it.
        if isinstance(sys.exc_info()[1], KeyboardInterrupt):
            names.insert(0, "SIGINT")
        _stop_group(self, self._group_stop[0], names)


def _install() -> None:
    global _install_refs
    with _install_lock:
        _install_refs += 1
        subprocess.Popen = _RecordingPopen  # type: ignore[misc]


def _uninstall() -> None:
    global _install_refs
    with _install_lock:
        _install_refs -= 1
        if _install_refs == 0:
            subprocess.Popen = _REAL_POPEN  # type: ignore[misc]


def run_in_group(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """``subprocess.run(argv, start_new_session=True, **kwargs)`` + group kill.

    ``subprocess.run`` hides its ``Popen``, and the pid is not carried on a
    ``TimeoutExpired``; a thread-local recording ``Popen`` (installed only
    for the duration of the call) captures it. The child is its own session
    leader, so pgid == pid; ``run`` has already reaped the child by the time
    we kill, but the group persists while any grandchild lives, so
    ``killpg(pid)`` still reaches it. Callers that mock ``subprocess.run``
    simply never record a pid and nothing is killed.

    The pid recording patches :attr:`subprocess.Popen` process-globally for
    the duration of the call: ``_install()`` replaces any value already in
    place (including a third-party patch), and ``_uninstall()`` restores the
    import-time ``Popen`` when the refcount reaches zero, so patches applied
    before or during the call do not survive it. Code that patches
    ``subprocess.Popen`` should not run concurrently with this function.
    """
    kwargs["start_new_session"] = True
    previous = getattr(_local, "pids", None)
    pids: list[int] = []
    _local.pids = pids
    _install()
    try:
        return subprocess.run(argv, **kwargs)
    finally:
        _uninstall()
        _local.pids = previous
        for pid in pids:
            _kill_group(pid)


def run_with_group_deadline(
    argv: list[str],
    *,
    stdout: IO[bytes],
    stderr: IO[bytes],
    deadline: float,
    on_timeout: Callable[[int], None],
) -> int:
    """Wait for a file-backed engine and its POSIX process group. At the
    monotonic deadline, let the caller sample the group before killing it."""
    with (
        _termination_signals() as arm,
        subprocess.Popen(
            argv, stdout=stdout, stderr=stderr, start_new_session=os.name == "posix"
        ) as process,
    ):
        try:
            arm()
            try:
                _communicate(process, deadline)
            except subprocess.TimeoutExpired:
                on_timeout(process.pid)
                raise
        except BaseException:
            _kill_group(process.pid)
            process.kill()
            raise
        return process.wait()


def run_with_group_stop(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
    """``subprocess.run`` in a new session, stopping the whole group on a
    timeout or an interrupt.

    On ``TimeoutExpired``, and on any other exception out of the wait, the
    group gets SIGTERM (after a SIGINT for a ``KeyboardInterrupt``), then
    SIGKILL, :data:`TERM_GRACE_S` apart, before the exception is re-raised. A
    normal return signals nothing.

    A new session no longer receives the signals sent to this process's group
    (Ctrl-C, a CI job's SIGTERM), so while the command runs on the main thread
    SIGINT, SIGTERM and SIGHUP are turned into an interrupt of the wait, and
    this process still ends as interrupted. SIGKILL cannot be forwarded.

    Callers that mock ``subprocess.run`` spawn nothing and signal nothing. The
    :func:`run_in_group` note on patching ``subprocess.Popen`` applies here.
    """
    kwargs["start_new_session"] = True
    previous = getattr(_local, "group_stop", None)
    with _termination_signals() as arm:
        _local.group_stop = (TERM_GRACE_S, arm)
        _install()
        try:
            return subprocess.run(argv, **kwargs)
        finally:
            _uninstall()
            _local.group_stop = previous
