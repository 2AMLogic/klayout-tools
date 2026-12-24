"""Refuse a staged netlist whose libraries the corner deck reads differently
(issue #10642).

The corner deck puts the model ``.lib`` cards before the netlist's
``.include``, and ngspice expands ``.lib`` cards in deck order. Every directory
a corner's model sections read is therefore searched before a netlist library
resolves its own relative targets. The stager resolved those targets without
the models, possibly in an earlier capture.

:func:`refuse_shadowed_libraries` reads the netlist's libraries both ways, once
per distinct set of model cards, and compares the lines the selected sections
load. A copy that changes none of them is not a conflict.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ._spice_text import spice_directive_text, spice_lib_tokens
from .sim_include_search import _UnsupportedDirectory
from .sim_netlist_includes import (
    _NETLIST_INCLUDE_RE,
    IncludeSearchPath,
    _split_include_target,
)
from .sim_staging_directives import IncludeStagingError, ModelStagingError

if TYPE_CHECKING:
    from .sim_staging import StagedNetlist, _ModelRoot

_DIRECTIVE_RE = re.compile(r"\s*\.(?:inc(?:lude)?|lib|endl)(?:\s|$)", re.IGNORECASE)

_INCLUDE = "include"
_LIBRARY = "library"
_SECTION = "section"
_END_SECTION = "end of section"
_TEXT = "text"

#: Closes the reference opened by the matching :class:`_Reference` token.
_END = object()


@dataclass(frozen=True)
class _Card:
    """One directive that moves the read, or the plain lines between two."""

    kind: str
    value: str = ""  # the target, or the section name
    section: str = ""  # the section a library card selects
    lines: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Reference:
    """A directive as expanded: equal for the same card, whatever it found."""

    card: _Card
    found: str | None = field(compare=False)


@dataclass(frozen=True)
class _Visit:
    """One expansion of a file: the section open where it is included, and the
    section in use (``None``: the whole file)."""

    path: str
    scope: str | None = None
    selected: str | None = None


def _directive(lines: Sequence[str], index: int) -> _Card | None:
    line = lines[index]
    keyword = line.split()[0].lower()
    if keyword == ".endl":
        return _Card(_END_SECTION)
    if keyword != ".lib":
        match = _NETLIST_INCLUDE_RE.match(spice_directive_text(line))
        return _Card(_INCLUDE, _split_include_target(match)[1]) if match else None
    tokens = [token.group().strip("\"'") for _, token in spice_lib_tokens(lines, index)]
    if len(tokens) == 1:
        return _Card(_SECTION, tokens[0].lower())
    if len(tokens) == 2:
        return _Card(_LIBRARY, tokens[0], tokens[1].lower())
    return None


def _cards(text: str) -> list[_Card]:
    """``text`` as cards. Blank and ``*`` comment lines load nothing; ``*#``
    is a command ngspice runs."""
    cards: list[_Card] = []
    plain: list[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        card = _directive(lines, index) if _DIRECTIVE_RE.match(line) else None
        if card is not None:
            cards += [_Card(_TEXT, lines=tuple(plain)), card]
            plain = []
        elif (start := line.lstrip()) and (start[0] != "*" or start[1:2] == "#"):
            plain.append(line.rstrip())
    return [*cards, _Card(_TEXT, lines=tuple(plain))]


class _Sources:
    """File contents as cards. A captured file keeps the bytes it ships."""

    def __init__(self, netlist: StagedNetlist) -> None:
        self.cards: dict[str, list[_Card]] = {}
        self.captured = {
            os.path.abspath(item.source_path): item.source_bytes
            for item in netlist.files
            if item.source_path is not None and item.source_bytes is not None
        }

    def read(self, path: str) -> list[_Card]:
        if path not in self.cards:
            raw = self.captured.get(path)
            if raw is None:
                try:
                    with open(path, "rb") as handle:
                        raw = handle.read()
                except OSError as exc:
                    raise IncludeStagingError(f"cannot read '{path}': {exc}") from exc
            self.cards[path] = _cards(raw.decode("utf-8", errors="surrogateescape"))
        return self.cards[path]


class _Deck:
    """One read of a deck: every file's includes as the file is read, then the
    library cards in deck order."""

    def __init__(self, sources: _Sources, owned: Sequence[str] = ()) -> None:
        self.sources = sources
        self.owned = tuple(owned)  # roots the executing host resolves
        self.search = IncludeSearchPath()
        self.found: dict[tuple[str, str], str | None] = {}
        self.real_libraries = False

    def resolve(self, target: str, origin: str) -> str | None:
        """The file ``target`` names; ``None`` when there is none here, or the
        executing host resolves it."""
        from .sim_staging import _is_under

        key = (origin, target)
        if key not in self.found:
            try:
                path = self.search.resolve(os.path.expandvars(target), origin)
            except _UnsupportedDirectory as exc:
                raise ModelStagingError(
                    "models: cannot reproduce ngspice's sourcepath search through "
                    f"directory {str(exc)!r}, so klt cannot tell which file the "
                    f"deck loads for {target!r} in '{origin}'. Rename the directory"
                ) from exc
            missing = not os.path.isfile(path)
            owned = any(_is_under(path, root) for root in self.owned)
            self.found[key] = None if missing or owned else path
        return self.found[key]

    def read(self, path: str) -> None:
        """Read a file and its inline includes, depth-first."""
        active = {path}
        stack = [(path, self._includes(path))]
        while stack:
            child = next(stack[-1][1], None)
            if child is None:
                active.discard(stack.pop()[0])
            elif child not in active:
                active.add(child)
                stack.append((child, self._includes(child)))

    def _includes(self, path: str) -> Iterator[str]:
        self.search.visit(path)
        for card in self.sources.read(path):
            if card.kind == _INCLUDE:
                found = self.resolve(card.value, path)
                if found is not None:
                    yield found

    def expand(self, visit: _Visit) -> Iterator[object]:
        """Every line and reference ``visit`` contributes, reading each library
        as its card is met. The explicit stack supports deep closures."""
        active = {visit}
        stack = [(visit, self._tokens(visit))]
        while stack:
            token = next(stack[-1][1], None)
            if token is None:
                active.discard(stack.pop()[0])
            elif not isinstance(token, _Visit):
                yield token
            elif token not in active:
                active.add(token)
                stack.append((token, self._tokens(token)))

    def _tokens(self, visit: _Visit) -> Iterator[object]:
        scope, selected = visit.scope, visit.selected
        for card in self.sources.read(visit.path):
            used = selected is None or scope == selected
            if card.kind in (_SECTION, _END_SECTION):
                scope = card.value or None
            elif card.kind == _TEXT:
                yield from card.lines if used else ()
            elif used or (card.kind == _INCLUDE and scope is None):
                # Outside every section, a file can still define the one in use.
                found = self.resolve(card.value, visit.path)
                yield _Reference(card, found)
                if found is not None:
                    yield self._enter(card, found, scope, selected)
                yield _END

    def _enter(
        self, card: _Card, found: str, scope: str | None, selected: str | None
    ) -> _Visit:
        if card.kind == _INCLUDE:
            return _Visit(found, scope, selected)
        if self.real_libraries:
            found = os.path.realpath(found)
        self.read(found)
        return _Visit(found, None, card.section)

    def expand_models(self, path: str, section: str | None) -> None:
        """Read what a model card reads. ngspice searches from the real path
        of a library; the netlist's own are staged from the path as named."""
        path = os.path.realpath(path)
        self.read(path)
        self.real_libraries = True
        for _ in self.expand(_Visit(path, None, section)):
            pass
        self.real_libraries = False


_Conflict = tuple[_Reference, _Reference]  # as the deck finds it, as shipped


def _first_difference(
    deck: Iterator[object], job: Iterator[object]
) -> tuple[_Conflict, _Conflict] | None:
    """The innermost reference around the first line that differs, and the
    first reference of the read that found another file, which led there."""
    around: list[_Conflict] = []
    first: _Conflict | None = None
    for shipped in job:
        loaded = next(deck, None)
        if loaded != shipped:
            for pair in reversed(around):
                if first and pair[0].found and pair[0].found != pair[1].found:
                    return pair, first
            return (first, first) if first else None
        if shipped is _END:
            around.pop()
        elif isinstance(loaded, _Reference) and isinstance(shipped, _Reference):
            if shipped.found is None:
                # The executing host's own file, or a captured one gone since.
                _skip_reference(deck)
                next(job)
                continue
            around.append((loaded, shipped))
            if first is None and loaded.found != shipped.found:
                first = around[-1]
    return None


def _skip_reference(tokens: Iterator[object]) -> None:
    depth = 1
    for token in tokens:
        depth += isinstance(token, _Reference) - (token is _END)
        if not depth:
            return


_ModelCard = tuple[str, str, str]  # (request field, library path, section)


def _model_cards(
    request: dict[str, Any], libraries: dict[str, tuple[str, str]]
) -> list[tuple[_ModelCard, ...]]:
    """The distinct sets of model cards the request's corners put in a deck
    (``sim_param_file.corner_lib_lines``). ``libraries`` maps each declared
    reference to its request field and local path."""
    from .sim_corners import _corner_points_from_wire, expand_corners

    explicit = request.get("_explicit_points")
    points = (
        expand_corners(request.get("corners") or {}, request.get("exclude") or [])
        if explicit is None
        else _corner_points_from_wire(explicit)
    )
    models_lib = (request.get("models") or {}).get("lib")
    decks: dict[tuple[_ModelCard, ...], None] = {}
    for point in points:
        sections = point.process_sections
        if sections is None:
            sections = [] if point.process is None else [point.process]
        refs = [
            models_lib
            if point.process_sections is None
            else point.section_lib(index, models_lib)
            for index in range(len(sections))
        ]
        decks[
            tuple(
                (*libraries[ref], section.lower())
                for ref, section in zip(refs, sections, strict=True)
                if ref in libraries
            )
        ] = None
    return list(decks)


def refuse_shadowed_libraries(
    netlist: StagedNetlist,
    request: dict[str, Any],
    roots: Sequence[_ModelRoot],
    forwarded: Sequence[str],
) -> None:
    """Refuse ``netlist`` when a corner's deck would load other lines for its
    libraries than the staged job, naming the target and both files. ``roots``
    are the declared model inputs, ``forwarded`` the PDK roots the executing
    host resolves; it also resolves this host's own ``$PDK_ROOT``."""
    from .sim_staging import client_pdk_root

    source = netlist.netlist.source_path
    if source is None:
        return
    body = os.path.abspath(source)
    sources = _Sources(netlist)
    client = client_pdk_root()
    job = _Deck(sources, (*forwarded, client) if client else forwarded)
    job.read(body)
    if not any(
        card.kind == _LIBRARY for cards in sources.cards.values() for card in cards
    ):
        return
    libraries = {r.ref: (r.field, r.path) for r in roots if r.kind == "library"}
    body_dirs, body_found = list(job.search.dirs), dict(job.found)
    param_file = libraries.get((request.get("models") or {}).get("param_file") or "")
    for cards in _model_cards(request, libraries):
        deck = _Deck(sources)
        fields: dict[str, str] = {}
        if param_file is not None:
            deck.read(param_file[1])
            deck.search.drop_unsplittable()
            fields = dict.fromkeys(deck.search.dirs, param_file[0])
        # The body's own includes are staged as the body finds them.
        deck.found.update(body_found)
        deck.search.dirs += [d for d in body_dirs if d not in deck.search.dirs]
        if param_file is not None:
            cards = ((*param_file, ""), *cards)
        for name, path, section in cards:
            deck.expand_models(path, section or None)
            for directory in deck.search.dirs:
                fields.setdefault(directory, name)
            if param_file is not None and path == param_file[1]:
                deck.search.drop_unsplittable(keep=body_dirs)
        difference = _first_difference(
            deck.expand(_Visit(body)), job.expand(_Visit(body))
        )
        if difference is not None:
            _refuse(*difference, deck.search.dirs, fields)


def _refuse(
    conflict: _Conflict,
    first: _Conflict,
    directories: Sequence[str],
    fields: dict[str, str],
) -> None:
    origin = first[0]
    name = next(
        (
            fields[directory]
            for directory in directories
            if directory in fields
            and os.path.abspath(os.path.join(directory, origin.card.value))
            == origin.found
        ),
        "models",
    )
    loaded, staged = conflict
    raise ModelStagingError(
        f"{name}: the netlist library's relative target {loaded.card.value!r} is "
        "ambiguous. ngspice expands the corner's model library before the "
        f"netlist's `.lib` cards, so the deck would load '{loaded.found}' instead "
        f"of '{staged.found}', and the two do not load the same lines. Rename one "
        "of the two files, or name the intended one by absolute path"
    )
