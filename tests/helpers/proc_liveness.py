"""Is a test-owned process gone yet? (issue #11445)

The process-group teardown tests check a timed-out command's grandchild
the moment the call returns. By then the orphan is usually a zombie
waiting for its reaper: ``os.kill(pid, 0)`` still succeeds and only
``/proc/<pid>/stat`` tells the truth. The reaper can land between those
two steps, and a check that reads the failed read as "alive" then reports
a process that is gone -- which is how #11445 ejected #10413 from the
merge queue."""

from __future__ import annotations

import os

#: ``/proc/<pid>/stat`` states of a process that has exited and only awaits
#: reaping: ``Z`` (zombie) and ``X`` (dead, between reaping and removal).
_EXITED = ("Z", "X")


def _answers(pid: int) -> bool:
    """``os.kill(pid, 0)``: a zombie still answers it; a reaped process does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def alive(pid: int) -> bool:
    """Whether ``pid`` is a live process.

    An exited zombie counts as gone, and so does a process that is reaped
    while it is being checked. On a host without procfs the signal-0 probe
    is all there is, and a process that answers it counts as alive.
    """
    if not _answers(pid):
        return False
    try:
        with open(f"/proc/{pid}/stat") as fh:
            state = fh.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        # ENOENT / ESRCH: reaped since the probe. Or there is no procfs to
        # read: asking again tells a vanished process from an unreadable host.
        return _answers(pid)
    return state not in _EXITED
