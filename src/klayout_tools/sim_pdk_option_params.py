"""Which names the decks composed around a netlist declare as parameters
(issue #10314).

The deck half of :mod:`klayout_tools.sim_pdk_option_check`. A passive card's
bare identifier is a value, not a model, when the deck it runs in declares it.
Each distinct corner deck is read in ngspice's order: the parameter file and
its inline includes, then the netlist, then each ``.lib`` section. A relative
target is resolved through the directories opened so far
(:class:`~klayout_tools.sim_include_search.IncludeSearchPath`), so the file
read here is the file the engine reads, not merely one beside the card. A deck
that cannot be followed to its end settles nothing.
"""

from __future__ import annotations

import os
from collections.abc import Container, Sequence
from typing import Any

from ._spice_tokens import split_spice_tokens
from .sim_include_search import IncludeSearchPath
from .sim_mismatch_declarations import library_sections, logical_lines_with_comments
from .sim_pdk_option_netlist import declared_names

#: Bounds on one corner deck's walk; reaching either leaves it unread.
_MAX_FILES = 512
_MAX_DEPTH = 32

#: A ``.lib <file> <section>`` card: ``(carrier, line, target, section)``.
_LibCard = tuple[str, int, str, str]
#: A file's logical lines: ``(first physical line, card)`` each.
_Cards = list[tuple[int, str]]


class _Stopped(Exception):
    """The deck cannot be followed to its end."""


class EveryName:
    """Contains every name: with no deck read to its end, any identifier may
    be a parameter."""

    def __contains__(self, name: object) -> bool:
        return True


def composed_params(
    netlist_path: str, points: Sequence[Any], models_lib: str | None
) -> Container[str]:
    """The lower-cased names that may not be read as models: the top-level
    parameters that *every* deck of ``points`` read to its end declares. A name
    one such deck leaves undeclared names a model in that corner. A
    ``.csparam`` is a control-language constant, which no card reads, and a
    subcircuit's own parameters are not visible to the netlist."""
    contexts = dict.fromkeys(
        (point.param_file, tuple(library_sections([point], models_lib, lambda r: r)))
        for point in points
    )
    common: set[str] | None = None
    #: A library is large and every corner reads it, so it is parsed once.
    parsed: dict[str, _Cards] = {}
    for param_file, sections in contexts:
        try:
            names = _Deck(parsed).read(netlist_path, param_file, sections)
        except (_Stopped, OSError):
            continue
        common = names if common is None else common & names
    if common is not None:
        return common
    return EveryName() if contexts else set()


class _Deck:
    """One corner deck's walk."""

    def __init__(self, parsed: dict[str, _Cards]) -> None:
        self.parsed = parsed
        self.search = IncludeSearchPath(_Stopped)
        self.names: set[str] = set()
        self.subckts = 0
        self.files = 0
        #: The file each card named when first read; ngspice reads a file once.
        self.hits: dict[tuple[str, int], str] = {}
        #: ``(library, section)`` already expanded.
        self.expanded: set[tuple[str, str]] = set()

    def read(
        self,
        netlist_path: str,
        param_file: str | None,
        sections: Sequence[tuple[str, str]],
    ) -> set[str]:
        """The names the deck declares; raises when it cannot all be read."""
        cards: list[_LibCard] = []
        if param_file:
            self.search.visit(param_file)
            cards = self._file(param_file, None, active=True, depth=0)
            self.search.finish_include(param_file)
            self.search.drop_empty_param_dirs()
        # The netlist is an inline include, so it is opened ahead of any
        # library. Its own includes are not followed: beside one, no bare
        # identifier is taken for a model anyway.
        self.search.visit(netlist_path)
        self.search.finish_include(netlist_path)
        # The parameter file's own `.lib` cards have no enclosing library.
        self._expand(cards, None, depth=0)
        for path, section in sections:
            self._library(path, section.lower(), depth=0)
        return self.names

    def _library(self, path: str, section: str, depth: int) -> None:
        real = os.path.realpath(path)
        if (real, section) not in self.expanded:
            self.expanded.add((real, section))
            self.search.visit(real)
            cards = self._file(real, section, active=False, depth=depth)
            self._expand(cards, real, depth=depth)

    def _expand(self, cards: list[_LibCard], library: str | None, depth: int) -> None:
        for carrier, line, target, section in cards:
            self.search.library = library
            hit = self._resolve(
                carrier, line, target, library or carrier, include=False
            )
            self._library(hit, section, depth + 1)

    def _resolve(
        self,
        carrier: str,
        line: int,
        target: str,
        origin: str,
        *,
        include: bool,
    ) -> str:
        """The file the card at ``line`` of ``carrier`` names, spelled as
        ngspice opens it."""
        key = (os.path.realpath(carrier), line)
        if key not in self.hits:
            cleaned = os.path.expandvars(target.strip("\"'"))
            if not cleaned or "$" in cleaned:
                raise _Stopped
            with self.search.card(origin, line + 1, include=include):
                self.search.resolve(cleaned, origin)
            self.hits[key] = self.search.written
        return self.hits[key]

    def _file(
        self, path: str, section: str | None, *, active: bool, depth: int
    ) -> list[_LibCard]:
        """Read ``path`` with its inline includes, collecting the ``.param``
        names of the regions the ``section`` selection pulls in (``active``:
        whether ``path`` itself was pulled in), and return the ``.lib`` cards
        met there. Every include is followed, in a selected section or not,
        since each adds its directory to the search."""
        lines = self._lines(path, depth)
        cards: list[_LibCard] = []
        #: One entry per open section definition: whether it is the selected one.
        defining: list[bool] = []
        for first, card in lines:
            head = card.split(None, 1)[0].lower() if card else ""
            here = all(defining) if defining else active
            if head in (".include", ".inc"):
                cards += self._include(path, first, card, section, here, depth)
            elif head == ".lib":
                tokens = split_spice_tokens(card)
                if len(tokens) < 3:
                    defining.append(tokens[-1].lower() == section)
                elif here:
                    cards.append((path, first, tokens[1], tokens[2].lower()))
            elif head == ".endl":
                if not defining:
                    raise _Stopped
                defining.pop()
            elif here:
                self._declare(head, card)
        if defining:
            raise _Stopped
        return cards

    def _lines(self, path: str, depth: int) -> _Cards:
        """The cards of ``path``, counted against the walk's bounds."""
        self.files += 1
        if depth > _MAX_DEPTH or self.files > _MAX_FILES:
            raise _Stopped
        real = os.path.realpath(path)
        if real not in self.parsed:
            with open(real, encoding="utf-8", errors="surrogateescape") as handle:
                text = handle.read()
            self.parsed[real] = [
                (first, joined.strip())
                for first, _, joined, *_rest in logical_lines_with_comments(text)
            ]
        return self.parsed[real]

    def _include(
        self,
        carrier: str,
        line: int,
        card: str,
        section: str | None,
        active: bool,
        depth: int,
    ) -> list[_LibCard]:
        """Read what one inline include names, returning its ``.lib`` cards."""
        target = [*split_spice_tokens(card), ""][1]
        child = self._resolve(carrier, line, target, carrier, include=True)
        self.search.visit(child)
        cards = self._file(child, section, active=active, depth=depth + 1)
        self.search.finish_include(child)
        return cards

    def _declare(self, head: str, card: str) -> None:
        if head in (".subckt", ".ends"):
            self.subckts += 1 if head == ".subckt" else -1
        elif head == ".param" and self.subckts == 0:
            self.names.update(declared_names(card))
