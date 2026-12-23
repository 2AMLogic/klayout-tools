"""Reading the checkout for ``klt signoff --bound-by`` (issue #10832).

Which tracked files are inventory candidates, and what each one holds; what an
inventory *binds* is :mod:`.signoff_bound_by`'s. Everything here serves one
rule: the query is asked before an edit, so nothing that may be an inventory
is skipped without a word.

``--attest`` does not care what an inventory is called, so the candidates are
every tracked ``*.json`` plus every other tracked file whose text may name the
inventory ``kind`` -- spelled out, or with the escapes JSON decodes to it
(found by ``git grep``, which applies no filter or text conversion). A tracked
file absent from the working tree -- deleted but not staged, or left out by a
sparse checkout -- is read from the index, because its committed envelope is
still checked in a full checkout. A damaged file may no longer say what it
was, so the staged and committed copies behind a changed one are asked too.
"""

from __future__ import annotations

import codecs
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
    """The tracked files whose text may name the inventory ``kind``: in the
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
        "-e",
        _ASCII_ESCAPE_START,
        action="search",
        ok=(0, 1),  # 1: no file matches.
    )
    return {_name(path) for path in found.split(b"\0") if path}


def _earlier_copies(root: str) -> dict[str, set[str]]:
    """``{path: object ids}`` of the copies behind each changed tracked path:
    the index copy of a modified working file, the ``HEAD`` copy of a staged
    change."""
    listings: list[tuple[str, ...]] = [("diff-files", "--ignore-submodules=all")]
    head = ("rev-parse", "-q", "--verify", "HEAD")
    if _git(root, *head, action="read", ok=(0, 1)):  # 1: no commit yet.
        listings.append(("diff-index", "--cached", "--ignore-submodules=all", "HEAD"))
    copies: dict[str, set[str]] = {}
    for listing in listings:
        raw = _git(root, *listing, "--no-renames", "-z", action="compare")
        fields = raw.split(b"\0")
        for meta, path in zip(fields[::2], fields[1::2], strict=False):
            oid = meta.split()[2].decode("ascii")
            if oid.strip("0"):  # All zeros: there is no earlier copy.
                copies.setdefault(_name(path), set()).add(oid)
    return copies


def _readable(path: str) -> bool:
    return os.path.islink(path) or (os.path.isfile(path) and os.access(path, os.R_OK))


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
        self._earlier: dict[str, set[str]] = {}
        if tracked is not None:
            self.files = dict.fromkeys(tracked, "")
            self._naming = set(tracked)
            return
        self.files = _index(root)
        self._earlier = _earlier_copies(root)
        self._naming = _naming_the_kind(root)
        # The index is searched only when the working tree cannot answer.
        if not all(_readable(os.path.join(root, name)) for name in self.files):
            self._naming |= _naming_the_kind(root, "--cached")

    def candidates(self) -> list[str]:
        """The tracked paths that may be inventories, in git's order."""
        return [
            name
            for name in self.files
            if name.endswith(".json") or name in self._naming or name in self._earlier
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
        return self._blob(oid)

    def _blob(self, oid: str) -> bytes:
        return _git(self.root, "cat-file", "blob", oid, action="read")

    def _was_inventory(self, name: str) -> bool:
        """Whether a staged or committed copy behind a changed ``name`` says
        it is an inventory: the evidence left when the file no longer does."""
        return any(
            _says_inventory(name, self._blob(oid))
            for oid in self._earlier.get(name, ())
        )

    def load(self, name: str) -> dict[str, Any] | None:
        """The JSON object at tracked path ``name``, or ``None`` for a file
        that is not one. Raises :class:`Unreadable` for one that cannot be
        opened, or that does not parse yet says, or said in its staged or
        committed copy, that it is an inventory -- a merge conflict or a
        truncated write."""
        raw = self._read(name)
        if raw is None:
            return None
        try:
            document = _parse(raw)
        except _PARSE_ERRORS as exc:
            if not (_may_be_inventory(name, raw) or self._was_inventory(name)):
                return None
            if isinstance(exc, RecursionError):
                raise Unreadable("is nested too deeply to read") from exc
            raise Unreadable(f"is not valid JSON: {exc}") from exc
        return document if isinstance(document, dict) else None
