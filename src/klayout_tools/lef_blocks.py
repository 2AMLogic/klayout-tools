"""The lexical layer under :mod:`klayout_tools.lef_header`: which text of a LEF
file is a comment or a quoted value, and which ``KEYWORD name ... END name``
blocks sit at its top level (issue #11123).

LEF treats a newline like any other whitespace, and its keywords ignore case
while its identifiers do not. Nothing here is line-based.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterator

#: A quoted string, a ``#`` comment or a ``BEGINEXT ... ENDEXT`` extension. One
#: left-to-right pass, so a ``#`` inside a string starts no comment and a quote
#: inside a comment opens no string. Here and in :data:`_CLOSING_RE`, each
#: pattern starts with its first character and looks back afterwards, so ``re``
#: can skip to candidates: macro LEFs run to tens of megabytes.
_NOT_A_STATEMENT_RE = re.compile(
    r'("[^"\\]*(?:\\[\s\S][^"\\]*)*")'
    r"|#.*"
    r"|[Bb](?<![^\s;].)(?i:EGINEXT)(?!\S)[\s\S]*?(?<!\S)(?i:ENDEXT)(?!\S)"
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


def lef_statements(text: str) -> str:
    """``text`` without comments or extensions, and with every quoted string
    emptied: whatever a value says, it declares nothing."""
    return _NOT_A_STATEMENT_RE.sub(
        lambda match: '""' if match[1] else "", "\n".join(text.splitlines())
    )


def _closing_name(name: str) -> str:
    """``END PROPERTYDEFINITIONS`` closes with a keyword, so in any case."""
    return name.upper() if name.upper() == "PROPERTYDEFINITIONS" else name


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
        index = bisect_left(candidates, opening.end(), key=re.Match.start)
        if index == len(candidates):
            position = opening.start() + 1
            continue
        closing = candidates[index]
        yield kind, name, statements[opening.end() : closing.start()]
        position = closing.end(1)
