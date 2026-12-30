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
from typing import Any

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


def include_targets(text: bytes) -> list[str]:
    """The target of each include directive in ``text``, read as Netgen reads
    it: the first whitespace-delimited token after the directive (joined
    ``+`` continuation lines included) with its quotes dropped. Whatever
    follows the target is ignored -- a ``$`` or ``;`` comment included -- and
    a comment glued to the target is part of its name."""
    targets: list[str] = []
    for match in _INCLUDE_DIRECTIVE.finditer(text):
        tokens = _CONTINUATION.sub(b" ", match.group("args")).split()
        target = os.fsdecode(tokens[0].strip(b"\"'")) if tokens else ""
        if target:
            targets.append(target)
    return targets


def anchor_includes(library: str, text: bytes) -> bytes:
    """``text``, the contents of ``library``, with each include target made
    absolute against ``library``'s directory, for a copy of it written
    elsewhere. Netgen takes the target as one token, so a resolved path it
    would cut short is an error."""
    base = os.path.dirname(os.path.abspath(library))

    def anchored(match: re.Match[bytes]) -> bytes:
        targets = include_targets(match.group(0))
        if not targets:
            return match.group(0)
        path = os.path.join(base, targets[0])
        if any(char.isspace() or char in "\"'" for char in path):
            raise LvsError(
                f"the netgen engine cannot read gzipped pin-order source "
                f"'{library}': its include of '{targets[0]}' resolves to "
                f"'{path}', which Netgen cannot take from a decompressed copy "
                "(whitespace or a quote in the path). Decompress the source, "
                "or use engine 'klayout'"
            )
        directive = text[match.start() : match.start("args")]
        return directive + b" " + os.fsencode(path)

    return _INCLUDE_DIRECTIVE.sub(anchored, text)


def _follow_include(
    parent: str, target: str
) -> tuple[str, dict[str, Any], bytes | None]:
    """``(resolved path, record, bytes read)`` for one include of ``parent``.
    A relative target resolves from the including file's directory, as Netgen
    resolves it (not from its working directory, and without expanding
    ``$VAR`` or ``~``); an include it cannot read is recorded unhashed."""
    path = os.path.abspath(
        os.path.join(os.path.dirname(os.path.abspath(parent)), target)
    )
    reason = "env_var" if "$" in target else None
    data: bytes | None = None
    if reason is None and not os.path.isfile(path):
        reason = "not_found"
    if reason is None:
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            reason = "unreadable"
    if data is None:
        return path, {"target": target, "sha256": None, "unhashed_reason": reason}, None
    return path, {"path": path, "sha256": hashlib.sha256(data).hexdigest()}, data


def library_includes(library: str, text: bytes) -> list[dict[str, Any]]:
    """Every file Netgen reads through ``library``'s include directives (its
    stored bytes ``text``), nested ones too, in discovery order, as ``{"path",
    "sha256"}`` -- or ``{"target", "sha256": null, "unhashed_reason"}`` for a
    target whose content cannot be pinned: ``"env_var"`` (a ``$`` target,
    left unexpanded), ``"not_found"`` or ``"unreadable"``.

    Each include is recorded on its own, so one that cannot be pinned never
    hides a readable sibling. ``klt sim``'s stager is deliberately not used:
    it follows the off-host rules of a job upload (a ``$`` comment makes the
    whole line a ``$VAR`` target, the host's ``$PDK_ROOT`` is left unhashed, a
    missing include abandons the closure), none of which are Netgen's."""
    records: list[dict[str, Any]] = []
    seen: set[Any] = {os.path.realpath(library)}
    pending = [(library, text)]
    while pending:
        parent, data = pending.pop(0)
        # Targets are read from the text; each digest is of the stored bytes.
        for target in include_targets(decompressed(data, parent)):
            path, record, body = _follow_include(parent, target)
            identity = (
                os.path.realpath(path)
                if body is not None
                else (path, record["unhashed_reason"])
            )
            if identity in seen:
                continue
            seen.add(identity)
            records.append(record)
            if body is not None:
                pending.append((path, body))
    return records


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
