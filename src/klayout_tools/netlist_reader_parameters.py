"""Parameter boundaries the native SPICE reader can consume (#10554)."""

from __future__ import annotations

import re
from collections.abc import Iterator

_SPECIAL = re.compile(
    r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|(?P<unclosed>['"])|[=<>!]=|[(){}=;]"""
)
_PLAIN_EQUALS = re.compile(r"(?<![=<>!])=(?!=)")
# Most cards are plain words and values, and need no further inspection.
_PLAIN_CARD = re.compile(
    r"[\w. \t]*(?:[ \t][\w.]+[ \t]*=[ \t]*-?[\w.]+)+[ \t]*", re.ASCII
)
_CLOSER = {"(": ")", "{": "}"}
_NAME = re.compile(r"[a-zA-Z0-9_.$]+")
_NON_NATIVE_SPACE = re.compile(r"[^\S \t\f\v]|\x00")
_COMMENT_DOLLAR = re.compile(r"(?<!\S)\$(?!\S)")
# A standalone star introducing prose before another assignment is ambiguous.
# Numeric and grouped operands after a star are ordinary SPICE arithmetic.
_COMMENT_STAR = re.compile(r"(?<!\S)\*\s+[a-zA-Z_$][a-zA-Z0-9_.$]*(?!\S)")
_OPERATORS = "+-*/%,!<>^&|=?:~"
# The text the native expression parser reads as one value, after masking. A
# quoted or braced value ends at its closing delimiter.
_OPERAND = (
    r"(?:[-+!]\s*)*(?:"
    r"(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?[a-zA-Z]*"
    r"|[a-zA-Z_.$][\w.$]*(?:\s*\(\))?"
    r"|\(\))"
)
_CHAIN = rf"{_OPERAND}(?:\s*(?:\*\*|[=<>!]=|&&|\|\||[-+*/%^<>])\s*{_OPERAND})*"
_VALUE = re.compile(
    rf"\s*(?:\{{=?\}}|{_CHAIN}(?:\s*\?\s*{_CHAIN}\s*:\s*{_CHAIN})?)", re.ASCII
)
_SEPARATOR_ERROR = "separate device parameters with ASCII whitespace"
_BALANCE_ERROR = "balance the SPICE expression delimiters"
_QUOTE_ERROR = "close the quoted SPICE expression"
_DOLLAR_ERROR = "move the trailing $ comment to its own line"
_STAR_ERROR = "move the trailing * comment to its own line"


def _skip_group(opening: str, tokens: Iterator[re.Match[str]]) -> tuple[str, int]:
    """Consume a balanced group, returning its mask and end position.

    Braces, unlike parentheses, do not shield an equals sign from the native
    reader, so the mask keeps one that belongs to a comparison.
    """
    closers = [_CLOSER[opening]]
    exposed = ""
    for token in tokens:
        symbol = token[0]
        if token.lastgroup == "unclosed":
            raise ValueError(_QUOTE_ERROR)
        if symbol in _CLOSER:
            closers.append(_CLOSER[symbol])
        elif symbol in (")", "}"):
            if closers.pop() != symbol:
                break
            if not closers:
                return opening + exposed + symbol, token.end()
        elif symbol[-1] == "=" and opening == "{":
            if symbol == "=":
                raise ValueError("remove the assignment from inside the braces")
            exposed = "="
    raise ValueError(_BALANCE_ERROR)


def _starts_comment(before: str, *, in_value: bool) -> bool:
    """Whether a semicolon ends the card here.

    It does after a space or a complete value. Elsewhere it can belong to a
    positional node name (A;1).
    """
    if not before or before[-1].isspace():
        return True
    return in_value and _VALUE.fullmatch(before) is not None


def _split_assignments(card: str) -> list[str]:
    """Split a card at its assignments, up to any inline ; comment.

    Quoted words and balanced groups are masked as operands. An equals sign
    left in a part therefore belongs to a comparison.
    """
    parts: list[str] = []
    part = ""
    in_value = False
    start = 0
    tokens = _SPECIAL.finditer(card)
    for token in tokens:
        symbol = token[0]
        part += card[start : token.start()]
        start = token.end()
        if symbol == ";":
            if _starts_comment(part, in_value=in_value):
                return [*parts, part]
            in_value = False
            part += symbol
        elif symbol == "=":
            parts.append(part)
            part = ""
            in_value = True
        elif symbol in _CLOSER:
            mask, start = _skip_group(symbol, tokens)
            part += mask
        elif symbol in (")", "}"):
            raise ValueError(_BALANCE_ERROR)
        elif token.lastgroup == "unclosed":
            raise ValueError(_QUOTE_ERROR)
        elif symbol.endswith("="):
            part += symbol
        else:
            # KLayout also sees assignments inside a quoted parameter value.
            # Positional quoted names can contain a literal equals sign.
            if in_value and not part.strip() and _PLAIN_EQUALS.search(symbol):
                raise ValueError("remove the assignment from inside the quotes")
            part += "{}"
    return [*parts, part + card[start:]]


def _comparison_error(text: str) -> str | None:
    """Reject an equals sign beyond the value, where the reader cannot pass it."""
    value = _VALUE.match(text)
    if "=" not in text[value.end() if value else 0 :]:
        return None
    if _COMMENT_DOLLAR.search(text):
        return _DOLLAR_ERROR
    if _COMMENT_STAR.search(text):
        return _STAR_ERROR
    return "complete the comparison or move trailing comment text to its own line"


def _before_assignment(part: str, *, first: bool) -> str | None:
    """Split off the next name from positional fields or the preceding value."""
    if _COMMENT_DOLLAR.search(part):
        return _DOLLAR_ERROR
    fields = part.rsplit(None, 1)
    if len(fields) != 2:
        return _SEPARATOR_ERROR
    prefix, name = fields
    if name.startswith("*") or prefix.endswith("*"):
        return _STAR_ERROR
    if _COMMENT_STAR.search(prefix):
        return (
            "quote the symbolic product or move the trailing * comment to its own line"
        )
    if not _NAME.fullmatch(name) or prefix.endswith(","):
        return _SEPARATOR_ERROR
    if first:
        # The native reader has no comparisons among the positional fields.
        return _SEPARATOR_ERROR if "=" in prefix else None
    if ";" in prefix:
        return "separate the inline ; comment from the preceding value"
    if prefix[-1] in _OPERATORS:
        return "complete the value before the next device parameter"
    return _comparison_error(prefix)


def reader_parameter_error(card: str) -> str | None:
    """Check successive assignments without evaluating their SPICE values."""
    if "=" not in card or _PLAIN_CARD.fullmatch(card):
        return None
    try:
        *assigned, last = _split_assignments(card)
    except ValueError as exc:
        return str(exc)
    if not assigned:
        return _SEPARATOR_ERROR if "=" in last else None
    if any(_NON_NATIVE_SPACE.search(part) for part in (*assigned, last)):
        return _SEPARATOR_ERROR
    for index, part in enumerate(assigned):
        if error := _before_assignment(part, first=not index):
            return error
    if not last.strip():
        return "supply a value for each device parameter"
    return _comparison_error(last)


def reader_parameters_complete(card: str) -> bool:
    """Whether the native reader's value forms cover every assignment in full.

    A reader can accept a card while discarding trailing expression text,
    for example ``ng={1}*2``. Such a parse cannot prove card equality.
    Use the same quote, group and comment boundaries as the pre-read check.
    """
    if "=" not in card or _PLAIN_CARD.fullmatch(card):
        return True
    try:
        _, *values = _split_assignments(card)
    except ValueError:
        return False
    if not values:
        return True
    for part in values[:-1]:
        fields = part.rsplit(None, 1)
        if len(fields) != 2 or _VALUE.fullmatch(fields[0].strip()) is None:
            return False
    return _VALUE.fullmatch(values[-1].strip()) is not None
