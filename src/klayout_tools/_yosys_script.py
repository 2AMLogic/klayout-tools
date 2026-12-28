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

:func:`require_literal_path` refuses names that cannot be read literally.
:func:`yosys_path_token` handles token delimiters in the remaining paths.
"""

from __future__ import annotations

import re

#: What splits a bare token, ends its command or starts a comment.
_TOKEN_SPLIT_RE = re.compile(r"[\s;#]")
#: Characters that end a script token or make Yosys expand the path.
_LITERAL_UNSAFE_RE = re.compile(r'["\r\n\\*?\[]')

_UNSAFE_NAMES = {
    '"': "a double quote",
    "\n": "a line feed",
    "\r": "a carriage return",
    "\\": "a backslash",
    "*": "a Yosys filename pattern character ('*')",
    "?": "a Yosys filename pattern character ('?')",
    "[": "a Yosys filename pattern character ('[')",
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


def literal_path_problem(path: str) -> str | None:
    """Describe a path that cannot be written and read literally in Yosys.

    Reject pattern syntax even when the matching files do not exist yet.
    Yosys expands it at read time, with rules supplied by its runtime.
    """
    if unsafe := _LITERAL_UNSAFE_RE.search(path):
        return _UNSAFE_NAMES[unsafe.group()]
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return "a character that cannot be written to a UTF-8 script"
    return None


def require_literal_path(path: str, field: str, error_cls: type[Exception]) -> None:
    """Raise ``error_cls`` if the engine cannot open ``path`` literally."""
    if problem := literal_path_problem(path):
        raise error_cls(
            f"{field} '{path}' contains {problem}, which a Yosys script "
            "cannot pass as a literal file name; rename the file or directory"
        )
