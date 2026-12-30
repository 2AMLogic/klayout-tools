"""Lexical helpers for gate-level Verilog text shared by LVS and SDF preflight."""

import re

# An escaped identifier or a string literal, each to be consumed whole. Compile
# it with ``re.S``: a backslash-newline continues a string onto the next line.
VERILOG_OPAQUE_PATTERN = r'\\\S+|"(?:\\.|[^"\\])*"'

# Match escaped identifiers and strings as whole tokens so punctuation or
# keywords inside them are never mistaken for comments or module boundaries.
_VERILOG_TOKEN_RE = re.compile(
    VERILOG_OPAQUE_PATTERN + r"|(?P<comment>/\*.*?\*/|//[^\n]*)"
    r"|(?P<endmodule>(?<![\w$])endmodule(?![\w$]))",
    re.S,
)


def strip_verilog_comments(text: str) -> str:
    return _VERILOG_TOKEN_RE.sub(
        lambda token: " " if token.lastgroup == "comment" else token[0], text
    )


def mask_verilog_comments_and_strings(text: str) -> str:
    """``text`` with its comments and string literals blanked and its length
    kept, so a span found here can be sliced out of ``text``. For locating
    code only: a parser must read the slice, not this mask."""
    return _VERILOG_TOKEN_RE.sub(
        lambda token: (
            " " * len(token[0])
            if token.lastgroup == "comment" or token[0].startswith('"')
            else token[0]
        ),
        text,
    )


def split_verilog_modules(text: str) -> list[str]:
    """Return comment-stripped chunks ending at each `endmodule`, plus the tail."""
    chunks: list[str] = []
    parts: list[str] = []
    start = 0
    for token in _VERILOG_TOKEN_RE.finditer(text):
        if token.lastgroup is None:
            continue
        parts.append(text[start : token.start()])
        start = token.end()
        if token.lastgroup == "comment":
            parts.append(" ")
        else:
            chunks.append("".join(parts))
            parts.clear()
    parts.append(text[start:])
    chunks.append("".join(parts))
    return chunks


def split_top_level(text: str, seps: str = ",") -> list[str]:
    """Split ``text`` on any character in ``seps`` that is not nested inside
    ``()``/``[]``/`{}` -- used for both a module's port list and one
    instance's `.PORT(NET), .PORT(NET)` connection list, neither of which
    can contain a top-level comma any other way in this grammar."""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    escaped = False
    for char in text:
        if char == "\\" or (escaped and not char.isspace()):
            escaped = True
            current.append(char)
            continue
        escaped = False
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        if char in seps and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]
