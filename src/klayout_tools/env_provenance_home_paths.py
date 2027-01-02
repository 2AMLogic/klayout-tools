"""Find home-directory paths in one line of evidence text (issue #12550).

The scan reads source lines, so a path can be plain text or part of a JSON
string. The two disagree about a lone backslash. ``C:/Users\\tom\\test.gds`` is
a path in plain text, but JSON reads each ``\\t`` as a tab. Quotes alone do not
settle it, because a plain log line can quote a path too.

Detection therefore never depends on that choice. Every path is found in the
text as written, and the JSON reading can only end a match sooner.

Both readings pair backslashes from the left. The ``\\\\t`` that JSON writes for
a directory named ``t`` is a separator and a letter, never a tab.
"""

from __future__ import annotations

import re

__all__ = ["find_home_paths"]

# Four hex digits of a whitespace or control character.
_SPACE_HEX = (
    r"(?:00(?:[01][0-9a-fA-F]|20|85|[aA]0)|1680"
    r"|20(?:0[0-9aA]|2[89fF]|5[fF])|3000)"
)
_SPACE_ESCAPE = rf"\\(?:[bfnrt]|u{_SPACE_HEX})"

# A placeholder such as /Users/<author> is not a plausible user name.
_NAME = r"[A-Za-z0-9._-]+"
_POSIX_HOME = rf"/(?:Users|home)/{_NAME}"
_WINDOWS_SEP = r"(?:/|\\{1,2})"
_WINDOWS_USERS = rf"[A-Za-z]:{_WINDOWS_SEP}Users"
_ANY_HOME = rf"(?:{_POSIX_HOME}|{_WINDOWS_USERS}{_WINDOWS_SEP}{_NAME})"
# In "C:/Users\nC:/Users/tom", the first \n separates two paths.
_WINDOWS_HOME = rf"{_WINDOWS_USERS}(?!{_SPACE_ESCAPE}{_ANY_HOME}){_WINDOWS_SEP}{_NAME}"

# Punctuation belongs to a path unless another home path follows it.
_NEXT_HOME = (
    rf"(?:[^\w\s.\\/~-]{_POSIX_HOME}|[^\w\s.\\/-]{_WINDOWS_HOME}"
    rf"|{_SPACE_ESCAPE}{_ANY_HOME})"
)
# Backslash pairs are taken whole, so no escape starts at the second of a pair.
_TAIL = rf'(?:[^\s"\\]|\\{{1,2}}+)*?(?=$|[\s"]|{_NEXT_HOME})'
# One pattern for both styles, so C:/Users/tom is not also found as /Users/tom.
_HOME_PATH = (
    rf"(?:{_WINDOWS_HOME}(?:(?=[\\/]){_TAIL})?"
    rf"|(?<![/~]){_POSIX_HOME}(?:(?=/){_TAIL})?)"
)
_HOME_PATH_RE = re.compile(_HOME_PATH)
# The first branch skips a backslash pair outside a path and leaves group 1 unset.
_SCAN_RE = re.compile(rf"\\\\|(?:(?<![\w.-])|{_SPACE_ESCAPE})({_HOME_PATH})")

_JSON_ESCAPE = r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})'
_JSON_ESCAPE_RE = re.compile(_JSON_ESCAPE)
_SPACE_ESCAPE_RE = re.compile(_SPACE_ESCAPE)
# A quote opens a JSON string only where JSON allows one, unlike file="...".
# The closing quote is optional so an unterminated string is read just once.
_JSON_STRING_RE = re.compile(rf'(?<![^\s\[{{,:])"(?:[^"\\]++|{_JSON_ESCAPE})*+("?)')


def _blank_space_escapes(string: re.Match[str]) -> str:
    """Blank the whitespace escapes of a complete JSON string, keeping offsets."""
    if not string[1]:
        return string[0]
    return _JSON_ESCAPE_RE.sub(
        lambda escape: (
            " " * len(escape[0]) if _SPACE_ESCAPE_RE.match(escape[0]) else escape[0]
        ),
        string[0],
    )


def find_home_paths(line: str) -> list[str]:
    """Return each home path in ``line`` once, in order and as spelled there."""
    as_json = _JSON_STRING_RE.sub(_blank_space_escapes, line) if "\\" in line else line
    paths = []
    for found in _SCAN_RE.finditer(line):
        if found[1]:
            json_path = _HOME_PATH_RE.match(as_json, found.start(1))
            paths.append(json_path[0] if json_path else found[1])
    return paths
