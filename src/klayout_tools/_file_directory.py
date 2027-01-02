"""Validate output paths and keep operations in the directory that was opened."""

from __future__ import annotations

import os
import stat
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path


def checked_file_destination(path: str) -> str:
    """Resolve a regular file for publication. Only the final name may be new."""
    while True:
        parent, name = os.path.split(path)
        parent = parent or os.curdir
        # The kernel must traverse the original parent, including any "..".
        if not name or not stat.S_ISDIR(os.stat(parent).st_mode):
            raise OSError("expected a file in an existing directory")
        try:
            status = os.stat(path)
        except FileNotFoundError:
            # A dangling link can name a new file. Check its parent as spelled too.
            if os.path.islink(path):
                path = os.path.join(parent, os.readlink(path))
                continue
            return os.path.join(os.path.realpath(parent, strict=True), name)
        if not stat.S_ISREG(status.st_mode):
            raise OSError("not a regular file")
        return os.path.realpath(path, strict=True)


def file_identity(path: str) -> tuple[int, int] | str:
    """Use the filesystem's identity as soon as an entry exists."""
    try:
        status = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return os.path.realpath(path)
    return status.st_dev, status.st_ino


def pin_file(files: ExitStack, fd: int) -> tuple[int, int]:
    """The identity of the file open on ``fd``. Outside Windows, hold it open on
    ``files`` so that the volume cannot give that identity to another file."""
    if sys.platform != "win32":
        files.callback(os.close, os.dup(fd))
    status = os.fstat(fd)
    return status.st_dev, status.st_ino


@dataclass(frozen=True)
class FileDirectory:
    """A physical directory held open for the lifetime of an ExitStack."""

    path: Path
    status: os.stat_result
    fd: int | None

    @classmethod
    def bind(
        cls, files: ExitStack, path: Path, *, for_lock: bool = False
    ) -> FileDirectory:
        """Pin the physical directory until the caller's stack closes."""
        path = Path(os.path.realpath(path, strict=True))
        if sys.platform == "win32":  # pragma: no cover - Windows has no dir_fd
            import _winapi

            # FILE_FLAG_BACKUP_SEMANTICS opens a directory. Share read/write,
            # but not delete, so its path stays usable through rollback.
            share_read_write = 0x1 | 0x2
            backup_semantics = 0x02000000
            handle = _winapi.CreateFile(
                str(path),
                0,
                share_read_write,
                0,
                _winapi.OPEN_EXISTING,
                backup_semantics,
                0,
            )
            files.callback(_winapi.CloseHandle, handle)
            return cls(path, path.stat(), None)
        search_only = getattr(os, "O_PATH", getattr(os, "O_SEARCH", os.O_RDONLY))
        flags = os.O_RDONLY if for_lock else search_only
        fd = os.open(path, flags | os.O_DIRECTORY)
        files.callback(os.close, fd)
        return cls(path, os.fstat(fd), fd)

    def member(self, name: str) -> str:
        """The spelling to use with this directory's fd (absolute on Windows)."""
        return name if self.fd is not None else os.path.join(self.path, name)

    def opener(self, name: str, flags: int) -> int:
        """An opener for built-in open(), also preserving a trailing slash."""
        return os.open(self.member(name), flags, dir_fd=self.fd)

    def check(self) -> None:
        if not os.path.samestat(self.path.stat(), self.status):
            raise OSError(
                None, "directory changed after it was checked", str(self.path)
            )

    def lock_writer(self, files: ExitStack) -> None:
        """Serialize publication through every spelling of this directory."""
        if sys.platform == "win32":  # pragma: no cover - native Windows mutex
            import _winapi
            import ctypes
            from ctypes import wintypes

            # _winapi only exposes CreateMutexW and ReleaseMutex on Python 3.13+.
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create = kernel.CreateMutexW
            create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
            create.restype = wintypes.HANDLE
            release = kernel.ReleaseMutex
            release.argtypes = (wintypes.HANDLE,)
            release.restype = wintypes.BOOL
            name = rf"Global\klt-publish-{self.status.st_dev:x}-{self.status.st_ino:x}"
            handle = create(None, False, name)
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            files.callback(_winapi.CloseHandle, handle)
            # WaitForSingleObject raises on failure. A signaled or abandoned
            # mutex now belongs to this thread until the publication finishes.
            _winapi.WaitForSingleObject(handle, _winapi.INFINITE)
            files.callback(release, handle)
        else:
            import fcntl

            assert self.fd is not None
            fcntl.flock(self.fd, fcntl.LOCK_EX)
