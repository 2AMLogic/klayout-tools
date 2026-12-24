"""Reading the checkout for ``klt signoff --bound-by`` (issue #10832).

Which tracked files are inventory candidates, and what each one holds; what an
inventory *binds* is :mod:`.signoff_bound_by`'s. Everything here serves one
rule: the query is asked before an edit, so nothing that may be an inventory
is skipped without a word.

``--attest`` does not care what an inventory is called, so the candidates are
every tracked ``*.json`` plus every other tracked file whose text may name the
inventory ``kind`` -- spelled out, or with the escapes JSON decodes to it --
in the working tree, the index or ``HEAD`` (found by ``git grep``, which
applies no filter or text conversion). ``git grep`` does not open the working
copy of a ``--skip-worktree`` or ``--assume-unchanged`` file, and ``--cached``
skips an unmerged entry, so those paths are candidates outright. A tracked
file absent from the working tree -- deleted but not staged, or left out by a
sparse checkout -- is read from the index, because its committed envelope is
still checked in a full checkout. A damaged file may no longer say what it
was, so its staged, committed and unmerged copies are asked too.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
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

#: How many paths one search of ``HEAD`` is given: a command line has a limit.
_PATHS_PER_SEARCH = 500

#: An ASCII character spelled as a JSON escape. JSON decodes it to the
#: character, so a file can name the kind without spelling it out; only such a
#: file holds the kind without holding these bytes or the kind itself.
_ASCII_ESCAPE_START = "\\u00"
_ASCII_ESCAPE = re.compile(rb"\\u00([0-7][0-9a-fA-F])")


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


def _index(root: str) -> tuple[dict[str, str], dict[str, set[str]]]:
    """``(files, unmerged)`` of the git index: ``{path: object id}`` of every
    tracked file, ``root``-relative and POSIX, in git's order, and ``{path:
    object ids}`` of the stages of each unmerged one."""
    files: dict[str, str] = {}
    unmerged: dict[str, set[str]] = {}
    for record in _git(root, "ls-files", "-s", "-z", action="list").split(b"\0"):
        if not record:
            continue
        meta, _, path = record.partition(b"\t")
        mode, oid, stage = meta.split()
        if mode == _GITLINK_MODE:
            continue
        files.setdefault(_name(path), oid.decode("ascii"))
        if stage != b"0":
            unmerged.setdefault(_name(path), set()).add(oid.decode("ascii"))
    return files, unmerged


def _head(root: str) -> dict[str, str]:
    """``{path: object id}`` of every file ``HEAD`` commits."""
    verify = ("rev-parse", "-q", "--verify", "HEAD")
    if not _git(root, *verify, action="read", ok=(0, 1)):  # 1: no commit yet.
        return {}
    listing = _git(root, "ls-tree", "-r", "-z", "--full-tree", "HEAD", action="list")
    copies: dict[str, str] = {}
    for record in listing.split(b"\0"):
        if record:
            meta, _, path = record.partition(b"\t")
            copies[_name(path)] = meta.split()[2].decode("ascii")
    return copies


def _taken_on_trust(root: str) -> set[str]:
    """The ``--skip-worktree`` and ``--assume-unchanged`` paths, whose working
    copy ``git grep`` does not open."""
    listing = _git(root, "ls-files", "-v", "-z", action="list").split(b"\0")
    # Tag "S" is skip-worktree; a lower-case tag is assume-unchanged.
    return {_name(r[2:]) for r in listing if r[:1] == b"S" or r[:1].islower()}


def _naming_the_kind(root: str, *options: str, within: Sequence[str] = ()) -> set[str]:
    """The tracked files whose text may name the inventory ``kind``: in the
    working tree, with ``--cached`` in the index, or with ``within`` in the
    ``HEAD`` copies of those paths."""
    found = _git(
        root,
        "--literal-pathspecs",
        "grep",
        *options,
        "--no-color",
        "--no-recurse-submodules",
        "-z",
        "-l",
        "-F",
        "-e",
        INVENTORY_KIND,
        "-e",
        _ASCII_ESCAPE_START,
        *(("HEAD", "--", *within) if within else ()),
        action="search",
        ok=(0, 1),  # 1: no file matches.
    )
    prefix = b"HEAD:" if within else b""
    return {_name(path.removeprefix(prefix)) for path in found.split(b"\0") if path}


def _naming_in_head(root: str, paths: Sequence[str]) -> set[str]:
    """Those of ``paths`` whose ``HEAD`` copy may name the kind. Only a path
    staged away from ``HEAD`` needs asking: the rest read as the index does."""
    found: set[str] = set()
    for start in range(0, len(paths), _PATHS_PER_SEARCH):
        batch = paths[start : start + _PATHS_PER_SEARCH]
        found |= _naming_the_kind(root, within=batch)
    return found


def _blob_oid(raw: bytes, like: str) -> str:
    """The object id git gives ``raw``, in the hash ``like`` is written in."""
    algorithm = "sha256" if len(like) == 64 else "sha1"
    data = b"blob %d\0" % len(raw) + raw
    return hashlib.new(algorithm, data, usedforsecurity=False).hexdigest()


def _may_be_inventory(name: str, raw: bytes) -> bool:
    """Whether bytes that do not parse still say they are an inventory."""
    start = raw.removeprefix(codecs.BOM_UTF8).lstrip()
    if not (name.endswith(".json") or start.startswith(_BROKEN_INVENTORY_STARTS)):
        return False  # Before the scan below: a binary file ends here.
    plain = _ASCII_ESCAPE.sub(lambda match: bytes([int(match[1], 16)]), raw)
    return INVENTORY_KIND.encode() in plain


def _parse(raw: bytes) -> Any:
    """``raw`` as ``--attest`` reads an inventory."""
    return json.loads(
        raw.decode("utf-8"),
        parse_constant=_reject_json_constant,
        parse_float=_finite_json_float,
    )


#: What :func:`_parse` raises for bytes that are not such JSON.
_PARSE_ERRORS = (UnicodeDecodeError, ValueError, RecursionError)


def _says_inventory(name: str, raw: bytes) -> bool:
    """Whether a copy of ``name`` declares itself an inventory."""
    try:
        document = _parse(raw)
    except _PARSE_ERRORS:
        return _may_be_inventory(name, raw)
    return isinstance(document, dict) and document.get("kind") == INVENTORY_KIND


class Checkout:
    """The tracked files of the checkout at ``root``.

    ``files`` maps each tracked path to its index object id. ``tracked``
    stands in for git (the library's own tests): those paths, read from the
    working tree alone.
    """

    def __init__(self, root: str, tracked: Sequence[str] | None = None) -> None:
        self.root = root
        self._unmerged: dict[str, set[str]] = {}
        self._committed: dict[str, str] = {}
        self._staged_naming: set[str] = set()
        self._committed_naming: set[str] = set()
        if tracked is not None:
            self.files = dict.fromkeys(tracked, "")
            self._others = set(tracked)
            return
        self.files, self._unmerged = _index(root)
        self._committed = _head(root)
        self._staged_naming = _naming_the_kind(root, "--cached")
        staged = [
            name
            for name, oid in self._committed.items()
            if self.files.get(name, oid) != oid
        ]
        self._committed_naming = _naming_in_head(root, staged)
        self._others = (
            _naming_the_kind(root)
            | self._staged_naming
            | self._committed_naming
            | _taken_on_trust(root)
            | set(self._unmerged)
        )

    def candidates(self) -> list[str]:
        """The tracked paths that may be inventories, in git's order."""
        return [
            name
            for name in self.files
            if name.endswith(".json") or name in self._others
        ]

    def _read(self, name: str) -> bytes | None:
        """The bytes of tracked path ``name``: the working-tree file, or the
        index copy of one that is absent. ``None`` for a symlink (``--attest``
        refuses it) and for an absent file no copy of which names the kind.
        Raises for an unmerged inventory that is absent: no one copy of it is
        the one to read."""
        path = os.path.join(self.root, name)
        if os.path.islink(path):
            return None
        if os.path.isfile(path):
            try:
                with open(path, "rb") as handle:
                    return handle.read()
            except OSError as exc:
                raise Unreadable(f"could not be read: {exc.strerror or exc}") from exc
        if name in self._unmerged:
            if self._was_inventory(name):
                raise Unreadable(
                    "is in a merge conflict and absent from the working tree"
                )
            return None
        if name in self._staged_naming or name in self._committed_naming:
            return self._blob(self.files[name])
        return None

    def _blob(self, oid: str) -> bytes:
        return _git(self.root, "cat-file", "blob", oid, action="read")

    def _was_inventory(self, name: str, raw: bytes | None = None) -> bool:
        """Whether a staged, committed or unmerged copy of ``name`` says it is
        an inventory: the evidence left when the file no longer does. ``raw``
        is what was just read, so a copy identical to it is not asked."""
        copies = set(self._unmerged.get(name, ()))
        if name in self._staged_naming:
            copies.add(self.files[name])
        if name in self._committed_naming:
            copies.add(self._committed[name])
        if copies and raw is not None:
            copies.discard(_blob_oid(raw, self.files[name]))
        return any(_says_inventory(name, self._blob(oid)) for oid in copies)

    def load(self, name: str) -> dict[str, Any] | None:
        """The JSON object at tracked path ``name``, or ``None`` for a file
        that is not one. Raises :class:`Unreadable` for one that cannot be
        opened, or that does not parse yet says, or said in another copy git
        holds, that it is an inventory -- a merge conflict or a truncated
        write."""
        raw = self._read(name)
        if raw is None:
            return None
        try:
            document = _parse(raw)
        except _PARSE_ERRORS as exc:
            if not (_may_be_inventory(name, raw) or self._was_inventory(name, raw)):
                return None
            if isinstance(exc, RecursionError):
                raise Unreadable("is nested too deeply to read") from exc
            raise Unreadable(f"is not valid JSON: {exc}") from exc
        return document if isinstance(document, dict) else None
