"""The cards ngspice puts in a deck for a file or a ``.lib`` section (#10657).

One walk for every reader that takes *content* from an include closure, so
each sees the same cards in the same order:

- an inline ``.include`` is replaced by the file's cards where it sits, each
  time it appears, so a later assignment wins as it does in the deck;
- a library is read once, whole: every section's inline includes join the
  search, selected or not;
- a ``.lib <file> <section>`` card is looked up only after those reads, when
  its own section is expanded, depth first, with the library that declares it
  as its fallback.

A card naming a file that was not read (missing, the executing host's, past a
bound) stays in the stream as ``unresolved``; the caller decides whether that
refuses the run.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace

from ._spice_logical import join_backslashes, logical_lines_with_comments
from ._spice_text import spice_lib_section, spice_lib_tokens
from .sim_include_reader import ClosureReader
from .sim_netlist_includes import (
    _LIB_DIRECTIVE,
    _NETLIST_INCLUDE_RE,
    _split_include_target,
)

#: Bounds on one walk: distinct files opened, nesting of includes and library
#: references, and files expanded counting every repeat.
MAX_FILES = 128
MAX_DEPTH = 16
_MAX_EXPANSIONS = 4096

#: A ``.include``/``.lib`` operand that starts with a variable. The shared
#: comment rule reads its ``$`` as a comment, so these are matched as written.
_VARIABLE_RE = re.compile(r"^\$[A-Za-z_{(]")
#: Spellings ngspice takes for a file-naming card that klt does not follow.
_INCLUDE_LIKE_RE = re.compile(r"^\s*\.inc\S*\s+\S", re.IGNORECASE)
_LIB_LIKE_RE = re.compile(r"^\s*\.lib\w+\s+\S+\s+\S", re.IGNORECASE)
_VARIABLE_LIB_RE = re.compile(
    r"^\s*\.lib\s+[\"']?(\$[A-Za-z_{(][^\s\"';]*)[\"']?\s+([^\s;$]+)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Card:
    """One logical line. ``kind`` is ``""`` for ordinary text, ``lib`` for a
    file-bearing ``.lib``, ``section`` for a ``.lib <name>`` opener or
    ``unresolved`` for a card whose file was not read."""

    path: str
    raw: list[str]
    first: int
    last: int
    code: str
    kind: str = ""
    target: str = ""
    section: str = ""


class DeckExpansion:
    """Expand files and library sections on one ``reader``, in ngspice's read
    order. Use one instance per generated deck; ``parsed`` shares the files'
    own cards between the instances of several decks."""

    def __init__(
        self,
        reader: ClosureReader,
        *,
        max_files: int = MAX_FILES,
        fold_backslashes: bool = False,
        parsed: dict[str, list[tuple[Card, str | None]] | None] | None = None,
    ) -> None:
        self.reader = reader
        self.max_files = max_files
        self.fold_backslashes = fold_backslashes
        self._expansions = 0
        #: Each file's own cards, parsed once however often it is included.
        self._parsed = {} if parsed is None else parsed
        self._libraries: dict[str, list[Card] | None] = {}
        self.body: str | None = None  # the netlist's real path, once read
        #: Design files in read order, including wrappers with only .include cards.
        self.body_files: dict[str, None] = {}

    def include(self, path: str) -> list[Card] | None:
        """``path`` read as an include, or ``None`` when it was not read."""
        return self._read(path, library=False, active=frozenset())

    def library(
        self, path: str, active: frozenset[str] = frozenset()
    ) -> list[Card] | None:
        """The whole of library ``path``, read on its first use only."""
        real = os.path.realpath(path)
        if real not in self._libraries:
            self._libraries[real] = self._read(path, library=True, active=active)
        return self._libraries[real]

    def netlist(self, path: str) -> Iterator[Card]:
        """What including ``path`` puts in the deck: its cards outside section
        definitions, then the sections its own ``.lib`` cards name."""
        yield from self.body_cards(self.include(path) or [])

    def deck_reads(
        self, param_file: str | None, netlist_path: str | None
    ) -> tuple[list[Card] | None, list[Card] | None]:
        """Read what a generated deck ``.include``s, the parameter file then
        the netlist: ngspice reads every inline include before it expands any
        ``.lib`` card. ``None`` for a file that was not named or not read."""
        if netlist_path is not None:
            self.body = os.path.realpath(netlist_path)
        found: list[list[Card] | None] = [None, None]
        for index, path in enumerate((param_file, netlist_path)):
            if path is None:
                continue
            found[index] = self.include(path)
            self.reader.finish(path)
            if index == 0:
                self.reader.search.drop_empty_param_dirs()
        return found[0], found[1]

    def body_cards(self, cards: Iterable[Card]) -> Iterator[Card]:
        """:meth:`netlist` over cards already read."""
        references = []
        for card in _region(cards, None):
            if card.kind == "lib":
                references.append(card)
            else:
                yield card
        for card in references:
            yield from self._reference(card, None, frozenset(), 0)

    def in_place(self, cards: Iterable[Card]) -> Iterator[Card]:
        """The ``cards`` of an included file (:meth:`include`) in deck order:
        each of its ``.lib`` cards expanded where it sits."""
        for card in _region(cards, None):
            if card.kind == "lib":
                yield from self._reference(card, None, frozenset(), 0)
            else:
                yield card

    def section(
        self,
        path: str,
        section: str,
        active: frozenset[tuple[str, str]] = frozenset(),
        depth: int = 0,
    ) -> Iterator[Card]:
        """What the deck's ``.lib <path> <section>`` card puts in the deck."""
        real = os.path.realpath(path)
        key = (real, section.lower())
        if key in active:
            return
        cards = self.library(path) if depth <= MAX_DEPTH else None
        if cards is None:
            yield Card(real, [], 0, 0, "", "unresolved", path)
            return
        for card in _region(cards, section):
            if card.kind == "lib":
                yield from self._reference(card, real, active | {key}, depth + 1)
            else:
                yield card

    def _reference(
        self,
        card: Card,
        library: str | None,
        active: frozenset[tuple[str, str]],
        depth: int,
    ) -> Iterator[Card]:
        hit = self.reader.library(
            card.target, os.path.dirname(card.path), library=library
        )
        if hit is None or not os.path.isfile(hit):
            yield replace(card, kind="unresolved")
            return
        yield from self.section(hit, card.section, active, depth)

    def _parse(self, real: str) -> list[tuple[Card, str | None]] | None:
        """Each card of the file, with the target of an inline include."""
        if real not in self._parsed:
            if len(self._parsed) >= self.max_files:
                return None
            try:
                with open(real, encoding="utf-8", errors="surrogateescape") as handle:
                    text = handle.read()
            except OSError:
                self._parsed[real] = None
                return None
            self._parsed[real] = _cards_of(real, text, self.fold_backslashes)
        return self._parsed[real]

    def preload(self, path: str, text: str) -> None:
        """Take ``path``'s ``text`` from a caller that has read it already."""
        real = os.path.realpath(path)
        self._parsed[real] = _cards_of(real, text, self.fold_backslashes)

    def _read(
        self, path: str, *, library: bool, active: frozenset[str]
    ) -> list[Card] | None:
        real = os.path.realpath(path)
        if real in active:
            return []
        self._expansions += 1
        if len(active) > MAX_DEPTH or self._expansions > _MAX_EXPANSIONS:
            return None
        parsed = self._parse(real)
        if parsed is None:
            return None
        if real == self.body or self.body in active:
            self.body_files[real] = None
        directory = os.path.dirname(self.reader.open(path, library=library))
        cards: list[Card] = []
        for card, target in parsed:
            if target is None:
                cards.append(card)
                continue
            hit = self.reader.include(target, directory, body=real == self.body)
            child = None
            if hit is not None and os.path.isfile(hit):
                child = self._read(hit, library=False, active=active | {real})
                self.reader.finish(hit)
            if child is None:
                cards.append(replace(card, kind="unresolved", target=target))
            else:
                cards.extend(child)
        return cards


def _cards_of(
    real: str, text: str, fold_backslashes: bool
) -> list[tuple[Card, str | None]]:
    """Each card of the file, with the target of an inline include."""
    # Join within this file before folding '+' lines. Rewriters need the
    # original physical lines, so only readers of element values opt in.
    if fold_backslashes:
        text = join_backslashes(text)
    raw = text.split("\n")
    parsed: list[tuple[Card, str | None]] = []
    for first, last, code, _comment, _folded in logical_lines_with_comments(text):
        include = _NETLIST_INCLUDE_RE.match(code) or _variable_include(raw[first])
        target = None if include is None else _split_include_target(include)[1]
        card = _card(real, raw, first, last, code)
        if target is None and _INCLUDE_LIKE_RE.match(code):
            # ngspice reads `.incl x` too: a form klt does not follow.
            card = replace(card, kind="unresolved", target=code.strip())
        parsed.append((card, target))
    return parsed


def _variable_include(line: str) -> re.Match[str] | None:
    """An include card whose ``$VAR`` operand reads as a comment."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None or not _VARIABLE_RE.match(_split_include_target(match)[1]):
        return None
    return match


def _card(path: str, raw: list[str], first: int, last: int, code: str) -> Card:
    variable = _VARIABLE_LIB_RE.match(raw[first])
    if variable:
        section = spice_lib_section(variable.group(2))
        return Card(path, raw, first, last, code, "lib", variable.group(1), section)
    if _LIB_DIRECTIVE.match(code):
        # A library's comment rule: `//` ends the card's words.
        tokens = spice_lib_tokens(raw, first, library=True)
        if len(tokens) > 2:
            return Card(path, raw, first, last, code, "unresolved", code.strip())
        if len(tokens) == 2:
            target = tokens[0][1].group().strip("'\"")
            section = spice_lib_section(tokens[1][1].group())
            return Card(path, raw, first, last, code, "lib", target, section)
        if len(tokens) == 1:
            section = spice_lib_section(tokens[0][1].group())
            return Card(path, raw, first, last, code, "section", section=section)
    elif _LIB_LIKE_RE.match(code):
        return Card(path, raw, first, last, code, "unresolved", code.strip())
    return Card(path, raw, first, last, code)


def _region(cards: Iterable[Card], section: str | None) -> Iterator[Card]:
    """The cards a ``.lib <section>`` card (or, ``None``, a plain include)
    pulls in. A ``section`` opener met inside an open section is yielded: a
    reader that takes values refuses it as ambiguous (issue #7671)."""
    stack: list[bool] = []
    wanted = None if section is None else section.lower()
    for card in cards:
        if card.code.strip().lower().startswith(".endl"):
            if stack:
                stack.pop()
            continue
        active = all(stack) if stack else wanted is None
        if card.kind == "section":
            if stack and active:
                yield card
            stack.append(card.section.lower() == wanted)
        elif active:
            yield card
