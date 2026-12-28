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

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ._spice_text import spice_lib_tokens
from .sim_include_search import IncludeSearchPath, UnsearchedLibrary
from .sim_netlist_includes import (
    _LIB_DIRECTIVE,
    _NETLIST_INCLUDE_RE,
    IncludeRelocationError,
    _ClosureWalk,
    _read,
)

#: A file in a directory known only by its name: ``IncludeSearchPath`` takes a
#: directory from the file it opened, and only the directory is known here.
_ANY_FILE = "netlist.cir"


class ClosureReader:
    """Registers what it reads on one :class:`IncludeSearchPath`.

    A card is resolved from the directory of the file that carries it, as
    ngspice spells that: an include's as written, a library's real path. With
    ``expand_variables`` a ``$VAR`` is expanded as the stager expands a model
    closure's, on this host; otherwise such a target is the engine's to
    resolve, and is ``None`` here.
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

    def include(self, target: str, directory: str, number: int = 0) -> str | None:
        """The file an inline ``.include`` card of a file in ``directory``
        (line ``number``) names, or ``None`` when the engine resolves it or
        no file is found. ``directory`` is as ngspice spells it."""
        return self._resolve(target, directory, number, include=True, library=None)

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
    ) -> str | None:
        target = target.strip().strip("'\"")
        if self.expand_variables:
            target = os.path.expandvars(target)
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


def closure_files(
    netlist_path: str,
    *,
    text: str | None = None,
    skip: Callable[[str], bool] | None = None,
    env: Mapping[str, str] | None = None,
    max_files: int | None = None,
) -> Closure:
    """Read ``netlist_path`` -- ``text`` when the caller has it, so each file
    is read once -- and every file its cards reach, each once, in ngspice's
    read order: the inline includes as their cards are met, then the
    ``.lib <file> <section>`` cards, each library whole whatever section a
    deck selects. An unreadable target is left out and makes the read
    incomplete."""
    complete = True
    opened = 1  # the netlist

    def read(path: str) -> str:
        # The walk skips what this raises for, so note the gap here.
        nonlocal complete, opened
        try:
            if max_files is not None and opened >= max_files:
                raise OSError(f"file bound {max_files} passed at {path}")
            opened += 1
            return _read(path)
        except OSError:
            complete = False
            raise

    walk = _ClosureWalk(netlist_path, skip=skip, env=env, read_file=read)
    try:
        libraries = walk.read(netlist_path, text or _read(netlist_path), strict=False)
        walk.resolve_libs(libraries, strict=False)
    except IncludeRelocationError:
        complete = False  # a repeated file names another file on its later read
    except OSError:
        return Closure([], False)
    top_level = _top_level_files(os.path.realpath(netlist_path), walk.sources)
    files = [
        ClosureFile(source.path, "\n".join(source.lines), key not in top_level)
        for key, source in walk.sources.items()
    ]
    resolved = all(_cards_resolved(source) for source in walk.sources.values())
    return Closure(files, complete and resolved)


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
    walk = _ClosureWalk(root, skip=skip, env=env)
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
