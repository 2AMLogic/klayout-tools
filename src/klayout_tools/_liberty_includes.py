"""The ``include_file`` statements of a Liberty file, resolved the way the
timing engine resolves them.

One resolution for every reader of them: the place-and-route Liberty
pre-flight (:mod:`klayout_tools.place_and_route_macro_lib`), the deck identity
(:func:`liberty_identity`)
and the input list handed to the OpenROAD launcher
(:mod:`klayout_tools._openroad_input_mounts`), so a fragment that is checked
and hashed is also one a containerised engine can open. Like OpenSTA, a name
is taken literally and is relative to the working directory, which the engine
inherits.
"""

from __future__ import annotations

import os
import re

from ._digest import content_hash, content_hash_bytes
from ._jsongz import READ_ERRORS, open_text

#: An ``include_file (name);`` statement; comments and strings match first so
#: that one written inside either is left alone.
INCLUDE_STATEMENT = re.compile(
    r'(?s:/\*.*?\*/)|"(?:[^"\\\n]|\\[\s\S])*"'
    r"|(?<![\w.])include_file[ \t]*\((?P<name>[^)\n]*)\)[ \t]*;?"
)

#: The engine's warning (``STA-0025``) for an include it could not open; it
#: carries on without what the file held.
_ENGINE_UNOPENED = re.compile(
    r"\[WARNING STA-\d+\][^\n]*?cannot open include file "
    r"(?P<name>[^\n]*?)[ \t]*\.[ \t\r]*$",
    re.MULTILINE,
)


def include_names(text: str) -> list[str]:
    """The files ``text``'s ``include_file`` statements name, in order."""
    if "include_file" not in text:
        return []  # spares a large deck the scan
    return [
        match["name"].lstrip(" ")
        for match in INCLUDE_STATEMENT.finditer(text)
        if match["name"] is not None  # not inside a comment or a string
    ]


def file_include_names(path: str) -> list[str]:
    """:func:`include_names` of the Liberty at ``path``. Raises
    :data:`~klayout_tools._jsongz.READ_ERRORS` when it cannot be read."""
    with open_text(path, errors="replace") as handle:
        return include_names(handle.read())


def include_paths(path: str) -> list[str]:
    """The absolute paths of the files the Liberty at ``path`` includes, opened
    or not; ``[]`` for a ``path`` that cannot be read. ``..`` is left in place
    for the caller to resolve through any symbolic link before it."""
    try:
        names = file_include_names(path)
    except READ_ERRORS:
        return []
    return [os.path.join(os.getcwd(), name) for name in names]


def engine_unopened_includes(*streams: str) -> list[str]:
    """The includes the engine's ``streams`` say it could not open, each once."""
    return list(
        dict.fromkeys(
            match["name"]
            for stream in streams
            for match in _ENGINE_UNOPENED.finditer(stream)
        )
    )


def _included_hash(name: str) -> str:
    """An included file's content hash; ``-`` when the engine cannot open it."""
    try:
        return content_hash(name) or "-"
    except OSError:
        return "-"


def liberty_identity(path: str) -> str | None:
    """The ``sha256:`` digest of what the engine reads for the Liberty at
    ``path``: the file's own content hash when it has no ``include_file``, else
    one digest over it and every file it includes. ``None`` when ``path`` is
    not a file.

    Included names are relative to the working directory, as the engine takes
    them; they do not enter the digest, so hosts with the same bytes agree."""
    return captured_identity(path)[0]


def captured_identity(path: str) -> tuple[str | None, list[str]]:
    """:func:`liberty_identity` of ``path``, and the ``include_file`` names
    that could not be opened while it was taken: one read per file, so an
    include reported as opened is one whose bytes are in the digest."""
    own = content_hash(path)
    if own is None:
        return None, []
    try:
        names = file_include_names(path)
    except READ_ERRORS:
        return own, []  # left to the engine; the bytes still identify it
    if not names:
        return own, []
    included = [_included_hash(name) for name in names]
    missing = [n for n, digest in zip(names, included, strict=True) if digest == "-"]
    return content_hash_bytes("\0".join([own, *included]).encode()), missing
