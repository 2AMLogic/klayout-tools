"""Which of several same-named ``.subckt`` definitions ngspice uses (#10626).

ngspice keeps the **first** definition of a name in its expanded text, where a
``.lib <file> <section>`` card stands for that section's lines. A netlist
library ahead of a definition therefore wins over it, with nothing in klt's
report to show for it. :func:`read_definitions` lists the definitions in that
order and :func:`shadowing` finds the one that wins.

Measured on ngspice-47: only the selected section counts, nested ``.lib`` cards
and a library's own ``.include`` count where they stand, quotes around a section
name and words after it are ignored, a name may follow on a ``+`` line, and a
``.subckt`` inside another one is local to it. The files are found by
:class:`~klayout_tools.sim_netlist_includes._ClosureWalk`; a card it does not
resolve but ngspice may load is an :class:`Unread`, never skipped.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass

from ._spice_text import spice_directive_text, spice_lib_section, spice_lib_tokens
from .sim_netlist_includes import (
    _NETLIST_INCLUDE_RE,
    _ClosureWalk,
    _expand_include_line,
    _read,
    _split_include_target,
)
from .sim_staging_directives import _continuation, _unquote


@dataclass(frozen=True, eq=False)
class Definition:
    """One ``.subckt``, compared by identity: a name can occur repeatedly."""

    name: str  # lower case
    path: str
    line: int
    section: str | None  # the ``.lib`` section it was read from
    scope: tuple[Definition, ...]  # the definitions it is nested in


@dataclass(frozen=True)
class Unread:
    """A file reference whose content this host could not read."""

    target: str
    reason: str
    scope: tuple[Definition, ...]


Card = Definition | Unread
_Step = tuple[str, str | None]  # (real path, selected section)


def read_definitions(netlist_path: str, pdk_root: str | None = None) -> list[Card]:
    """Every definition and unread reference of ``netlist_path``, in the order
    ngspice meets them. ``pdk_root`` replaces ``$PDK_ROOT`` in the netlist's
    own includes, as it does when a corner runs."""
    netlist_path = os.path.abspath(netlist_path)
    text = "\n".join(
        _expand_include_line(line, number, netlist_path, pdk_root)[0] or line
        for number, line in enumerate(_read(netlist_path).split("\n"), 1)
    )
    walk = _ClosureWalk(netlist_path)
    walk.resolve_libs(walk.read(netlist_path, text, strict=False), strict=False)
    return _Reader(walk).read(os.path.realpath(netlist_path))


def shadowing(cards: list[Card], used: Definition) -> Definition | None:
    """The definition ngspice uses in place of ``used``, or of one that
    ``used`` is nested in; ``None`` when ``used`` is in effect."""
    for target in (*used.scope, used):
        first = next(
            card
            for card in cards
            if isinstance(card, Definition)
            and card.name == target.name
            and card.scope == target.scope
        )
        if first is not target:
            return first
    return None


def unread_before(cards: list[Card], used: Definition) -> list[dict[str, str]]:
    """The unread references that could hold an earlier definition."""
    return [
        {"target": card.target, "reason": card.reason}
        for card in cards[: cards.index(used)]
        if isinstance(card, Unread) and card.scope == used.scope[: len(card.scope)]
    ]


#: ngspice takes any word that begins with one of these for that directive, so
#: ``.library`` reads a library and ``.incl`` a file.
_DIRECTIVES = (".lib", ".endl", ".inc", ".subckt", ".ends")


def _directives(lines: list[str], selected: str | None) -> Iterator[tuple[int, str]]:
    """``(line index, directive)`` within the ``selected`` library section, or
    in the whole file when none is selected."""
    section: str | None = None
    for index, line in enumerate(lines):
        word = line.removeprefix("\ufeff").lstrip().lower()  # a BOM hides nothing
        directive = next((d for d in _DIRECTIVES if word.startswith(d)), None)
        if directive is None:
            continue
        if selected is not None and directive == ".endl":
            section = None
        elif selected is not None and directive == ".lib":
            tokens = spice_lib_tokens(lines, index)
            if len(tokens) == 1:
                section = spice_lib_section(tokens[0][1].group())
        if section == selected:
            yield index, directive


class _Reader:
    def __init__(self, walk: _ClosureWalk) -> None:
        self.sources = walk.sources
        self.hits = {
            (key, ref.card_index): os.path.realpath(ref.hit)
            for key, source in walk.sources.items()
            for ref in source.refs
        }
        self.cards: list[Card] = []
        self.scope: tuple[Definition, ...] = ()

    def read(self, top: str) -> list[Card]:
        """Expand depth-first with an explicit stack, each file once per scope."""
        first: _Step = (top, None)
        stack = [(first, self._scan(*first))]
        seen: set[tuple[_Step, tuple[Definition, ...]]] = set()
        while stack:
            step = next(stack[-1][1], None)
            if step is None:
                stack.pop()
            elif (step, self.scope) not in seen and all(
                step != active for active, _ in stack
            ):
                seen.add((step, self.scope))
                stack.append((step, self._scan(*step)))
        return self.cards

    def _scan(self, key: str, selected: str | None) -> Iterator[_Step]:
        """Record one file's definitions and yield the files it reads. Only
        the ``selected`` section of a library counts; an include counts whole."""
        source = self.sources[key]
        for index, directive in _directives(source.lines, selected):
            if directive == ".lib":
                tokens = [t.group() for _, t in spice_lib_tokens(source.lines, index)]
                if len(tokens) >= 2:  # the walk resolves exactly two
                    section = spice_lib_section(tokens[1])
                    yield from self._follow(key, index, tokens[0], section)
            elif directive == ".inc":
                match = _NETLIST_INCLUDE_RE.match(source.lines[index])
                if match is not None:
                    target = _split_include_target(match)[1]
                    yield from self._follow(key, index, target, None)
                else:  # ``.incl x``: klt cannot tell the file, so give its text
                    for argument in source.lines[index].split(None, 1)[1:]:
                        self._unread(argument.strip(), "unresolved")
            elif directive == ".subckt":
                self._open(source.path, source.lines, index, selected)
            elif directive == ".ends":
                self.scope = self.scope[:-1]

    def _follow(
        self, key: str, index: int, target: str, section: str | None
    ) -> Iterator[_Step]:
        hit = self.hits.get((key, index))
        if hit in self.sources:
            yield hit, section
            return
        target = _unquote(target)
        reason = "unreadable" if hit else "env_var" if "$" in target else "unresolved"
        self._unread(target, reason)

    def _unread(self, target: str, reason: str) -> None:
        self.cards.append(Unread(target, reason, self.scope))

    def _open(
        self, path: str, lines: list[str], index: int, section: str | None
    ) -> None:
        card = lines[index].removeprefix("\ufeff")
        words = spice_directive_text(card).split()[1:]
        words = words or (_continuation(lines, index + 1) or "").split()
        name = words[0].lower() if words else ""
        found = Definition(name, path, index + 1, section, self.scope)
        self.cards.append(found)
        self.scope = (*self.scope, found)
