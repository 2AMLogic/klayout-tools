"""Publish several committed files as one: all of them, or none (issue #5945).

A record-format attestation is two artifacts. Writing them one after the
other would let a failure on the second leave the first renewed, and an
older envelope that names it would then pass ``--check``."""

from __future__ import annotations

import os
import secrets
import stat
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path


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
    staged = target.with_name(f".{target.name}.{secrets.token_hex(8)}.tmp")
    descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    files.callback(staged.unlink, missing_ok=True)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    if target.exists():
        os.chmod(staged, stat.S_IMODE(target.stat().st_mode))
    return staged


def publish_together(artifacts: Sequence[tuple[str, bytes]]) -> None:
    """Write every ``(path, bytes)`` or none: stage each changed file and a
    copy of what it replaces, then rename into place in the order given,
    restoring the files already renamed if a later one fails. An unchanged
    file is left alone, mtime included; a symlink is written through.
    Raises ``OSError`` naming the path as given."""
    with ExitStack() as files:
        staged: list[tuple[str, Path, Path, Path | None]] = []
        for path, data in artifacts:
            try:
                target = Path(os.path.realpath(path))
                previous = _previous_bytes(target)
                if previous == data:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                fresh = _stage(files, target, data)
                backup = None if previous is None else _stage(files, target, previous)
            except OSError as exc:
                raise OSError(exc.errno, exc.strerror or str(exc), path) from exc
            staged.append((path, target, fresh, backup))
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
