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

#: ``/proc/<pid>/stat`` states of a task that has exited: ``Z`` (zombie) and
#: ``X`` (dead, between reaping and removal). The state is the thread-group
#: leader's alone; its other threads may still be running.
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
    while it is being checked. A zombie leader with a thread still running
    is alive. On a host without procfs the signal-0 probe is all there is,
    and a process that answers it counts as alive.
    """
    if not _answers(pid):
        return False
    try:
        with open(f"/proc/{pid}/stat") as fh:
            # The fields after the parenthesised comm start at state (field 3).
            fields = fh.read().rsplit(")", 1)[1].split()
        state, num_threads = fields[0], int(fields[17])  # field 20
    except (OSError, IndexError):
        # ENOENT / ESRCH: reaped since the probe. Or there is no procfs to
        # read: asking again tells a vanished process from an unreadable host.
        return _answers(pid)
    return state not in _EXITED or num_threads > 1
