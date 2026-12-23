"""Reading the checkout for ``klt signoff --bound-by`` (issue #10832).

Which tracked files are inventory candidates, and what each one holds; what an
inventory *binds* is :mod:`.signoff_bound_by`'s. Everything here serves one
rule: the query is asked before an edit, so nothing that may be an inventory
is skipped without a word.

``--attest`` does not care what an inventory is called, so the candidates are
every tracked ``*.json`` plus every other tracked file whose text names the
inventory ``kind`` (found by ``git grep``, which applies no filter or text
conversion). A tracked file absent from the working tree -- deleted but not
staged, or left out by a sparse checkout -- is read from the index, because
its committed envelope is still checked in a full checkout.
"""

from __future__ import annotations

import codecs
import json
import os
import subprocess
from collections.abc import Sequence
from typing import Any

from .signoff_attest import INVENTORY_KIND
from .signoff_base import SignoffError, _finite_json_float, _reject_json_constant

#: How long one git command may take before the scan fails. A failed scan is
#: an error, never an empty answer: nothing found must mean nothing binds.
GIT_TIMEOUT_S = 30.0

#: The index mode of a submodule: a directory, so not a tracked file.
_GITLINK_MODE = b"160000"

#: How a file not named ``*.json`` starts when its failure to parse is worth
#: reporting: as a JSON object, or as a merge conflict. The source files and
#: docs that merely mention the kind start with neither.
_BROKEN_INVENTORY_STARTS = (b"{", b"<<<<<<<")


class Unreadable(Exception):
    """A tracked inventory this build cannot read as one; says why."""


def _git(root: str, *args: str, action: str, ok: tuple[int, ...] = (0,)) -> bytes:
    """The stdout of one read-only git command run at ``root``."""
    failed = f"--bound-by could not {action} the git-tracked files of '{root}'"
    try:
        completed = subprocess.run(
            ["git", "-C", root, *args], capture_output=True, timeout=GIT_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SignoffError(f"{failed}: {exc}") from exc
    if completed.returncode not in ok:
        detail = completed.stderr.decode("utf-8", "replace").strip()
        raise SignoffError(f"{failed}{': ' + detail if detail else ''}")
    return completed.stdout


def _name(raw: bytes) -> str:
    return raw.decode("utf-8", "surrogateescape")


def _index(root: str) -> dict[str, str]:
    """``{path: object id}`` of every file the git index tracks,
    ``root``-relative and POSIX, in git's order."""
    files: dict[str, str] = {}
    for record in _git(root, "ls-files", "-s", "-z", action="list").split(b"\0"):
        if not record:
            continue
        meta, _, path = record.partition(b"\t")
        mode, oid, _stage = meta.split()
        if mode != _GITLINK_MODE:
            files.setdefault(_name(path), oid.decode("ascii"))
    return files


def _naming_the_kind(root: str, *options: str) -> set[str]:
    """The tracked files whose text names the inventory ``kind``: in the
    working tree, or with ``--cached`` in the index."""
    found = _git(
        root,
        "grep",
        *options,
        "--no-color",
        "--no-recurse-submodules",
        "-z",
        "-l",
        "-F",
        "-e",
        INVENTORY_KIND,
        action="search",
        ok=(0, 1),  # 1: no file matches.
    )
    return {_name(path) for path in found.split(b"\0") if path}


def _readable(path: str) -> bool:
    return os.path.islink(path) or (os.path.isfile(path) and os.access(path, os.R_OK))


def _may_be_inventory(name: str, raw: bytes) -> bool:
    """Whether bytes that do not parse still say they are an inventory."""
    if INVENTORY_KIND.encode() not in raw:
        return False
    start = raw.removeprefix(codecs.BOM_UTF8).lstrip()
    return name.endswith(".json") or start.startswith(_BROKEN_INVENTORY_STARTS)


class Checkout:
    """The tracked files of the checkout at ``root``.

    ``files`` maps each tracked path to its index object id. ``tracked``
    stands in for git (the library's own tests): those paths, read from the
    working tree alone.
    """

    def __init__(self, root: str, tracked: Sequence[str] | None = None) -> None:
        self.root = root
        if tracked is not None:
            self.files = dict.fromkeys(tracked, "")
            self._naming = set(tracked)
            return
        self.files = _index(root)
        self._naming = _naming_the_kind(root)
        # The index is searched only when the working tree cannot answer.
        if not all(_readable(os.path.join(root, name)) for name in self.files):
            self._naming |= _naming_the_kind(root, "--cached")

    def candidates(self) -> list[str]:
        """The tracked paths that may be inventories, in git's order."""
        return [
            name
            for name in self.files
            if name.endswith(".json") or name in self._naming
        ]

    def _read(self, name: str) -> bytes | None:
        """The bytes of tracked path ``name``: the working-tree file, or the
        index copy of one that is absent. ``None`` for a symlink (``--attest``
        refuses it) and for an absent file that does not name the kind."""
        path = os.path.join(self.root, name)
        if os.path.islink(path):
            return None
        if os.path.isfile(path):
            try:
                with open(path, "rb") as handle:
                    return handle.read()
            except OSError as exc:
                raise Unreadable(f"could not be read: {exc.strerror or exc}") from exc
        oid = self.files[name]
        if not oid or name not in self._naming:
            return None
        return _git(self.root, "cat-file", "blob", oid, action="read")

    def load(self, name: str) -> dict[str, Any] | None:
        """The JSON object at tracked path ``name``, or ``None`` for a file
        that is not one. Raises :class:`Unreadable` for one that cannot be
        opened, or that does not parse yet still says it is an inventory -- a
        merge conflict or a truncated write."""
        raw = self._read(name)
        if raw is None:
            return None
        try:
            document = json.loads(
                raw.decode("utf-8"),
                parse_constant=_reject_json_constant,
                parse_float=_finite_json_float,
            )
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            if not _may_be_inventory(name, raw):
                return None
            if isinstance(exc, RecursionError):
                raise Unreadable("is nested too deeply to read") from exc
            raise Unreadable(f"is not valid JSON: {exc}") from exc
        return document if isinstance(document, dict) else None
