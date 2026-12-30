"""Publish several committed files as one: all of them, or none (issue #5945).

A record-format attestation is two artifacts. Writing them one after the
other would let a failure on the second leave the first renewed, and an
older envelope that names it would then pass ``--check``. Two publishers
sharing a destination directory take turns, so what survives is one
publisher's set, never one file from each. The lock is ``flock(2)`` on the
directory itself (no lock file); where ``fcntl`` is unavailable (Windows)
publication is not serialized."""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, ExitStack
from pathlib import Path

try:  # pragma: no cover - exercised implicitly per platform
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]


def _previous_bytes(target: Path) -> bytes | None:
    """The bytes to restore on failure; ``None`` when there is no file yet."""
    if not target.exists():
        return None
    if not target.is_file():
        raise OSError("not a regular file")
    return target.read_bytes()


def _stage(files: ExitStack, target: Path, data: bytes) -> Path:
    """``data`` in a scratch file beside ``target``, with ``target``'s mode
    (or the umask's default for a new file), removed when ``files`` closes."""
    # Not built from the target's name, which may already be at the limit.
    staged = target.with_name(f".klt-{secrets.token_hex(8)}.tmp")
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    files.callback(staged.unlink, missing_ok=True)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    if target.exists():
        os.chmod(staged, stat.S_IMODE(target.stat().st_mode))
    return staged


def lock_publication_directories(files: ExitStack, paths: Iterable[str]) -> None:
    """Hold an exclusive lock on every destination's directory until ``files``
    closes. Directories are taken in inode order, so two publishers cannot
    deadlock, and once each, however they are spelled."""
    directories: dict[tuple[int, int], tuple[int, str]] = {}
    for path in paths:
        try:
            parent = Path(os.path.realpath(path)).parent
            parent.mkdir(parents=True, exist_ok=True)
            if fcntl is None:  # pragma: no cover - Windows
                continue
            descriptor = os.open(parent, os.O_RDONLY)
            files.callback(os.close, descriptor)
            status = os.fstat(descriptor)
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), path) from exc
        directories.setdefault((status.st_dev, status.st_ino), (descriptor, path))
    for key in sorted(directories):
        descriptor, path = directories[key]
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), path) from exc


def _stage_changes(
    files: ExitStack, artifacts: Sequence[tuple[str, bytes]]
) -> list[tuple[str, Path, Path, Path | None]]:
    staged: list[tuple[str, Path, Path, Path | None]] = []
    for path, data in artifacts:
        try:
            target = Path(os.path.realpath(path))
            previous = _previous_bytes(target)
            if previous == data:
                continue
            fresh = _stage(files, target, data)
            backup = None if previous is None else _stage(files, target, previous)
        except OSError as exc:
            raise OSError(exc.errno, exc.strerror or str(exc), path) from exc
        staged.append((path, target, fresh, backup))
    return staged


def _require_checked_targets(
    staged: Sequence[tuple[str, Path, Path, Path | None]], exact: bool
) -> None:
    """With ``exact``, refuse a rename target that is not the path as given."""
    for path, target, _, _ in staged:
        if exact and str(target) != path:
            raise OSError(None, "destination changed after it was checked", path)


def publish_together(
    artifacts: Sequence[tuple[str, bytes]],
    refusal: Callable[[], str | None] | None = None,
    *,
    guard: Callable[[], AbstractContextManager[None]] | None = None,
    exact: bool = False,
) -> str | None:
    """Write every ``(path, bytes)`` or none: stage each changed file and a
    copy of what it replaces, then rename into place in the order given,
    restoring the files already renamed if a later one fails. An unchanged
    file is left alone, mtime included; a symlink is written through.
    Waits for any other publisher into the same directories first, and holds
    them until done. ``refusal`` is asked once the directories are held, so no
    other publisher can change its answer; a reason it returns is returned
    here with nothing written. After staging, ``guard`` can verify and hold a
    prerequisite for the duration of the renames. With ``exact``, every path is
    a target the caller has already resolved and checked: one that resolves
    elsewhere by staging time is refused, not followed. Raises ``OSError``
    naming the path as given."""
    with ExitStack() as files:
        lock_publication_directories(files, (path for path, _ in artifacts))
        problem = None if refusal is None else refusal()
        if problem is not None:
            return problem
        staged = _stage_changes(files, artifacts)
        # These are the targets the renames below will use.
        _require_checked_targets(staged, exact)
        if guard is not None:
            files.enter_context(guard())
        published: list[tuple[Path, Path | None]] = []
        try:
            for path, target, fresh, backup in staged:
                try:
                    os.replace(fresh, target)
                except OSError as exc:
                    raise OSError(exc.errno, exc.strerror or str(exc), path) from exc
                published.append((target, backup))
        except BaseException:
            for target, backup in reversed(published):
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    os.replace(backup, target)
            raise
    return None
