"""Blocking advisory locks for writers that atomically replace a target."""

import errno
import sys


def lock_writer(fd: int) -> None:
    """Wait for exclusive ownership of a stable lock file. Close it to release."""
    if sys.platform == "win32":
        import msvcrt

        # LK_LOCK waits for ten seconds per attempt. The current writer may
        # take longer, so keep waiting if the region is still locked.
        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError as exc:
                if exc.errno != errno.EDEADLK:
                    raise
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)
