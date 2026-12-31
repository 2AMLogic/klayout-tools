"""Include closure of a Netgen pin-order library (issue #8306).

Netgen reads a library's ``.include``/``.inc`` directives itself, so the
library's own ``sha256`` does not pin what it compared.
:func:`pin_order_record` builds one ``provenance.pin_order_sources`` entry,
and :func:`library_includes` walks the files it pulls in by *Netgen's* rules
(first token, relative to the including file, ``$VAR`` unexpanded) instead of
``klt sim``'s off-host staging rules, which differ from them in ways that let
``klt lvs --check`` return ``match`` for a file Netgen read and that changed.
Split from :mod:`~klayout_tools.lvs_netgen_sources`, which records the
sources, for the 500-line per-file ceiling.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

from ._jsongz import GZIP_MAGIC
from .lvs_base import LvsError
from .lvs_gzip_input import decompressed

#: A ``.include``/``.inc`` directive as Netgen's SPICE reader sees it, found
#: in bytes (a library can be a 12 MB file): the directive, then its arguments
#: with any ``+`` continuation lines. Netgen 1.5.133 follows ``.include`` only;
#: ``.inc`` is pinned too, so a build that follows it never reads an unpinned file.
_INCLUDE_DIRECTIVE = re.compile(
    rb"^[ \t]*\.(?:include|inc)(?=\s)(?P<args>[^\n]*(?:\n[ \t]*\+[^\n]*)*)",
    re.IGNORECASE | re.MULTILINE,
)
_CONTINUATION = re.compile(rb"\n[ \t]*\+")


def _target_word(directive: re.Match[bytes]) -> bytes:
    """The first whitespace-delimited token of a directive's arguments, as
    spelled: quotes included, ``+`` continuation lines joined."""
    tokens = _CONTINUATION.sub(b" ", directive.group("args")).split()
    return tokens[0] if tokens else b""


def include_targets(text: bytes) -> list[str]:
    """The target of each include directive in ``text``, read as Netgen reads
    it: the first whitespace-delimited token after the directive (joined
    ``+`` continuation lines included) with its quotes dropped. Whatever
    follows the target is ignored -- a ``$`` or ``;`` comment included -- and
    a comment glued to the target is part of its name."""
    targets: list[str] = []
    for match in _INCLUDE_DIRECTIVE.finditer(text):
        target = os.fsdecode(_target_word(match).strip(b"\"'"))
        if target:
            targets.append(target)
    return targets


def anchor_includes(library: str, text: bytes) -> bytes:
    """``text``, the contents of ``library``, with each include target made
    absolute against ``library``'s directory, for a copy of it written
    elsewhere. Netgen takes the target as one token, so a resolved path it
    would cut short is an error, and so is a quoted target that does not close
    within that token: what Netgen opens for one is not what a rewrite of the
    first token would name."""
    base = Path(library).absolute().parent

    def refusal(detail: str) -> LvsError:
        return LvsError(
            f"the netgen engine cannot read gzipped pin-order source "
            f"'{library}': {detail}. Decompress the source, or use engine "
            "'klayout'"
        )

    def anchored(match: re.Match[bytes]) -> bytes:
        word = _target_word(match)
        if word[:1] in (b'"', b"'") and (len(word) < 2 or word[-1:] != word[:1]):
            args = _CONTINUATION.sub(b" ", match.group("args")).strip()
            spelled = os.fsdecode(args)
            raise refusal(
                f"a decompressed copy cannot preserve its include of {spelled} "
                "(whitespace inside the quotes, or an unclosed quote)"
            )
        targets = include_targets(match.group(0))
        if not targets:
            return match.group(0)
        path = os.path.join(base, targets[0])
        if any(char.isspace() or char in "\"'" for char in path):
            raise refusal(
                f"its include of '{targets[0]}' resolves to '{path}', which "
                "Netgen cannot take from a decompressed copy (whitespace or a "
                "quote in the path)"
            )
        directive = text[match.start() : match.start("args")]
        return directive + b" " + os.fsencode(path)

    return _INCLUDE_DIRECTIVE.sub(anchored, text)


def _spelled_path(path: str) -> str:
    """``path`` made absolute and tidied, as recorded: symlinks stay in the
    name, so ``--check`` follows one that has since moved, as Netgen would.
    ``x/..`` is folded only when ``x`` is not a symlink; folding one that is
    would name a different file. ``path`` must name an existing file."""
    spelled = os.sep
    for part in os.path.join(os.getcwd(), path).split(os.sep):
        if part in ("", os.curdir):
            continue
        if (
            part == os.pardir
            and os.path.basename(spelled) != os.pardir
            and not os.path.islink(spelled)
        ):
            spelled = os.path.dirname(spelled)
        else:
            spelled = os.path.join(spelled, part)
    return spelled


def _file_identity(path: str) -> str:
    # Only for stopping include cycles. Resolve directory symlinks before "..",
    # but keep a symlink at the leaf: Netgen opens nested includes relative to
    # the name it read.
    directory, name = os.path.split(path)
    return os.path.join(os.path.realpath(directory), name)


class _Include(NamedTuple):
    path: str
    target: str
    data: bytes | None
    unhashed_reason: str | None = None

    def record(self) -> dict[str, Any]:
        if self.data is None:
            return {
                "target": self.target,
                "sha256": None,
                "unhashed_reason": self.unhashed_reason,
            }
        return {"path": self.path, "sha256": hashlib.sha256(self.data).hexdigest()}


def _follow_include(parent: str, target: str) -> _Include:
    """Open the literal target beside the including file, as Netgen does."""
    path = os.path.join(os.path.dirname(parent), target)
    if not os.path.isfile(path):
        reason = "env_var" if "$" in target else "not_found"
        return _Include(path, target, None, reason)
    try:
        data = Path(path).read_bytes()
    except OSError:
        return _Include(path, target, None, "unreadable")
    return _Include(_spelled_path(path), target, data)


def _walk_includes(library: str, text: bytes) -> Iterator[_Include]:
    """Scan plain library text and yield each included file's stored bytes,
    once per name Netgen opens it under: two names for one file today can name
    two files after a symlink moves. A file already on its own include chain is
    not read again."""
    seen = {_spelled_path(library)}
    pending = [(library, text, {_file_identity(library)})]
    while pending:
        parent, data, chain = pending.pop(0)
        for target in include_targets(data):
            included = _follow_include(parent, target)
            if included.path in seen:
                continue
            seen.add(included.path)
            yield included
            if included.data is None:
                continue
            identity = _file_identity(included.path)
            if identity not in chain:
                body = decompressed(included.data, included.path)
                pending.append((included.path, body, chain | {identity}))


def library_includes(library: str, text: bytes) -> list[dict[str, Any]]:
    """Every file Netgen reads through ``library``'s include directives (its
    stored bytes ``text``), nested ones too, in discovery order, as ``{"path",
    "sha256"}`` -- or ``{"target", "sha256": null, "unhashed_reason"}`` for a
    target whose content cannot be pinned: ``"env_var"`` (a ``$`` target,
    absent under its literal name), ``"not_found"`` or ``"unreadable"``.

    Each include is recorded on its own, so one that cannot be pinned never
    hides a readable sibling. ``klt sim``'s stager is deliberately not used:
    it follows the off-host rules of a job upload (a ``$`` comment makes the
    whole line a ``$VAR`` target, the host's ``$PDK_ROOT`` is left unhashed, a
    missing include abandons the closure), none of which are Netgen's."""
    plain = decompressed(text, library)
    return [included.record() for included in _walk_includes(library, plain)]


def require_plain_includes(library: str, text: bytes) -> None:
    """Check the current files before Netgen opens a pin-order library itself."""
    for included in _walk_includes(library, text):
        if included.data is not None and included.data.startswith(GZIP_MAGIC):
            raise LvsError(
                "the netgen engine cannot read the gzipped file "
                f"'{os.path.realpath(included.path)}', "
                f"which pin-order source '{library}' includes: Netgen follows the "
                "include itself and cannot decompress it. Decompress that file, "
                "or use engine 'klayout'"
            )


def pin_order_record(library: str | None, path: str, cells: int) -> dict[str, Any]:
    """One ``provenance.pin_order_sources`` entry: the library, its ``cells``
    count, the raw ``sha256`` of the file read and, when Netgen follows
    include directives out of it, ``includes`` (:func:`library_includes`). The
    key is omitted for a library that includes nothing, so that entry keeps
    its shape."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise LvsError(
            f"could not read library pin-order source '{path}': {exc}"
        ) from exc
    record: dict[str, Any] = {
        "library": library,
        "path": path,
        "cells": cells,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    includes = library_includes(path, data)
    if includes:
        record["includes"] = includes
    return record
