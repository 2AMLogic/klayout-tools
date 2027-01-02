"""File operations for the loopback artifact test store (#12467).

A test can change its fixtures between any two requests, including between
presign and transfer. Walk from the store root on each operation. Keep each
directory open and use its handle for the next component, including staging,
publication and cleanup of uploads.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
from contextlib import ExitStack, suppress
from pathlib import Path
from typing import BinaryIO

from ._file_directory import FileDirectory
from .artifact_verify import _CHUNK

OBJECTS_DIR = "objects"
FAULTS_FILE = "faults.json"
KEY_RE = re.compile(
    r"evidence/[A-Za-z0-9._-]+__[A-Za-z0-9._-]+/[0-9a-f]{2}/[0-9a-f]{64}"
)


_SHARD_RE = re.compile(r"[0-9a-f]{2}")


def object_parts(key: str) -> list[str]:
    """Only the broker's fixed key layout may name a file under objects/."""
    if not KEY_RE.fullmatch(key):
        raise OSError("invalid test store object key")
    return key.split("/")


def _child(
    files: ExitStack, parent: FileDirectory, name: str, *, create: bool
) -> FileDirectory:
    """Open a single directory component without following a link."""
    if create:
        with suppress(FileExistsError):
            os.mkdir(parent.member(name), dir_fd=parent.fd)
    path = parent.path / name
    if parent.fd is None:  # Windows pins the path against rename.
        child = FileDirectory.bind(files, path)
        if child.path != path:
            raise OSError("linked store directory")
        return child
    fd = parent.opener(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    files.callback(os.close, fd)
    return FileDirectory(path, os.fstat(fd), fd)


def _regular(parent: FileDirectory, name: str) -> os.stat_result:
    info = os.stat(parent.member(name), dir_fd=parent.fd, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError("expected a regular file in the test store")
    return info


def _names(directory: FileDirectory) -> list[str]:
    """The names in a held directory, sorted."""
    return sorted(
        os.listdir(directory.fd if directory.fd is not None else directory.path)
    )


class StoreFiles:
    """The directory selected at startup, with regular files below it."""

    def __init__(self, directory: str) -> None:
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True)
        self._identity = self.root.stat()
        with ExitStack() as files:
            _child(files, self._bind(files), OBJECTS_DIR, create=True)

    def _bind(self, files: ExitStack) -> FileDirectory:
        root = FileDirectory.bind(files, self.root)
        if not os.path.samestat(root.status, self._identity):
            raise OSError("test store directory changed")
        return root

    def _parent(
        self, files: ExitStack, key: str, *, create: bool = False
    ) -> tuple[FileDirectory, str]:
        *dirs, name = object_parts(key)
        parent = self._bind(files)
        for part in (OBJECTS_DIR, *dirs):
            parent = _child(files, parent, part, create=create)
        return parent, name

    def lookup(self, key: str, *, delete: bool) -> os.stat_result | None:
        """One snapshot for presence and size. A concurrent delete wins."""
        with ExitStack() as files:
            try:
                parent, name = self._parent(files, key)
                info = _regular(parent, name)
                if delete:
                    os.unlink(parent.member(name), dir_fd=parent.fd)
                return info
            except FileNotFoundError:
                return None

    def listing(self, repo_dir: str) -> list[tuple[str, int]]:
        """Key and size of every object under ``evidence/<repo_dir>/``, sorted
        by key. A name that cannot be part of a key (an upload in progress) is
        passed over. One that can must be what ``lookup`` requires of it."""
        found: list[tuple[str, int]] = []
        with ExitStack() as files:
            try:
                repo = self._bind(files)
                for part in (OBJECTS_DIR, "evidence", repo_dir):
                    repo = _child(files, repo, part, create=False)
            except FileNotFoundError:
                return found
            for shard_name in filter(_SHARD_RE.fullmatch, _names(repo)):
                with ExitStack() as held, suppress(FileNotFoundError):
                    shard = _child(held, repo, shard_name, create=False)
                    for name in _names(shard):
                        key = f"evidence/{repo_dir}/{shard_name}/{name}"
                        if KEY_RE.fullmatch(key):
                            with suppress(FileNotFoundError):  # deleted since named
                                found.append((key, _regular(shard, name).st_size))
        return found

    def open_read(self, key: str | None = None) -> BinaryIO:
        """Read an object, or the fault settings if no key was supplied."""
        with ExitStack() as files:
            if key is None:
                parent, name = self._bind(files), FAULTS_FILE
            else:
                parent, name = self._parent(files, key)
            info = _regular(parent, name)

            def opener(name: str, flags: int) -> int:
                flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                return parent.opener(name, flags)

            handle = open(name, "rb", opener=opener)
            # Also works where O_NOFOLLOW is unavailable. Check before reading.
            if not os.path.samestat(info, os.fstat(handle.fileno())):
                handle.close()
                raise OSError("test store file changed")
            return handle

    def upload(self, key: str, body: BinaryIO) -> None:
        """Publish a complete upload atomically beside its destination."""
        with ExitStack() as files:
            parent, name = self._parent(files, key, create=True)
            staged = parent.member(f".upload-{secrets.token_hex(16)}")
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(staged, flags, 0o600, dir_fd=parent.fd)
            try:
                with os.fdopen(fd, "wb") as handle:
                    body.seek(0)
                    shutil.copyfileobj(body, handle, _CHUNK)
                with suppress(FileNotFoundError):
                    _regular(parent, name)
                os.replace(
                    staged,
                    parent.member(name),
                    src_dir_fd=parent.fd,
                    dst_dir_fd=parent.fd,
                )
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(staged, dir_fd=parent.fd)
