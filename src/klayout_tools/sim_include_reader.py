"""Netlist closure reads for the scans that neither stage nor relocate (issue #10657).

:class:`klayout_tools.sim_include_search.IncludeSearchPath` is ngspice's rule
for a relative ``.include``/``.lib`` card, and it is stateful: a directory
joins the search when ngspice reads a file in it, in read order. A reader so
has to register every file it reads, and read them in ngspice's order, not
only ask for one path. The stagers do that themselves
(:mod:`klayout_tools.sim_staging`, :mod:`klayout_tools.sim_netlist_includes`,
:mod:`klayout_tools.sim_decks_closure`); this module is the walk the other
readers share, so each of them reads the file ngspice loads, or treats the
include as unresolved:

- :class:`ClosureReader` resolves one card at a time, for a reader that keeps
  its own walk (a lint, a library section scan).
- :func:`deck_search` is the search when the deck's ``.lib`` cards expand,
  for a reader that starts at a model library and never sees the netlist.
- :func:`closure_files` is every file of a netlist's closure, in read order.

An advisory reader treats an include it cannot resolve as unresolved and
never fails the run; one that takes values from a file is built ``strict``
and gets its own ``error`` for a search this host cannot reproduce, as the
stagers do.
"""

from __future__ import annotations

import functools
import os
import re
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from ._spice_text import spice_lib_tokens
from .sim_include_env import engine_env, expand_leading_variable
from .sim_include_search import IncludeSearchPath, UnsearchedLibrary
from .sim_netlist_includes import (
    _LIB_DIRECTIVE,
    _NETLIST_INCLUDE_RE,
    IncludeRelocationError,
    _ClosureWalk,
    _LibraryReference,
    _read,
    _Source,
)

#: A file in a directory known only by its name: ``IncludeSearchPath`` takes a
#: directory from the file it opened, and only the directory is known here.
_ANY_FILE = "netlist.cir"

#: ``PDK_ROOT`` as the run's corner processes see it (``models.pdk_root``).
_PDK_ROOT: ContextVar[str | None] = ContextVar("klt_deck_pdk_root", default=None)
_ANYWHERE_VAR_RE = re.compile(r"\$(\w+)|\$\{(\w+)\}")


def scoped_deck_env(func: Callable[..., Any]) -> Callable[..., Any]:
    """Undo, on return, the :func:`set_deck_pdk_root` calls made by ``func``."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        token = _PDK_ROOT.set(_PDK_ROOT.get())
        try:
            return func(*args, **kwargs)
        finally:
            _PDK_ROOT.reset(token)

    return wrapper


def set_deck_pdk_root(root: str | None) -> None:
    """Readers expand ``$PDK_ROOT`` as the engine will: from the request's root."""
    _PDK_ROOT.set(root)


def deck_env() -> Mapping[str, str]:
    return engine_env(_PDK_ROOT.get())


def _expand_anywhere(target: str, env: Mapping[str, str]) -> str:
    """What ``klt sim`` does to the netlist body's own includes: every set
    variable expands, wherever it stands; an unset one stays."""
    return _ANYWHERE_VAR_RE.sub(
        lambda m: env.get(m.group(1) or m.group(2), m.group(0)), target
    )


class ClosureReader:
    """Registers what it reads on one :class:`IncludeSearchPath`.

    A card is resolved from the directory of the file that carries it, as
    ngspice spells that: an include's as written, a library's real path. With
    ``expand_variables`` a ``$VAR`` is expanded from :func:`deck_env` by the
    carrying file's rule: anywhere in a card of the netlist body, which ``klt
    sim`` expands itself, and only at the start elsewhere, as ngspice does.
    Otherwise such a target is the engine's to resolve, and is ``None`` here.
    """

    def __init__(
        self,
        error: type[Exception] = ValueError,
        *,
        skip: Callable[[str], bool] | None = None,
        strict: bool = False,
        expand_variables: bool = False,
        search: IncludeSearchPath | None = None,
    ) -> None:
        self.search = search if search is not None else IncludeSearchPath(error, skip)
        self.strict = strict
        self.expand_variables = expand_variables

    def open(self, path: str, *, library: bool = False) -> str:
        """ngspice opens ``path``: its directory joins the search. Returns
        the path it opened the file by -- a library's real path, an include's
        written one -- whose directory the file's own cards resolve from."""
        origin = os.path.realpath(path) if library else path
        self.search.visit(origin)
        return origin

    def enter(self, directory: str) -> None:
        """ngspice opens a file in ``directory``, of which only the name is
        known here."""
        self.search.visit(os.path.join(directory, _ANY_FILE))

    def include(
        self, target: str, directory: str, number: int = 0, *, body: bool = False
    ) -> str | None:
        """The file an inline ``.include`` card of a file in ``directory``
        (line ``number``) names, or ``None`` when the engine resolves it or
        no file is found. ``directory`` is as ngspice spells it; ``body``
        marks a card of the netlist itself."""
        return self._resolve(
            target, directory, number, include=True, library=None, body=body
        )

    def library(
        self, target: str, directory: str, number: int = 0, *, library: str | None
    ) -> str | None:
        """The file a ``.lib <file> <section>`` card of a file in
        ``directory`` (line ``number``) names; ``library`` is the library
        being expanded, whose directory is the card's fallback (``None`` for
        the netlist's own card)."""
        return self._resolve(target, directory, number, include=False, library=library)

    def finish(self, path: str) -> None:
        """``path``, an include, was the file read last."""
        self.search.finish_include(path)

    def _resolve(
        self,
        target: str,
        directory: str,
        number: int,
        *,
        include: bool,
        library: str | None,
        body: bool = False,
    ) -> str | None:
        target = target.strip().strip("'\"")
        if self.expand_variables:
            expand = _expand_anywhere if body else expand_leading_variable
            target = expand(target, deck_env())
        if not target or "$" in target:
            return None
        self.search.library = library
        origin = os.path.join(directory, _ANY_FILE)
        directive = "`.include`" if include else "`.lib`"
        where = f"{directive} {target!r} in '{directory}'"
        try:
            with self.search.card(
                origin,
                number,
                include=include,
                strict=self.strict,
                context=f"{where} line {number}" if number else where,
            ):
                self.search.resolve(target, origin)
        except UnsearchedLibrary:
            return None  # ngspice does not find it either: the engine reports it
        return self.search.written


@dataclass(frozen=True)
class ClosureFile:
    """One file of a netlist's closure as ngspice reads it."""

    path: str
    text: str
    #: Every card that includes it sits in a ``.subckt`` body, so what it
    #: declares is local to a subcircuit.
    local: bool = False


@dataclass(frozen=True)
class Closure:
    """A netlist's closure: the netlist first, then each file once by real
    path, in read order. ``complete`` is ``False`` when a card names a file
    this host could not read (an unset variable, the executing host's, a
    missing one), a repeated file read its own includes differently, or the
    file bound was passed: an inconclusive read never proves a card absent."""

    files: list[ClosureFile]
    complete: bool
    search: IncludeSearchPath | None = None  # as it stands after every read


class _DeckWalk(_ClosureWalk):
    """A walk that expands the netlist body's variables as the run will."""

    def _expand_target(self, source: _Source, target: str) -> str:
        if source.path == self.netlist_path:
            return _expand_anywhere(target, self.env)
        return super()._expand_target(source, target)


def _section_cards(
    walk: _ClosureWalk, sections: Sequence[tuple[str, str]]
) -> list[_LibraryReference]:
    """The generated deck's own ``.lib <path> <section>`` cards, as references."""
    references = []
    for path, section in sections:
        card = f".lib {path} {section}"
        source = _Source(walk.netlist_path, [card], [], walk.netlist_path, False)
        span = (5, 5 + len(path))
        references.append(
            _LibraryReference(source, 0, 0, span, section.lower(), None, None)
        )
    return references


def closure_files(
    netlist_path: str,
    *,
    text: str | None = None,
    skip: Callable[[str], bool] | None = None,
    env: Mapping[str, str] | None = None,
    max_files: int | None = None,
    leading: Sequence[str] = (),
    sections: Sequence[tuple[str, str]] = (),
    whole_deck: bool = False,
) -> Closure:
    """Read ``netlist_path`` -- ``text`` when the caller has it, so each file
    is read once -- and every file its cards reach, each once, in ngspice's
    read order: the inline includes as their cards are met, then the
    ``.lib <file> <section>`` cards, each library whole whatever section a
    deck selects. An unreadable target is left out and makes the read
    incomplete.

    ``leading`` (``models.param_file``) and ``sections`` (the deck's own
    ``(library, section)`` cards) are what the deck reads besides: they are
    searched first, in deck order. The section libraries are read only when a
    later ``.lib`` card could be affected, and are not returned; with
    ``whole_deck`` they are always read and returned, and ``complete`` covers
    every card the deck follows."""
    complete = True
    opened = 1  # the netlist
    bound = max_files

    def read(path: str) -> str:
        # The walk skips what this raises for, so note the gap here.
        nonlocal complete, opened
        try:
            if bound is not None and opened >= bound:
                raise OSError(f"file bound {bound} passed at {path}")
            opened += 1
            return _read(path)
        except OSError:
            complete = False
            raise

    walk = _DeckWalk(
        netlist_path,
        skip=skip,
        env=deck_env() if env is None else env,
        read_file=read,
    )
    deck_only: dict[str, Any] = {}
    first = [path for path in leading if os.path.isfile(path)]
    try:
        libraries = []
        for path in first:
            libraries += walk.read(path, _read(path), strict=False)
            walk.search.drop_empty_param_dirs()
        own = walk.read(netlist_path, text or _read(netlist_path), strict=False)
        if sections and (whole_deck or libraries or own):
            before = set(walk.sources)
            bound = None
            walk.resolve_libs(libraries + _section_cards(walk, sections), strict=False)
            bound = None if max_files is None else max_files + opened
            if not whole_deck:
                deck_only = {k: walk.sources[k] for k in set(walk.sources) - before}
            libraries = []
        walk.resolve_libs(libraries + own, strict=False)
    except IncludeRelocationError:
        complete = False  # a repeated file names another file on its later read
    except OSError:
        return Closure([], False)
    root = os.path.realpath(netlist_path)
    top_level = _top_level_files(root, walk.sources)
    for path in first:
        top_level |= _top_level_files(os.path.realpath(path), walk.sources)
    files = [
        ClosureFile(source.path, "\n".join(source.lines), key not in top_level)
        for key, source in sorted(walk.sources.items(), key=lambda i: i[0] != root)
        if deck_only.get(key) is not source
    ]
    check = _followed_resolved if whole_deck else _cards_resolved
    resolved = all(check(source) for source in walk.sources.values())
    return Closure(files, complete and resolved, walk.search)


def _followed_resolved(source: Any) -> bool:
    """Whether every card the deck followed from ``source`` named a file: an
    unselected section's ``.lib`` cards are not followed."""
    found = {ref.card_index for ref in source.refs if os.path.isfile(ref.hit)}
    return not source.missed and all(
        index in found
        for index, line in enumerate(source.lines)
        if _NETLIST_INCLUDE_RE.match(line) is not None
    )


def _top_level_files(root: str, sources: Mapping[str, Any]) -> set[str]:
    """Keys of the files some chain of top-level cards reaches from ``root``."""
    found = {root}
    pending = [root]
    while pending:
        source = sources.get(pending.pop())
        if source is None:
            continue
        calls = {ref.card_index: os.path.realpath(ref.hit) for ref in source.refs}
        depth = 0
        for index, line in enumerate(source.lines):
            word = line.split(maxsplit=1)[0].lower() if line.split() else ""
            if word == ".subckt":
                depth += 1
            elif word in (".ends", ".eom"):
                depth = max(depth - 1, 0)
            elif not depth and index in calls and calls[index] not in found:
                found.add(calls[index])
                pending.append(calls[index])
    return found


def _cards_resolved(source: Any) -> bool:
    """Whether every file-naming card of ``source`` named a file that was read."""
    resolved = {ref.card_index for ref in source.refs}
    for index, line in enumerate(source.lines):
        if index in resolved:
            continue
        if _NETLIST_INCLUDE_RE.match(line) is not None:
            return False
        library = (
            _LIB_DIRECTIVE.match(line) is not None
            and len(spice_lib_tokens(source.lines, index)) == 2
        )
        if library:
            return False
    return True


def deck_search(
    netlist_path: str | None,
    *,
    text: str | None = None,
    leading: Sequence[str] = (),
    error: type[Exception] = ValueError,
    skip: Callable[[str], bool] | None = None,
    env: Mapping[str, str] | None = None,
) -> IncludeSearchPath:
    """The search when the deck's ``.lib`` cards expand: ``leading`` files
    (the parameter file the deck includes first) and then the netlist's
    -- ``text`` when the caller has read it -- inline includes were read, each
    directory in first-read order, the netlist being
    the include read last. The netlist's own ``.lib`` cards expand after the
    deck's, so their files add nothing here. Without a netlist nothing was
    read: the search starts at the library."""
    paths = [path for path in leading if os.path.isfile(path)]
    root = netlist_path if netlist_path is not None else next(iter(paths), None)
    search = IncludeSearchPath(error, skip)
    if root is None:
        return search
    walk = _DeckWalk(root, skip=skip, env=deck_env() if env is None else env)
    pending = []
    for path in paths:
        pending += walk.read(path, _read(path), strict=False)
        walk.search.drop_empty_param_dirs()
    if netlist_path is not None:
        walk.read(netlist_path, text or _read(netlist_path), strict=False)
    # The parameter file's `.lib` cards expand before the deck's.
    last = walk.search.last_include
    try:
        walk.resolve_libs(pending, strict=False)
    except IncludeRelocationError:
        pass  # a repeated file: the directories read so far stand
    walk.search.last_include = last
    return walk.search
