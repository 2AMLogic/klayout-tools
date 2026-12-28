"""File names as Yosys scripts carry them (issue #10258).

Yosys reads a script line by line and splits each line into tokens on
whitespace. A token that begins with ``"`` runs to its closing quote, ``;``
at the end of a token ends the command, and ``#`` at the start of a token
begins a comment. Every ``read_*`` and ``write_*`` command strips a file
name's quotes before opening it, so a double-quoted path is one file name
again. Quoting cannot help with two things:

- ``equiv_make`` opens its ``-blacklist`` and ``-encfile`` argument exactly
  as written, quotes included, so such a file has to be named without them.
- every ``read_*`` file name is expanded as a shell pattern first (``*``,
  ``?``, ``[...]``, and ``\\`` as an escape), quoted or not, so a name that
  is also a pattern can make Yosys open another file.

:func:`require_literal_path` refuses both kinds before a script is written;
:func:`yosys_path_token` renders everything else.
"""

from __future__ import annotations

import fnmatch
import os
import re

#: What splits a bare token, ends its command or starts a comment.
_TOKEN_SPLIT_RE = re.compile(r"[\s;#]")
#: Characters a file name cannot carry into a Yosys script at all, quoted or
#: not: a double quote opens or closes a quoted token, a line break ends the
#: script line, and Yosys reads a backslash as a pattern escape.
_LITERAL_UNSAFE_RE = re.compile(r'["\r\n\\]')
#: The characters that make Yosys expand a file name as a pattern.
_PATTERN_RE = re.compile(r"[*?\[]")

_UNSAFE_NAMES = {
    '"': "a double quote",
    "\n": "a line feed",
    "\r": "a carriage return",
    "\\": "a backslash",
}


def yosys_path_needs_quoting(path: str) -> bool:
    """Whether ``path`` unquoted would split into several tokens, end its
    command or begin a comment."""
    return bool(_TOKEN_SPLIT_RE.search(path))


def yosys_path_token(path: object) -> str:
    """``path`` as one Yosys script token: the path itself, or the path in
    double quotes. A path carrying a double quote or a line break is no
    token at all; :func:`require_literal_path` refuses it before a script
    is written."""
    text = str(path)
    return f'"{text}"' if yosys_path_needs_quoting(text) else text


def _pattern_expansions(path: str) -> set[str]:
    """The file names Yosys's pattern expansion of the absolute ``path`` can
    open: for each component carrying a pattern character, every entry of
    the directory it names that matches the component -- hidden entries
    included, a superset of the C library's rule -- and otherwise the path
    as written, the fallback ``glob()`` takes when nothing matches. Only
    existing names are returned, as only those are matches.
    """
    found = {os.sep}
    for part in path.split(os.sep)[1:]:
        if _PATTERN_RE.search(part):
            matched: set[str] = set()
            for parent in found:
                try:
                    entries = os.listdir(parent)
                except NotADirectoryError:
                    continue
                matched.update(
                    os.path.join(parent, entry)
                    for entry in entries
                    if fnmatch.fnmatchcase(entry, part)
                )
            found = matched or {os.path.join(parent, part) for parent in found}
        else:
            found = {os.path.join(parent, part) for parent in found}
    existing = {name for name in found if os.path.lexists(name)}
    return existing or {path}


def require_literal_path(path: str, field: str, error_cls: type[Exception]) -> None:
    """Raise ``error_cls``, naming ``field`` and ``path``, unless a Yosys
    script can make the engine open exactly ``path`` and nothing else.

    A double quote, a line break or a backslash in it is refused outright.
    A pattern character (``*``, ``?``, ``[``) is refused only while the
    pattern also matches another file: alone, Yosys opens the file as
    written. A directory that cannot be listed to tell is refused too.
    """
    if unsafe := _LITERAL_UNSAFE_RE.search(path):
        raise error_cls(
            f"{field} '{path}' contains {_UNSAFE_NAMES[unsafe.group()]}, which "
            "a Yosys script cannot pass as a file name; rename the file or "
            "directory"
        )
    if not _PATTERN_RE.search(path):
        return
    try:
        others = sorted(_pattern_expansions(path) - {path})
    except OSError as exc:
        raise error_cls(
            f"{field} '{path}' contains a file name pattern Yosys expands, "
            f"and its directory cannot be listed to tell what it matches "
            f"({exc}); rename the file or directory"
        ) from exc
    if others:
        further = f" and {len(others) - 1} more" if len(others) > 1 else ""
        raise error_cls(
            f"{field} '{path}' is a file name pattern Yosys expands before "
            f"reading: it also matches '{others[0]}'{further}, so the engine "
            "could read that file instead; rename the file or directory"
        )
