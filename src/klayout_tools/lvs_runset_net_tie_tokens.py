"""One SPICE card of a reference, as tokens (issue #9731).

The lexer under :mod:`klayout_tools.lvs_runset_net_ties`. A card is not simply
whitespace-separated: a parameter expression carries spaces of its own
(``w={ 1u + 2u }``, ``w='a * b'``, ``w = 1u``), and read as separate tokens it
would count as more positional fields -- more nodes, or a callee read as a node
-- so the join would rewrite a name it must leave alone. Here such an
expression is one token. Kept out of the join's own module, which sits at its
file-size ceiling.
"""

from __future__ import annotations

import re

from ._spice_text import strip_spice_inline_comment

#: One token of a card: its text and its ``[start, end)`` in the card's own
#: text, so a node is replaced in place and every other byte -- spacing,
#: comments, the line breaks of a continuation -- is kept.
Span = tuple[str, int, int]

#: What closes each opener inside a parameter expression: ``{...}`` and
#: ``(...)`` nest, a quoted ``'...'`` or ``"..."`` holds everything else.
_CLOSER = {"{": "}", "(": ")", "'": "'", '"': '"'}

#: The ``=`` of a ``key = value`` parameter, with the space around it.
_ASSIGN = re.compile(r"\s*=\s*")


def _group(closers: list[str], char: str) -> None:
    """Update the stack of open groups for ``char``: a quote ends only at its
    own closer, any other group also opens a nested one."""
    if closers and char == closers[-1]:
        closers.pop()
    elif char in _CLOSER and not (closers and closers[-1] in "'\""):
        closers.append(_CLOSER[char])


def _masked(raw: str) -> str:
    """``raw`` with everything that cannot end a token blanked, character for
    character. Comments and the ``+`` opening a continuation line become
    spaces; everything inside a group becomes ``x``, and a group still open at
    a line's end runs on through its comment, its break and the next line's
    ``+``."""
    closers: list[str] = []
    parts: list[str] = []
    for index, line in enumerate(raw.split("\n")):
        kept = strip_spice_inline_comment(line)
        first = len(kept) - len(kept.lstrip()) + 1 if index else 0
        masked: list[str] = []
        for at, char in enumerate(line):
            if not first <= at < len(kept):
                masked.append("x" if closers else " ")
                continue
            inside = bool(closers)
            _group(closers, char)
            masked.append("x" if inside or closers else char)
        parts.append("".join(masked) + ("x" if closers else "\n"))
    return "".join(parts)[:-1]


def token_spans(raw: str) -> list[Span]:
    """``(token, start, end)`` for each token of a card's ``raw`` text.

    A token ends at whitespace outside any ``{...}``, ``(...)``, ``'...'`` or
    ``"..."`` group, and not beside the ``=`` of a parameter: ``w={ 1u + 2u }``
    and ``w = 1u`` are each one token, never several positional fields that
    would shift where the nodes end. A group may run over a continuation
    line, and an unclosed one runs to the card's end. The package's shared
    inline-comment rule ends a line's tokens (a standalone ``$`` is a comment,
    a ``$`` glued to its neighbours is a name such as ``$1``), and the ``+``
    opening a continuation line is not one.
    """
    masked = _ASSIGN.sub(lambda found: "x" * len(found.group()), _masked(raw))
    return [
        (raw[found.start() : found.end()], found.start(), found.end())
        for found in re.finditer(r"\S+", masked)
    ]
