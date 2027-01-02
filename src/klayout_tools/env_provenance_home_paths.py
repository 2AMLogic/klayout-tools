"""Find home-directory paths in one line of evidence text (issue #12550).

Only a JSON string gives a backslash an escape meaning. Even there, a quoted
Windows path such as "C:/Users\\tom\\test.gds" can look like JSON with two tabs.
Keep that path if interpreting the escapes would hide the user's name.
"""

from __future__ import annotations

import re

__all__ = ["find_home_paths"]

# A placeholder such as /Users/<author> is not a plausible user name.
_NAME = r"[A-Za-z0-9._-]+"
_POSIX_HOME = rf"/(?:Users|home)/{_NAME}"
_WINDOWS_SEP = r"(?:/|\\{1,2})"
_WINDOWS_HOME = rf"[A-Za-z]:{_WINDOWS_SEP}Users{_WINDOWS_SEP}{_NAME}"

# Punctuation belongs to a path unless another home path follows it.
_NEXT_HOME = rf"(?:[^\w\s.\\/~-]{_POSIX_HOME}|[^\w\s.\\/-]{_WINDOWS_HOME})"
_TAIL = rf'[^\s"]*?(?=$|[\s"]|{_NEXT_HOME})'
# One pattern for both styles, so C:/Users/tom is not also found as /Users/tom.
_HOME_PATH_RE = re.compile(
    rf"(?<![\w.-])(?:{_WINDOWS_HOME}(?:[\\/]{_TAIL})?"
    rf"|(?<![/~]){_POSIX_HOME}(?:/{_TAIL})?)"
)

# A JSON string can start a line or follow an array/object delimiter or a
# quoted key and colon. The key may be on the previous line. A plain log's
# file="..." or path: "..." stays literal.
# Consume even a truncated string once, including its complete escape sequences.
_JSON_ESCAPE = r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})'
_JSON_STRING_RE = re.compile(
    r'(?:^|(?<=[\[{,])|(?:^|(?<="))\s*:)\s*"'
    rf'(?:[^"\\]++|{_JSON_ESCAPE})*+"?'
)

# Four hex digits of a whitespace or control character.
_SPACE_HEX = (
    r"(?:00(?:[01][0-9a-fA-F]|20|85|[aA]0)|1680"
    r"|20(?:0[0-9aA]|2[89fF]|5[fF])|3000)"
)
_SPACE_ESCAPE = rf"\\(?:[bfnrt]|u{_SPACE_HEX})"
# Group 1 preserves a backslash pair so its second half never starts an escape.
_BOUNDARY_RE = re.compile(
    rf'(\\\\)|\\"|{_SPACE_ESCAPE}(?={_WINDOWS_HOME}|{_POSIX_HOME})'
)
_WHITESPACE_RE = re.compile(rf"(\\\\)|{_SPACE_ESCAPE}")


def _blank_escapes(line: str, pattern: re.Pattern[str]) -> str:
    """Replace selected JSON escapes with spaces, preserving source offsets."""

    def blank(escape: re.Match[str]) -> str:
        return escape[1] or " " * len(escape[0])

    return _JSON_STRING_RE.sub(lambda string: pattern.sub(blank, string[0]), line)


def find_home_paths(line: str) -> list[str]:
    """Return each home path in `line` once, in order and as spelled there."""
    if "\\" not in line or '"' not in line:
        return _HOME_PATH_RE.findall(line)

    # An escaped quote or whitespace introducing another home always separates
    # paths. Other whitespace escapes can shorten a path, e.g. before log text,
    # but must not erase a plausible Windows home from a quoted plain log.
    separated = _blank_escapes(line, _BOUNDARY_RE)
    as_json = _blank_escapes(separated, _WHITESPACE_RE)
    matches = []
    for path in _HOME_PATH_RE.finditer(separated):
        json_path = _HOME_PATH_RE.match(as_json, *path.span())
        matches.append(json_path[0] if json_path else path[0])
    return matches
