"""The lexical layer under :mod:`klayout_tools.lef_header`: which text of a LEF
file is a comment, a quoted value or a property, which ``KEYWORD name ... END
name`` blocks sit at its top level, and where its statements start (issue
#11123).

LEF treats a newline like any other whitespace, and its keywords ignore case
while its identifiers do not. Nothing here is line-based.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import deque
from collections.abc import Iterator

#: Each match starts a token. A hash or semicolon embedded in a bare word is
#: part of that word. Quoted values can span lines and contain escaped quotes.
_QUOTED = r'"[^"\\]*(?:\\[\s\S][^"\\]*)*"'
_LITERAL = rf"#.*|{_QUOTED}"
_TOKEN_RE = re.compile(rf"{_LITERAL}|\S+")
# Skip ordinary geometry in bulk. Only these complete tokens need handling.
_SPECIAL_RE = re.compile(rf"(?<!\S)(?:{_LITERAL}|(?i:PROPERTY|BEGINEXT)(?!\S))")
_EXTENSION_BODY_RE = re.compile(
    rf"\s+{_QUOTED}(?=\s).*?(?<!\S)ENDEXT(?!\S)", re.IGNORECASE | re.DOTALL
)

#: After one of these keywords comes a name, even one spelled ``property``.
_NAME_FOLLOWS = (
    *("SITE", "LAYER", "MACRO", "PIN", "VIA", "VIARULE", "NONDEFAULTRULE"),
    "FOREIGN",
)

#: The opening of a top-level block. ``VIA``, ``VIARULE``, ``NONDEFAULTRULE``,
#: ``ARRAY`` and ``PROPERTYDEFINITIONS`` are matched so they are consumed whole:
#: the ``LAYER``/``SITE`` statements scoped inside them declare no layer or
#: site. ``KEYWORD name ;`` is a reference, not an opening.
_OPENING_RE = re.compile(
    r"(?<![^\s;])(?:(PROPERTYDEFINITIONS)(?!\S)"
    r"|(SITE|LAYER|MACRO|VIA|VIARULE|NONDEFAULTRULE|ARRAY)"
    r"\s+([^\s;]+)(?=\s)(?!\s*;))",
    re.IGNORECASE,
)

#: ``END name``. The name is only looked ahead at, so that the bare ``END`` of a
#: ``PORT`` does not use up the ``END`` which follows it.
_CLOSING_RE = re.compile(r"[Ee](?<![^\s;].)(?i:ND)(?=\s+([^\s;]+))")


#: The named blocks a block nests. One named like its container closes with the
#: same ``END name``, which is then not the container's. The ``MACRO`` pattern
#: starts with its first character, as above.
_NESTED = {
    "MACRO": r"[Pp](?<![^\s;].)(?i:IN)",
    "NONDEFAULTRULE": r"(?<![^\s;])(?i:LAYER|VIA)",
}

#: After one of these a statement starts: a ``;``, or an opening with no name.
_STATEMENT_FOLLOWS = (";", "PORT", "OBS", "UNITS")


def _is_name(previous: deque[str], spelling: str, names: set[str]) -> bool:
    """Whether this ``property`` names a block, after ``LAYER`` and the like or
    after their ``END``, instead of opening a statement."""
    tokens = [token.upper() for token in previous]
    third, second, last = ["", "", "", *tokens][-3:]
    if last == "END":
        return spelling in names
    if last not in _NAME_FOLLOWS:
        return False
    # In ``LAYER via``, or ``END via``, ``via`` is a name and takes none itself.
    return third == "END" or second not in (*_NAME_FOLLOWS, "END")


def _property_end(text: str, start: int) -> re.Match[str] | None:
    """A property has at least a name and a value. Only a whole semicolon
    token ends it: punctuation within an unquoted argument belongs to it."""
    argument_count = 0
    for word in _TOKEN_RE.finditer(text, start):
        if word[0] == ";":
            return word if argument_count >= 2 else None
        if not word[0].startswith("#"):
            argument_count += 1
    return None


def lef_statements(text: str) -> str:
    """``text`` without comments, extensions or ``PROPERTY`` statements, and
    with every quoted string emptied: whatever a value says, it declares
    nothing."""
    text = "\n".join(text.splitlines())
    kept: list[str] = []
    previous: deque[str] = deque(maxlen=3)
    names: set[str] = set()
    copied = position = 0
    while token := _SPECIAL_RE.search(text, position):
        previous.extend(_tokens_before(text, token.start(), position))
        value = token[0]
        position = token.end()
        if value.startswith("#"):
            replacement = ""
        elif value.startswith('"'):
            replacement = '""'
            previous.append(replacement)
        else:
            if value.upper() == "PROPERTY":
                closing = _property_end(text, position)
                if closing and _is_name(previous, value, names):
                    names.add(value)
                    closing = None
            else:  # BEGINEXT
                closing = _EXTENSION_BODY_RE.match(text, position)
            if closing is None:
                previous.append(value)
                continue
            position = closing.end()
            replacement = "\n" * text.count("\n", token.start(), position)
            previous.append(";")
        kept.extend((text[copied : token.start()], replacement))
        copied = position
    return "".join(kept) + text[copied:]


def _closing_name(name: str) -> str:
    """``END PROPERTYDEFINITIONS`` closes with a keyword, so in any case."""
    return name.upper() if name.upper() == "PROPERTYDEFINITIONS" else name


def _closing_of(
    statements: str,
    candidates: list[re.Match[str]],
    kind: str,
    name: str,
    start: int,
) -> re.Match[str] | None:
    """Which of the ``END name`` matches closes the ``kind`` block whose body
    begins at ``start``: the first that no nested block of that name claims."""
    nested = None
    if opening := _NESTED.get(kind):
        nested = re.compile(rf"{opening}\s+{re.escape(name)}(?=\s)(?!\s*;)")
    for index in range(
        bisect_left(candidates, start, key=re.Match.start), len(candidates)
    ):
        closing = candidates[index]
        if not (nested and nested.search(statements, start, closing.start())):
            return closing
        start = closing.end(1)
    return None


def top_level_blocks(statements: str) -> Iterator[tuple[str, str, str]]:
    """Yield ``(KEYWORD, name, body)`` for each top-level block of
    :func:`lef_statements` output, in source order, with the keyword
    upper-cased. An opening with no matching ``END name`` yields nothing."""
    closings: dict[str, list[re.Match[str]]] = {}
    for closing in _CLOSING_RE.finditer(statements):
        closings.setdefault(_closing_name(closing[1]), []).append(closing)

    position = 0
    while opening := _OPENING_RE.search(statements, position):
        kind = (opening[1] or opening[2]).upper()
        name = opening[3] or kind
        candidates = closings.get(name, [])
        end = _closing_of(statements, candidates, kind, name, opening.end())
        if end is None:
            position = opening.start() + 1
            continue
        yield kind, name, statements[opening.end() : end.start()]
        position = end.end(1)


def statement_tokens(statements: str) -> Iterator[str]:
    """The tokens of :func:`lef_statements` output, each ``;`` one of its own."""
    return iter(statements.replace(";", " ; ").split())


def _block_name(keyword: str, tokens: Iterator[str]) -> str | None:
    """What ``END`` repeats to close this block; ``None`` for a bare ``END``."""
    if keyword == "PIN":
        return next(tokens, "")
    return keyword if keyword == "TIMING" else None


def pin_statements(tokens: Iterator[str]) -> Iterator[tuple[str, str, list[str]]]:
    """``(pin, keyword, arguments)`` for each statement inside a ``PIN``, its
    ``PORT`` blocks included. ``tokens`` starts right after ``MACRO name``, and
    is read up to the macro's own ``END``."""
    #: The open blocks, by the name that closes each. The macro comes first.
    blocks: list[str | None] = [""]
    for word in tokens:
        keyword = word.upper()
        if keyword == "END":
            if blocks.pop() is not None:
                next(tokens, None)
            if not blocks:
                return
        elif keyword in ("PIN", "PORT", "OBS", "DENSITY", "TIMING"):
            blocks.append(_block_name(keyword, tokens))
        elif keyword != ";":
            # A statement: its arguments run to the next ``;``.
            args = list(iter(lambda: next(tokens, ";"), ";"))
            pin = blocks[1] if len(blocks) > 1 else None
            if pin is not None and args:
                yield pin, keyword, args


def _tokens_before(text: str, index: int, start: int = 0) -> list[str]:
    """Up to three tokens before ``index``, a ``;`` being a token of its own."""
    size = 64
    while True:
        tokens = text[max(start, index - size) : index].replace(";", " ; ").split()
        # A fourth shows that the window did not cut one of the last three.
        if len(tokens) > 3 or size >= index - start:
            return tokens[-3:]
        size *= 2


def _ends_statement(tokens: list[str]) -> bool:
    return not tokens or tokens[-1].upper() in _STATEMENT_FOLLOWS


def _starts_statement(text: str, index: int) -> bool:
    """Whether the token at ``index`` is the first of a statement, and so a
    keyword rather than part of a name or a value: nothing, a ``;``, a nameless
    opening or a block's ``END [name]`` comes before it."""
    if index and not (text[index - 1] == ";" or text[index - 1].isspace()):
        return False
    tokens = _tokens_before(text, index)
    if _ends_statement(tokens):
        return True
    for at in (-1, -2):  # a bare ``END``, then ``END name``
        if len(tokens) >= -at and tokens[at].upper() == "END":
            # Only an ``END`` in keyword position closes a block.
            earlier = tokens[:at]
            if _ends_statement(earlier) or earlier[-1].upper() == "END":
                return True
    return False


class Statement:
    """A pattern beginning with a keyword, matched only where a statement starts
    with it: the layer's ``WIDTH`` is not read from ``MINIMUMCUT 2 WIDTH 0.7 ;``.
    Ignores case, as LEF keywords do."""

    def __init__(self, pattern: str) -> None:
        self._pattern = re.compile(pattern, re.IGNORECASE)

    def search(self, text: str) -> re.Match[str] | None:
        """The first such match in :func:`lef_statements` output."""
        matches = self._pattern.finditer(text)
        return next((m for m in matches if _starts_statement(text, m.start())), None)
