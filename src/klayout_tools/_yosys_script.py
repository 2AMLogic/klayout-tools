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

:func:`yosys_path_token` handles token delimiters. Frontend inputs use
``yosys_filename`` to escape patterns as well. Generated artifacts use a
path without pattern characters because the same path is passed to readers
and writers, which handle backslashes differently.
"""

from __future__ import annotations

import os
import re

#: What splits a bare token, ends its command or starts a comment.
_TOKEN_SPLIT_RE = re.compile(r"[\s;#]")
_SCRIPT_UNSAFE_RE = re.compile(r'["\r\n]')
_UNESCAPED_UNSAFE_RE = re.compile(r'["\r\n\\*?\[]')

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


def write_json_lines(path: str | os.PathLike[str]) -> list[str]:
    """Finish a producer script with its JSON and a counter-only RTLIL dump.

    The empty selection omits all modules. Resetting the design would reset
    the counter as well on 0.72.
    """
    return [
        f"write_json {yosys_path_token(path)}",
        "select -none",
        "write_rtlil -selected",
    ]


def read_json_lines(path: str | os.PathLike[str], autoidx: int) -> list[str]:
    """Restore the producer's name counter before importing its design JSON.

    Yosys 0.72 omits the counter from JSON. RTLIL's ``autoidx`` raises it
    without replacing a larger value in the reader.
    """
    return [
        "read_rtlil <<EOT",
        f"autoidx {autoidx}",
        "EOT",
        f"read_json {yosys_path_token(path)}",
    ]


def literal_path_problem(path: str, *, allow_patterns: bool = False) -> str | None:
    """Describe a path that cannot be written and read literally in Yosys.

    A writer takes a literal path. A frontend reader expands patterns, so
    only allow pattern characters for reads that escape them.
    """
    unsafe_re = _SCRIPT_UNSAFE_RE if allow_patterns else _UNESCAPED_UNSAFE_RE
    if unsafe := unsafe_re.search(path):
        return _UNSAFE_NAMES[unsafe.group()]
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return "a character that cannot be written to a UTF-8 script"
    return None


def require_literal_path(
    path: str, field: str, error_cls: type[Exception], *, allow_patterns: bool = False
) -> None:
    """Raise ``error_cls`` if the engine cannot open ``path`` literally."""
    if problem := literal_path_problem(path, allow_patterns=allow_patterns):
        raise error_cls(
            f"{field} '{path}' contains {problem}, which a Yosys script "
            "cannot pass as a literal file name; rename the file or directory"
        )
