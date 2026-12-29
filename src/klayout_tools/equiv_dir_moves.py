"""Which directories above a proof's inputs were themselves moved (#12009).

A directory's stamp records only its latest change, so one moved away and back
while entries are created in it reads exactly like a busy one. Linux inotify
reports a directory's own move, and nothing for those entries.
"""

from __future__ import annotations

import ctypes
import os
import sys
import weakref
from collections.abc import Iterable

_IN_DELETE_SELF = 0x400
_IN_MOVE_SELF = 0x800

#: ``statfs`` types of file systems that only this kernel writes. inotify says
#: nothing about a move another machine makes on a network file system.
_LOCAL_FILE_SYSTEMS = frozenset(
    {
        0xEF53,  # ext2, ext3, ext4
        0x58465342,  # XFS
        0x9123683E,  # Btrfs
        0x01021994,  # tmpfs
        0x794C7630,  # overlayfs
        0xF2F52010,  # F2FS
        0x2FC12FC1,  # ZFS
    }
)


class DirectoryMoves:
    """One inotify instance. Where a directory cannot be watched (not Linux,
    no permission or watches left, a remote file system) it is left out of
    :meth:`watch`'s result, and the caller has only its stamps to go on."""

    def __init__(self) -> None:
        self._events = 0
        self._fd = -1
        if sys.platform != "linux":
            return
        self._libc = ctypes.CDLL(None)
        # IN_NONBLOCK and IN_CLOEXEC are the O_ flags of the same names.
        self._fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self._fd >= 0:
            weakref.finalize(self, os.close, self._fd)

    def watch(self, directories: Iterable[str]) -> frozenset[str]:
        """Those of ``directories`` whose moves :meth:`count` will now report.
        Watched again on every call: a path may name a new directory."""
        if self._fd < 0:
            return frozenset()
        mask = _IN_DELETE_SELF | _IN_MOVE_SELF
        return frozenset(
            path
            for path in directories
            if self._is_local(path)
            and self._libc.inotify_add_watch(self._fd, os.fsencode(path), mask) >= 0
        )

    def count(self) -> int:
        """Grows whenever a watched directory has moved since the last call.
        Every event counts, a lost queue or a dropped watch included."""
        while self._fd >= 0:
            try:
                os.read(self._fd, 4096)
            except BlockingIOError:
                break
            self._events += 1
        return self._events

    def _is_local(self, path: str) -> bool:
        # ``struct statfs`` starts with ``f_type``, a long; its size is smaller.
        buffer = ctypes.create_string_buffer(512)
        if self._libc.statfs(os.fsencode(path), buffer) != 0:
            return False
        kind = ctypes.c_long.from_buffer(buffer).value & 0xFFFFFFFF
        return kind in _LOCAL_FILE_SYSTEMS
