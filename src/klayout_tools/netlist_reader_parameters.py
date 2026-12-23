"""Parameter boundaries the native SPICE reader can consume (#10554)."""

from __future__ import annotations

import re

_SPECIAL = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(?P<unclosed>['"])|[(){};]"""
)
_CLOSER = {"(": ")", "{": "}"}
_NAME = re.compile(r"[a-zA-Z0-9_.$]+")
_COMPARISON = re.compile(r"==|[<>!]=")
_NON_NATIVE_SPACE = re.compile(r"[^\S \t\f\v]|\x00")
_COMMENT_DOLLAR = re.compile(r"(?<!\S)\$(?!\S)")
# A standalone star introducing prose before another assignment is ambiguous.
# Numeric and grouped operands after a star are ordinary SPICE arithmetic.
_COMMENT_STAR = re.compile(r"(?<!\S)\*\s+[a-zA-Z_$][a-zA-Z0-9_.$]*(?!\S)")
_OPERATORS = "+-*/%,!<>^&|=?:~"
_SEPARATOR_ERROR = "separate device parameters with ASCII whitespace"


def _outside_expressions(card: str) -> str:
    """Keep outer text, masking quoted words and balanced groups as operands."""
    pieces: list[str] = []
    closers: list[str] = []
    start = 0
    for token in _SPECIAL.finditer(card):
        symbol = token[0]
        if not closers:
            pieces.append(card[start : token.start()])
            if symbol == ";":
                if (
                    token.start()
                    and not card[token.start() - 1].isspace()
                    and "=" in card[token.end() :]
                ):
                    raise ValueError(
                        "separate the inline ; comment from the preceding field"
                    )
                return "".join(pieces)
            # An expression can stand for an operand, never an unquoted name.
            pieces.append("()")
        if token.lastgroup == "unclosed":
            raise ValueError("close the quoted SPICE expression")
        if symbol in _CLOSER:
            closers.append(_CLOSER[symbol])
        elif symbol in (")", "}") and (not closers or closers.pop() != symbol):
            raise ValueError("balance the SPICE expression delimiters")
        start = token.end()
    if closers:
        raise ValueError("balance the SPICE expression delimiters")
    pieces.append(card[start:])
    return "".join(pieces)


def _before_assignment(part: str, *, first: bool) -> str | None:
    """Split off the next name from positional fields or the preceding value."""
    if _COMMENT_DOLLAR.search(part):
        return "move the trailing $ comment to its own line"
    fields = part.rsplit(None, 1)
    if len(fields) != 2:
        return _SEPARATOR_ERROR
    prefix, name = fields
    if name.startswith("*") or prefix.endswith("*"):
        return "move the trailing * comment to its own line"
    if _COMMENT_STAR.search(prefix):
        return (
            "quote the symbolic product or move the trailing * comment to its own line"
        )
    if not _NAME.fullmatch(name) or prefix.endswith(","):
        return _SEPARATOR_ERROR
    if not first and prefix[-1] in _OPERATORS:
        return "complete the value before the next device parameter"
    return None


def reader_parameter_error(card: str) -> str | None:
    """Check successive assignments without evaluating their SPICE values."""
    if "=" not in card:
        return None
    try:
        outer = _outside_expressions(card)
    except ValueError as exc:
        return str(exc)
    prefix, equals, tail = outer.partition("=")
    if not equals:
        return None
    if _NON_NATIVE_SPACE.search(outer):
        return _SEPARATOR_ERROR
    if error := _before_assignment(prefix, first=True):
        return error
    # Comparisons in values contain equals signs of their own. Keep an
    # operator in their place so an incomplete comparison is still detected.
    parts = _COMPARISON.sub("<", tail).split("=")
    for part in parts[:-1]:
        if error := _before_assignment(part, first=False):
            return error
    if not parts[-1].strip():
        return "supply a value for each device parameter"
    return None
