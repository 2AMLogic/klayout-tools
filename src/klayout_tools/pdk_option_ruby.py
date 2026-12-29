"""A rule deck's Ruby text without what it does not execute (issue #10314).

The option reader matches ``case``/``when``/``extract_devices`` lexically, so a
declaration quoted in a log message or commented out has to be gone first.
"""

from __future__ import annotations

import re

_BLOCK_COMMENT_RE = re.compile(r"^=begin\b.*?^=end\b[^\n]*", re.M | re.S)
# Scanned left to right, so a quote inside a comment opens no string and a `#`
# inside a string starts no comment. A closing quote run into a word is another
# string's opening one, so a scan that lost its place finds it again.
_LEXEME_RE = re.compile(
    r"""
      <<[~-]?(?P<mark>['"]?)(?P<tag>[A-Z_]\w*)(?P=mark)[^\n]*\n
          (?P<heredoc>.*?)(?=^[ \t]*(?P=tag)\b)
    | (?P<comment>\#[^\n]*)
    | \?\\?['"`\#](?=[\s,)\]}.;]|$)                 # a character literal
    | \$['"`]                                       # a special global
    | '(?P<single>(?:\\.|[^'\\])*)'(?![\w$])
    | "(?P<double>(?:\\.|\#\{[^{}]*\}|\#(?!\{[^{}]*\})|[^"\\\#])*)"(?![\w$])
    | `(?P<backtick>(?:\\.|[^`\\])*)`
    | %[qQwWiI]?(?:\{(?P<brace>[^{}]*)\}|\((?P<paren>[^()]*)\)|\[(?P<square>[^\[\]]*)\])
    | (?:[(,=~!|&{\[;:?]|^|\bwhen|\bif|\bunless)[ \t]*
          /(?![/*\s])(?P<regex>(?:\\.|[^/\\\n])*)/
    """,
    re.X | re.M | re.S,
)
_CONTENT_GROUPS = (
    "heredoc",
    "single",
    "double",
    "backtick",
    "brace",
    "paren",
    "square",
    "regex",
)
_DECLARATION = "extract_devices"
# What makes a double-quoted literal other than its own text: interpolation
# (`#{x}`, `#$x`, `#@x`) or an escape.
COMPUTED_RE = re.compile(r"""\\|#[{$@]""")


def ruby_code(text: str) -> str:
    """``text`` without ``=begin``/``=end`` blocks and ``#`` comments, and with
    the content of every literal that spans lines or quotes an
    ``extract_devices`` call blanked. Other literals are kept: they are the
    ``when`` values and the device class names."""
    return _LEXEME_RE.sub(_blank, without_block_comments(text))


def without_block_comments(text: str) -> str:
    """``text`` without its ``=begin``/``=end`` blocks."""
    return _BLOCK_COMMENT_RE.sub("", text)


def strings_masked(code: str) -> str:
    """:func:`ruby_code` output with the content of every literal blanked,
    position for position, so a keyword quoted in a string is not matched."""
    return _LEXEME_RE.sub(_mask, code)


def _mask(match: re.Match[str]) -> str:
    whole = match[0]
    for group in _CONTENT_GROUPS:
        if match[group] is not None:
            return _masked_group(match, group)
    return whole


def _masked_group(match: re.Match[str], group: str) -> str:
    """The whole match with ``group``'s content blanked, newlines kept."""
    whole = match[0]
    start, end = (at - match.start() for at in match.span(group))
    return whole[:start] + re.sub(r"[^\n]", "_", match[group]) + whole[end:]


def _blank(match: re.Match[str]) -> str:
    whole = match[0]
    if match["comment"] is not None:
        return ""
    for group in _CONTENT_GROUPS:
        content = match[group]
        if content is not None and ("\n" in content or _DECLARATION in content):
            return _masked_group(match, group)
    return whole
