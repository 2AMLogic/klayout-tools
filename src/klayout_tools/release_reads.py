"""Which files ``klt release pack`` read, and whether they have changed since
(issue #12407).

A tier report names the evidence it cites, but the grader opens more than
that: the spec a ``klt erc`` report points to, a campaign's samples, an
artifact it hashes again. Each one can decide a grade, so a full release needs
each one in the commit it names. :func:`record_reads` therefore asks the
interpreter instead of keeping a second list of those files: every ``open``
raises an audit event, whichever module makes the call.

A command runs in a process of its own and is not seen here.
:func:`~.release_citations.command_items` covers evidence it produces.
"""

from __future__ import annotations

import os
import stat
import sys
import sysconfig
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from .design_evidence_tiers import DEFAULT_DOC_PATH
from .release_package import ReleaseError

_Signature = tuple[int, int, int, int, int]


def _signature(path: str) -> _Signature | None:
    """What changes when a file is rewritten or replaced, or ``None`` when
    there is no such file."""
    try:
        found = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(found.st_mode):
        return None
    return (
        found.st_dev,
        found.st_ino,
        found.st_size,
        found.st_mtime_ns,
        found.st_ctime_ns,
    )


def _tool_directories(root: str) -> tuple[str, ...]:
    """Where klt, its interpreter and the PDK install keep their own files.
    The grader accepts a PDK file only by a digest the report records, so the
    install is not an input the commit has to hold. A directory that contains
    the checkout at ``root`` is left out, or it would hide the block's files."""
    names = ("stdlib", "platstdlib", "purelib", "platlib")
    paths = [os.path.dirname(__file__), *map(sysconfig.get_path, names)]
    checkout = os.path.join(os.path.realpath(root), "")
    pdk = os.environ.get("PDK_ROOT")
    if pdk and not os.path.realpath(pdk).startswith(checkout):
        paths.append(pdk)
    found = [os.path.join(os.path.realpath(path), "") for path in paths if path]
    return tuple(path for path in found if not checkout.startswith(path))


def _tool_files() -> set[str]:
    """Klt's own files outside those directories: the checklist it ships, and
    what a source install reads to state its version."""
    checkout = os.path.join(os.path.dirname(__file__), os.pardir, os.pardir)
    own = [os.path.join(checkout, name) for name in ("pyproject.toml", "uv.lock")]
    return {os.path.realpath(path) for path in (str(DEFAULT_DOC_PATH), *own)}


class Reads:
    """The files opened for reading, with each one's state at its first read."""

    def __init__(self) -> None:
        self._first: dict[str, _Signature | None] = {}

    def note(self, path: str) -> None:
        if path not in self._first:
            self._first[path] = _signature(path)

    def files(self, root: str) -> list[str]:
        """The block's own files among those read so far, for the checkout at
        ``root``: not klt's or the PDK's, and not git's directory."""
        directories, own = _tool_directories(root), _tool_files()
        return [
            path
            for path, signature in self._first.items()
            if signature is not None
            and path not in own
            and not path.startswith(directories)
            and ".git" not in path.split(os.sep)
        ]

    def require_unchanged(self, paths: Iterable[str]) -> None:
        """Raise when one of ``paths`` is not the file first read, since the
        package could then hold one version and be graded on another."""
        changed = {
            path
            for path in map(os.path.abspath, paths)
            if path in self._first and self._first[path] != _signature(path)
        }
        if changed:
            names = ", ".join(sorted(map(os.path.basename, changed)))
            raise ReleaseError(f"changed while the package was being built: {names}")


_active: list[Reads] = []
_hooked = False


def _on_audit(event: str, args: tuple[Any, ...]) -> None:
    """Note a file opened for reading. An exception here would fail the
    caller's ``open``, so an unusual argument is skipped."""
    if event != "open" or not _active:
        return
    path, _mode, flags = args
    if not isinstance(path, (str, bytes, os.PathLike)):
        return  # an already open descriptor
    if isinstance(flags, int) and flags & os.O_ACCMODE == os.O_WRONLY:
        return
    try:
        name = os.path.abspath(os.fsdecode(path))
    except (OSError, ValueError):
        return
    for reads in tuple(_active):
        reads.note(name)


@contextmanager
def record_reads() -> Iterator[Reads]:
    """Record every file this process opens for reading inside the block.

    An audit hook cannot be removed, so one is added at first use and does
    nothing outside a block."""
    global _hooked
    if not _hooked:
        sys.addaudithook(_on_audit)
        _hooked = True
    reads = Reads()
    _active.append(reads)
    try:
        yield reads
    finally:
        _active.remove(reads)
