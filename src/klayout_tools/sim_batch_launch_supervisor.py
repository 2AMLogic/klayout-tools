"""Run one fleet launcher so its whole process group ends with the client
(issue #11158).

``sim_batch_launch_process`` starts this file as a script, in a fresh
interpreter and a **session of its own**::

    python -I -S <this file> <lifeline-fd> <status-fd> <grace-s> <argv>...

The launcher runs in a second process group, so the whole of it can be
signalled from here without signalling this process. The client holds the only
write end of the *lifeline* pipe. Its end-of-file -- the client closed it, or
died in any way, SIGKILL of its whole process group included -- means stop:
SIGTERM to the launcher's group, ``grace-s`` for its exit handlers (2am's
provisioner releases its capacity reservation in one), then SIGKILL.
SIGINT, SIGTERM and SIGHUP sent to this process mean the same.

The launcher is admitted by the forked child itself, as its last step before
``exec`` (:func:`_admit`): a stop seen by then means it never runs. A launcher
that exits leaves nothing behind either -- what is still in its group is ended
the same way before the result is reported. That does not wait for its output
to end: a child that inherited a stream may hold it open for good.

The launcher's output is relayed rather than inherited, so that a launcher
whose client is gone does not die of SIGPIPE half-way through its cleanup.

The forked launcher writes its PID and a newline to the status pipe before
admission. The supervisor writes the final result after cleanup: ``done
<returncode>``, ``stopped``, ``not-started`` or ``error <errno>``. Standard
library only: this file runs outside the package.
"""

from __future__ import annotations

import functools
import os
import select
import selectors
import signal
import subprocess
import sys
import time

_TICK_S = 0.05
#: What an exited launcher's output gets to end by itself (a helper still
#: flushing it) before its group is signalled.
_LINGER_S = 1.0
#: Bound on relaying what is left once the group is gone.
_DRAIN_S = 1.0


def _signal_group(pgid: int, signum: int) -> bool:
    """Send ``signum`` to the group; ``False`` once it has no process left."""
    try:
        os.killpg(pgid, signum)
    except ProcessLookupError:
        return False
    except PermissionError:  # something is there that we cannot signal
        return True
    return True


def _forward(sink: int, data: bytes) -> bool:
    """Write all of ``data``; ``False`` when the client can no longer read."""
    try:
        while data:
            data = data[os.write(sink, data) :]
    except OSError:
        return False
    return True


def _relay(
    selector: selectors.BaseSelector, sinks: dict[int, int | None], fd: int
) -> None:
    """Pass one chunk of the launcher's output on; forget a finished stream."""
    data = os.read(fd, 65536)
    sink = sinks[fd]
    if not data:
        selector.unregister(fd)
        del sinks[fd]
    elif sink is not None and not _forward(sink, data):
        sinks[fd] = None


def _turn(
    selector: selectors.BaseSelector, sinks: dict[int, int | None], lifeline: int
) -> bool:
    """Handle what is readable now; whether the lifeline closed."""
    closed = False
    for key, _events in selector.select(_TICK_S):
        if key.fd == lifeline:
            closed = True
        else:
            _relay(selector, sinks, key.fd)
    return closed


def _drain(selector: selectors.BaseSelector, sinks: dict[int, int | None]) -> None:
    """Relay what an ended group left in its pipes. Never waits for a process
    that left the group and still holds one."""
    until = time.monotonic() + _DRAIN_S
    while sinks and time.monotonic() < until and (ready := selector.select(0)):
        for key, _events in ready:
            _relay(selector, sinks, key.fd)


def _ended(launcher: subprocess.Popen[bytes], kill_at: float) -> bool:
    """Whether a stopped launcher's group is gone, killing it when due."""
    code = launcher.poll()  # reaps the leader, so that the group can empty
    if code is not None and not _signal_group(launcher.pid, 0):
        return True
    if time.monotonic() < kill_at:
        return False
    _signal_group(launcher.pid, signal.SIGKILL)
    launcher.wait()
    return True


def _watch(
    launcher: subprocess.Popen[bytes],
    selector: selectors.BaseSelector,
    lifeline: int,
    signalled: list[int],
    grace_s: float,
) -> str:
    sinks: dict[int, int | None] = {}
    status = "stopped"
    for stream, sink in ((launcher.stdout, 1), (launcher.stderr, 2)):
        assert stream is not None
        selector.register(stream.fileno(), selectors.EVENT_READ)
        sinks[stream.fileno()] = sink

    linger_until: float | None = None
    kill_at: float | None = None
    while True:
        closed = _turn(selector, sinks, lifeline)
        if kill_at is None:
            if linger_until is None and launcher.poll() is not None:
                # The result stands, but is reported only once the group is
                # gone: a descendant may still be in it.
                status = f"done {launcher.returncode}"
                linger_until = time.monotonic() + _LINGER_S
            finished = linger_until is not None and (
                not sinks or time.monotonic() >= linger_until
            )
            if finished or closed or signalled:
                selector.unregister(lifeline)
                _signal_group(launcher.pid, signal.SIGTERM)
                kill_at = time.monotonic() + grace_s
        if kill_at is not None and _ended(launcher, kill_at):
            _drain(selector, sinks)
            return status


def _catch_signals() -> list[int]:
    """Record SIGINT, SIGTERM and SIGHUP sent to this process."""
    signalled: list[int] = []
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        # Caught handlers reset on exec, so the launcher gets the defaults.
        if signal.getsignal(signum) != signal.SIG_IGN:
            signal.signal(signum, lambda num, _frame: signalled.append(num))
    return signalled


def _admit(lifeline: int, signalled: list[int], status_fd: int | None = None) -> None:
    """Refuse a launch that was withdrawn: ``preexec_fn``, so this runs in the
    forked launcher as its last step before ``exec``. A lifeline cut by now is
    ordered before the launch, which then never runs; one cut later stops a
    launcher that had started."""
    if status_fd is not None:
        # Even if the supervisor stalls during Popen, no launcher can pass
        # the lifeline check without first identifying its process group.
        os.write(status_fd, f"{os.getpid()}\n".encode("ascii"))
    poller = select.poll()
    poller.register(lifeline, select.POLLIN)
    if signalled or poller.poll(0):
        raise RuntimeError("launch withdrawn")


def supervise(
    lifeline: int, grace_s: float, argv: list[str], status_fd: int | None = None
) -> str:
    """Run ``argv`` until it ends or the lifeline closes; return the status."""
    signalled = _catch_signals()
    selector = selectors.DefaultSelector()
    selector.register(lifeline, selectors.EVENT_READ)
    try:
        launcher = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            preexec_fn=functools.partial(_admit, lifeline, signalled, status_fd),
        )
    except subprocess.SubprocessError:  # what a raising ``preexec_fn`` becomes
        return "not-started"
    except OSError as exc:
        return f"error {exc.errno}"
    return _watch(launcher, selector, lifeline, signalled, grace_s)


if __name__ == "__main__":
    lifeline_fd, status_fd = int(sys.argv[1]), int(sys.argv[2])
    status = supervise(lifeline_fd, float(sys.argv[3]), sys.argv[4:], status_fd)
    try:
        os.write(status_fd, status.encode("ascii"))
    except BrokenPipeError:  # nobody is left to tell
        pass
