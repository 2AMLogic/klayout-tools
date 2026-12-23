"""Parameter boundaries the native SPICE reader can consume (#10554)."""

from __future__ import annotations

import re

# A quoted word, a grouping delimiter or the native reader's inline comment.
_SPECIAL = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(?P<unclosed>['"].*)|[(){};]"""
)
_COMMENT_WORD = re.compile(r"(?:^|[ \t])([*$])(?=[ \t]|$)")
_COMMA_BEFORE_NAME = re.compile(r",[ \t]*[^, \t]*$")
_SPACE = re.compile(r"[ \t]+")
_NON_NATIVE_SPACE = re.compile(r"[^\S \t]|\x00")
_SEPARATOR_ERROR = "separate device parameters with ASCII whitespace"


def _outside_expressions(card: str) -> str:
    """Mask complete groups and quoted words so only outer delimiters count."""
    pieces: list[str] = []
    end = len(card)
    start = depth = 0
    group_start = 0
    for token in _SPECIAL.finditer(card):
        if token.lastgroup == "unclosed":
            break
        symbol = token[0]
        if symbol in ("(", "{"):
            if depth == 0:
                group_start = token.start()
            depth += 1
        elif depth:
            if symbol in (")", "}"):
                depth -= 1
                if depth == 0:
                    pieces.extend((card[start:group_start], "_"))
                    start = token.end()
        elif symbol == ";":
            end = token.start()
            break
        elif symbol.startswith(('"', "'")):
            pieces.extend((card[start : token.start()], "_"))
            start = token.end()
    # An unmatched opener cannot hide the rest of the parameter list.
    pieces.append(card[start:end])
    return "".join(pieces)


def reader_parameter_error(card: str) -> str | None:
    """Check successive assignments without interpreting their SPICE values."""
    if "=" not in card:
        return None
    parts = _outside_expressions(card).split("=")
    if len(parts) == 1:
        return None
    for index, part in enumerate(parts[:-1]):
        if comment := _COMMENT_WORD.search(part):
            return f"move the trailing {comment[1]} comment to its own line"
        fields = part.strip(" \t")
        if _COMMA_BEFORE_NAME.search(fields):
            return _SEPARATOR_ERROR
        if index:
            # Between two equals signs we need a value AND the next name.
            # Python's default whitespace split would accept Unicode spaces.
            if not _SPACE.search(fields) or _NON_NATIVE_SPACE.search(fields):
                return _SEPARATOR_ERROR
    if not parts[-1].strip(" \t"):
        return "supply a value for each device parameter"
    return None
