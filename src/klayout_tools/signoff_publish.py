"""Publish several committed files as one: all of them, or none (issue #5945).

A record-format attestation is two artifacts. Writing them one after the
other would let a failure on the second leave the first renewed, and an
older envelope that names it would then pass ``--check``. Two publishers
sharing a destination directory take turns, so what survives is one
publisher's set, never one file from each. POSIX publishers lock the directory
with ``flock(2)``. Windows publishers on the same host take a named mutex
for its volume and file ID."""

from __future__ import annotations

import ctypes
import errno
import os
import secrets
import stat
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from ._file_directory import FileDirectory
from ._warn import warn


@dataclass(frozen=True)
class PublicationTarget:
    path: str
    resolved: Path
    directory: FileDirectory

    def check(self) -> None:
        self.directory.check()
        if os.path.realpath(self.path) != str(self.resolved):
            raise OSError(None, "destination changed after it was checked", self.path)

    def status(self) -> os.stat_result | None:
        """Inspect the destination without following a newly substituted link."""
        try:
            status = os.stat(
                self.directory.member(self.resolved.name),
                dir_fd=self.directory.fd,
                follow_symlinks=False,
            )
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(status.st_mode):
            raise OSError("not a regular file")
        return status

    @contextmanager
    def stage_stream(self, path: str) -> Iterator[BinaryIO]:
        """Stage a large file in the caller's private directory without buffering
        the old or new contents. Keep the destination's access through replacement."""
        previous = self.status()
        access = _FileAccess.for_replacement(self, previous) if previous else None
        fd = _create_staged(path, access)
        with _staged_writer(fd, path, access) as stream:
            yield stream
        self.check()
        _check_unchanged(previous, self.status())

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
    files: ExitStack, paths: Iterable[str], *, exact: bool = True, for_lock: bool = True
) -> list[PublicationTarget]:
    """Hold the parents of checked canonical paths before doing any work.
    Ordinary signoff publication resolves links and creates missing parents.
    A single streamed replacement needs no directory lock and can use a
    search-only handle when the caller lacks directory read access."""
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
                directories[key] = FileDirectory.bind(files, parent, for_lock=for_lock)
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


def _clean_temporary(name: str, directory: FileDirectory) -> None:
    """Housekeeping cannot undo a delivered result or mask a rollback error."""
    try:
        _unlink(name, directory)
    except OSError as exc:
        path = directory.path / name
        with suppress(OSError, ValueError):  # stderr can also be unavailable
            warn(
                f"klt: warning: could not remove temporary file {str(path)!r}: "
                f"{exc.strerror or exc}"
            )


def _temporary_name(directory: FileDirectory) -> str:
    return directory.member(f".klt-{secrets.token_hex(8)}.tmp")


_POSIX_ACL = "system.posix_acl_access"


def _posix_acl(fd: int) -> bytes | None:
    if sys.platform != "linux":
        return None
    try:
        return os.getxattr(fd, _POSIX_ACL)
    except OSError as exc:
        if exc.errno in (errno.ENODATA, errno.ENOTSUP):
            return None
        raise


if sys.platform == "win32":

    def _windows_access(fd: int) -> bytes:
        """Read the file's self-relative security descriptor from its open handle."""
        import msvcrt
        from ctypes import wintypes

        api = ctypes.WinDLL("advapi32", use_last_error=True)
        get_security = api.GetKernelObjectSecurity
        get_security.argtypes = (
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        )
        handle = msvcrt.get_osfhandle(fd)
        owner_group_dacl = 0x01 | 0x02 | 0x04
        size = wintypes.DWORD()
        if not get_security(handle, owner_group_dacl, None, 0, ctypes.byref(size)):
            error = ctypes.get_last_error()
            if error != 122:  # ERROR_INSUFFICIENT_BUFFER
                raise ctypes.WinError(error)
        descriptor = ctypes.create_string_buffer(size.value)
        if not get_security(
            handle, owner_group_dacl, descriptor, size.value, ctypes.byref(size)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return descriptor.raw


def _macos_access(fd: int) -> bytes | None:
    """Compare the extended ACL in binary form, including UUIDs and entry flags."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.acl_get_fd.restype = ctypes.c_void_p
    pointer = libc.acl_get_fd(fd)
    if not pointer:
        error = ctypes.get_errno()
        if error == errno.ENOENT:
            return None
        raise OSError(error, os.strerror(error))
    acl = ctypes.c_void_p(pointer)
    try:
        libc.acl_size.restype = libc.acl_copy_ext.restype = ctypes.c_ssize_t
        size = libc.acl_size(acl)
        if size < 0:
            raise OSError("could not size the file ACL")
        data = ctypes.create_string_buffer(size)
        if libc.acl_copy_ext(data, acl, ctypes.c_ssize_t(size)) < 0:
            raise OSError("could not read the file ACL")
        return data.raw
    finally:
        libc.acl_free(acl)


def _native_acl(fd: int) -> bytes | None:
    if sys.platform == "win32":
        return _windows_access(fd)
    if sys.platform == "darwin":
        return _macos_access(fd)
    return None


def _check_unchanged(
    expected: os.stat_result | None, actual: os.stat_result | None
) -> None:
    """Reject a replacement or an access change since the non-truncating open."""
    if expected is None or actual is None:
        changed = expected is not actual
    else:
        changed = not os.path.samestat(expected, actual) or (
            expected.st_ctime_ns != actual.st_ctime_ns
        )
    if changed:
        raise OSError("destination changed while staging")


@dataclass(frozen=True)
class _FileAccess:
    status: os.stat_result
    acl: bytes | None
    native_acl: bytes | None

    @classmethod
    def for_replacement(
        cls, target: PublicationTarget, expected: os.stat_result
    ) -> _FileAccess:
        # The non-truncating open also tests effective write access. Read the
        # permissions from the descriptor for the very file we are replacing.
        flags = (
            os.O_WRONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        )
        fd = target.directory.opener(target.resolved.name, flags)
        try:
            _check_unchanged(expected, os.fstat(fd))
            # Retain the timestamps from before reading the previous contents.
            return cls(expected, _posix_acl(fd), _native_acl(fd))
        finally:
            os.close(fd)

    def check_native_acl(self, fd: int) -> None:
        # On Windows and macOS, an inherited grant can take effect even on
        # a 0600 sibling. Check before writing any bytes and again after chmod.
        if _native_acl(fd) != self.native_acl:
            raise OSError("staged file has different access permissions")

    def apply(self, fd: int, name: str) -> None:
        mode = stat.S_IMODE(self.status.st_mode)
        if sys.platform == "win32":  # Windows FileDirectory members are absolute
            os.chmod(name, mode)
            self.check_native_acl(fd)
            if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                raise OSError("filesystem could not preserve the file permissions")
            return
        owner = self.status.st_uid, self.status.st_gid
        staged = os.fstat(fd)
        if (staged.st_uid, staged.st_gid) != owner:
            os.fchown(fd, *owner)
        if sys.platform == "linux" and _posix_acl(fd) != self.acl:
            if self.acl is None:
                # Discard any named entries inherited from the directory before
                # chmod opens up the group class (the mask of an extended ACL).
                os.removexattr(fd, _POSIX_ACL)
            else:
                os.setxattr(fd, _POSIX_ACL, self.acl)
        os.fchmod(fd, mode)
        self.check_native_acl(fd)
        # Some filesystems can clear mode bits on a successful chmod.
        final = os.fstat(fd)
        if (
            (final.st_uid, final.st_gid) != owner
            or final.st_mode != self.status.st_mode
            or _posix_acl(fd) != self.acl
        ):
            raise OSError("filesystem could not preserve the file permissions")


def _create_staged(
    name: str, access: _FileAccess | None, dir_fd: int | None = None
) -> int:
    # The directory's default ACL can name different readers from the file's.
    # Keep their effective mask empty until the replacement's access is in place.
    permissions = 0o666 if access is None else 0o600
    return os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, permissions, dir_fd=dir_fd
    )


@contextmanager
def _staged_writer(
    fd: int, name: str, access: _FileAccess | None
) -> Iterator[BinaryIO]:
    with os.fdopen(fd, "wb") as handle:
        if access is not None:
            access.check_native_acl(fd)
        yield handle
        if access is not None:
            handle.flush()
            access.apply(fd, name)


def _stage(
    files: ExitStack, directory: FileDirectory, data: bytes, access: _FileAccess | None
) -> str:
    """Create a temporary sibling; its cleanup still works if the directory moves."""
    name = _temporary_name(directory)
    fd = _create_staged(name, access, directory.fd)
    files.callback(_clean_temporary, name, directory)
    with _staged_writer(fd, name, access) as handle:
        handle.write(data)
    return name


def _previous(target: PublicationTarget) -> tuple[bytes, os.stat_result] | None:
    status = target.status()
    if status is None:
        return None
    with open(target.resolved.name, "rb", opener=target.directory.opener) as handle:
        return handle.read(), status


def _may_unlink(directory: FileDirectory, status: os.stat_result) -> bool:
    """A sticky directory keeps another user's names, temporary ones included."""
    if sys.platform == "win32" or not directory.status.st_mode & stat.S_ISVTX:
        return True
    return os.geteuid() in (0, status.st_uid, directory.status.st_uid)


def _keep(
    files: ExitStack,
    target: PublicationTarget,
    previous: bytes,
    access: _FileAccess,
) -> str:
    """Give the live file a temporary second name, so that a rollback puts back
    that very file, with its hard links, owner and modification time. Where it
    cannot be linked, copy a file that has no other link and refuse one that has."""
    directory = target.directory
    status = access.status
    if _may_unlink(directory, status):
        name = _temporary_name(directory)
        try:
            os.link(
                directory.member(target.resolved.name),
                name,
                src_dir_fd=directory.fd,
                dst_dir_fd=directory.fd,
                follow_symlinks=os.link not in os.supports_follow_symlinks,
            )
        except OSError:
            if status.st_nlink > 1:
                raise
        else:
            files.callback(_clean_temporary, name, directory)
            return name
    name = _stage(files, directory, previous, access)
    times = (status.st_atime_ns, status.st_mtime_ns)
    os.utime(name, ns=times, dir_fd=directory.fd)
    return name


def _stage_changes(
    files: ExitStack, artifacts: Sequence[tuple[PublicationTarget, bytes]]
) -> list[tuple[PublicationTarget, str, str | None]]:
    staged = []
    for target, data in artifacts:
        try:
            target.check()
            existing = _previous(target)
            backup = access = None
            if existing is not None:
                previous, status = existing
                if previous == data:
                    continue
                access = _FileAccess.for_replacement(target, status)
                backup = _keep(files, target, previous, access)
            fresh = _stage(files, target.directory, data, access)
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
    deliver: Callable[[], None] | None = None,
) -> str | None:
    """Lock and commit a bound set; use the same directory handles to restore it.
    ``deliver`` runs once the set is in place, and its failure restores the set."""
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
            if deliver is not None:
                deliver()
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
