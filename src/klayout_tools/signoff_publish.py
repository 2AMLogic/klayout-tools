"""Publish several committed files as one: all of them, or none (issue #5945).

A record-format attestation is two artifacts. Writing them one after the
other would let a failure on the second leave the first renewed, and an
older envelope that names it would then pass ``--check``. Two publishers
sharing a destination directory take turns, so what survives is one
publisher's set, never one file from each. POSIX publishers lock the directory
with ``flock(2)``. Windows publishers on the same host take a named mutex
for its volume and file ID."""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
from pathlib import Path

from ._file_directory import FileDirectory


@dataclass(frozen=True)
class PublicationTarget:
    path: str
    resolved: Path
    directory: FileDirectory

    def check(self) -> None:
        self.directory.check()
        if os.path.realpath(self.path) != str(self.resolved):
            raise OSError(None, "destination changed after it was checked", self.path)

    def replace(self, staged: str) -> None:
        fd = self.directory.fd
        try:
            os.replace(
                staged,
                self.directory.member(self.resolved.name),
                src_dir_fd=fd,
                dst_dir_fd=fd,
            )
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), self.path) from exc

    def restore(self, backup: str | None) -> None:
        if backup is None:
            _unlink(self.directory.member(self.resolved.name), self.directory)
        else:
            self.replace(backup)


def bind_publication_targets(
    files: ExitStack, paths: Iterable[str], *, exact: bool = True
) -> list[PublicationTarget]:
    """Hold the parents of checked canonical paths before doing any work.
    Ordinary signoff publication resolves links and creates missing parents."""
    directories: dict[str, FileDirectory] = {}
    targets = []
    for path in paths:
        try:
            resolved = Path(path if exact else os.path.realpath(path))
            parent = resolved.parent
            key = str(parent)  # Preserve distinct paths on case-sensitive volumes.
            if key not in directories:
                if not exact:
                    parent.mkdir(parents=True, exist_ok=True)
                directories[key] = FileDirectory.bind(files, parent, for_lock=True)
            target = PublicationTarget(path, resolved, directories[key])
            target.check()
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), path) from exc
        targets.append(target)
    return targets


def _lock_targets(files: ExitStack, targets: Iterable[PublicationTarget]) -> None:
    directories: dict[tuple[int, int], PublicationTarget] = {}
    for target in targets:
        status = target.directory.status
        directories.setdefault((status.st_dev, status.st_ino), target)
    for key in sorted(directories):
        target = directories[key]
        try:
            target.directory.lock_writer(files)
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), target.path) from exc


def lock_publication_directories(files: ExitStack, paths: Iterable[str]) -> None:
    """Hold each destination directory lock once, in inode order, until close."""
    _lock_targets(files, bind_publication_targets(files, paths, exact=False))


def _unlink(name: str, directory: FileDirectory) -> None:
    try:
        os.unlink(name, dir_fd=directory.fd)
    except FileNotFoundError:
        pass


def _stage(
    files: ExitStack, directory: FileDirectory, data: bytes, mode: int | None
) -> str:
    """Create a temporary sibling; its cleanup still works if the directory moves."""
    name = directory.member(f".klt-{secrets.token_hex(8)}.tmp")
    permissions = 0o666 if mode is None else mode & 0o777
    fd = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, permissions, dir_fd=directory.fd
    )
    files.callback(_unlink, name, directory)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    if mode is not None:
        os.chmod(name, mode, dir_fd=directory.fd)
    return name


def _previous(target: PublicationTarget) -> tuple[bytes | None, int | None]:
    directory = target.directory
    name = target.resolved.name
    try:
        status = os.stat(
            directory.member(name), dir_fd=directory.fd, follow_symlinks=False
        )
    except FileNotFoundError:
        return None, None
    if not stat.S_ISREG(status.st_mode):
        raise OSError("not a regular file")
    with open(name, "rb", opener=directory.opener) as handle:
        return handle.read(), stat.S_IMODE(status.st_mode)


def _stage_changes(
    files: ExitStack, artifacts: Sequence[tuple[PublicationTarget, bytes]]
) -> list[tuple[PublicationTarget, str, str | None]]:
    staged = []
    for target, data in artifacts:
        try:
            target.check()
            previous, mode = _previous(target)
            if previous == data:
                continue
            backup = None
            if previous is not None:
                # Test effective write access without truncating the live file.
                flags = (
                    os.O_WRONLY
                    | getattr(os, "O_NONBLOCK", 0)
                    | getattr(os, "O_NOFOLLOW", 0)
                )
                os.close(target.directory.opener(target.resolved.name, flags))
                backup = _stage(files, target.directory, previous, mode)
            fresh = _stage(files, target.directory, data, mode)
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), target.path) from exc
        staged.append((target, fresh, backup))
    return staged


def publish_bound(
    artifacts: Sequence[tuple[PublicationTarget, bytes]],
    refusal: Callable[[], str | None] | None = None,
    *,
    guard: Callable[[], AbstractContextManager[None]] | None = None,
    check: Callable[[], None] | None = None,
) -> str | None:
    """Lock and commit a bound set; use the same directory handles to restore it."""
    with ExitStack() as files:
        _lock_targets(files, (target for target, _ in artifacts))
        problem = None if refusal is None else refusal()
        if problem is not None:
            return problem
        staged = _stage_changes(files, artifacts)
        if guard is not None:
            files.enter_context(guard())
        with ExitStack() as rollback:
            for target, fresh, backup in staged:
                if check is not None:
                    # Creating a previously absent file can make another
                    # spelling resolve to it. Check before the next rename.
                    check()
                target.check()
                target.replace(fresh)
                rollback.callback(target.restore, backup)
            for target, _ in artifacts:
                target.check()
            if check is not None:
                check()
            rollback.pop_all()
    return None


def publish_together(
    artifacts: Sequence[tuple[str, bytes]],
    refusal: Callable[[], str | None] | None = None,
    *,
    guard: Callable[[], AbstractContextManager[None]] | None = None,
    exact: bool = False,
) -> str | None:
    """Write all changed files under directory locks, restoring on a later failure.
    Ordinary paths write through symlinks; exact paths must already be resolved.
    Check refusal under the locks and enter guard after staging, before commit."""
    with ExitStack() as files:
        targets = bind_publication_targets(
            files, (path for path, _ in artifacts), exact=exact
        )
        return publish_bound(
            [
                (target, data)
                for target, (_, data) in zip(targets, artifacts, strict=True)
            ],
            refusal,
            guard=guard,
        )
