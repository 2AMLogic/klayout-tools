"""Resolve a deck-list unit's file closure the way ngspice does (issue #10464).

A deck-list request ships a caller's deck byte-for-byte and stages every file
it loads at the path the file has relative to the deck's directory, so the
unmodified directives resolve inside the unit where they resolved where the
deck lay. Which file a nested relative ``.include``/``.inc``/``.lib`` names
is the engine's decision: ngspice keeps the directory of every file it has
read, in read order, and loads the first existing match among the working
directory and those directories
(:class:`klayout_tools.sim_netlist_includes.IncludeSearchPath`, #10229). So
this module reads the deck in the engine's order (measured on ngspice 46 and
47, ``inp_read`` and ``read_a_lib``):

- a file's directory joins the search when the file is read, and a file
  included by two paths (a symlink) brings the directory of each;
- an ``.include``/``.inc`` is read where its directive stands, depth-first
  in text order;
- a ``.lib <file> <section>`` reference is expanded once the whole deck has
  been read, in reference order. The library file is then read whole -- an
  include in any of its sections is loaded -- and the ``.lib`` references
  inside the selected section, from its ``.lib <section>`` line to
  ``.endl``, are the ones expanded;
- ``pre_osdi`` is a control command run after the deck is loaded: its file
  is looked up beside the deck, never beside the carrier.

The results are listed in the deck's own order, each file and library
section where the deck includes it. A file the engine loads from above the
deck's directory cannot be staged under the unit and is refused by name. The
other refusals, and the ``$VAR`` and PDK-rooted targets left to the executing
host, are the ones :mod:`klayout_tools.sim_decks` has always applied.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from operator import itemgetter
from typing import Any

from . import sim_staging
from ._spice_text import spice_lib_tokens
from .sim_deck_expand import closure_directive_target
from .sim_errors import SimError
from .sim_netlist_includes import IncludeSearchPath

_ENDL_RE = re.compile(r"^\s*\.endl\b", re.IGNORECASE)
_OSDI = "`pre_osdi`"
_LIB = "`.lib`"


def claim_destination(
    occupied: dict[str, str], name: str, source: str, *, where: str
) -> None:
    """One destination per file per unit: two *different* files claiming the
    same unit-relative name is a staging collision (one would silently
    overwrite the other); the same file claiming it twice is deduplicated."""
    real = os.path.realpath(source)
    existing = occupied.get(name)
    if existing is not None and os.path.realpath(existing) != real:
        raise SimError(
            f"{where}: destination {name!r} is already claimed by a different "
            "file -- unit destinations (deck name, inputs, staged includes) "
            "must be unique within a unit"
        )
    occupied[name] = source


def scan_deck_closure(
    deck_path: str,
    deck_name: str,
    *,
    roots: tuple[str, ...],
    occupied: dict[str, str],
    where: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """The deck's ``includes`` (``{"staged", "name"}``) and its
    ``host_resolved`` targets, in the deck's own order; see the module
    docstring."""
    closure = _Closure(
        deck_path, deck_name, roots=roots, occupied=occupied, where=where
    )
    return closure.scan()


@dataclass(frozen=True)
class _Site:
    """Where a directive stands: the unit-relative name of its file and its
    line there, for messages, and its place in the deck's own order -- the
    line path from the deck through its includes and library sections --
    which the results are listed by."""

    name: str
    index: int
    order: tuple[int, ...]


@dataclass(frozen=True)
class _LibraryReference:
    """A ``.lib <file> <section>`` reference, expanded after the deck."""

    carrier: str
    site: _Site
    target: str
    section: str


class _Section:
    """Whether the lines being read lie in the selected section of a library
    file, by ngspice's rule: a ``.lib <name>`` definition line switches to
    that section when it is the selected one, and ``.endl`` ends it. The
    deck, or a file reached by ``.include``, has no sections of its own: its
    lines count as its includer's do."""

    def __init__(self, selected: str | None, inherited: bool) -> None:
        self.selected = selected
        self.active = inherited if selected is None else False

    def track(self, lines: list[str], index: int) -> None:
        """Account for a line that names no file: a section header or
        ``.endl`` in a library file."""
        if self.selected is None:
            return
        if _ENDL_RE.match(lines[index]):
            self.active = False
            return
        tokens = _library_tokens(lines, index)
        if len(tokens) == 1:
            self.active = _token_name(tokens[0][1]) == self.selected

    def named_by(self, lines: list[str], index: int) -> str:
        """The section a ``.lib <file> <section>`` line selects."""
        tokens = _library_tokens(lines, index)
        return _token_name(tokens[1][1]) if len(tokens) > 1 else ""


def _library_tokens(lines: list[str], index: int):
    if not sim_staging._LIB_RE.match(lines[index]):
        return []
    return spice_lib_tokens(lines, index)


def _token_name(token: re.Match[str]) -> str:
    return sim_staging._unquote(token.group()).lower()


class _Closure:
    def __init__(
        self,
        deck_path: str,
        deck_name: str,
        *,
        roots: tuple[str, ...],
        occupied: dict[str, str],
        where: str,
    ) -> None:
        self.deck_path = os.path.abspath(deck_path)
        self.deck_name = deck_name
        self.deck_key = os.path.realpath(self.deck_path)
        self.deck_dir = os.path.dirname(self.deck_path)
        self.roots = roots
        self.occupied = occupied
        self.where = where
        self.search = IncludeSearchPath()
        self.includes: list[tuple[tuple[int, ...], dict[str, Any]]] = []
        self.host_resolved: list[tuple[tuple[int, ...], str]] = []
        self.staged: set[tuple[str, str]] = set()
        self.reported: set[tuple[str, int]] = set()
        self.read: dict[tuple[str, str | None], bool] = {(self.deck_key, None): True}
        self.lines: dict[str, list[str]] = {}
        self.total_bytes = 0

    def scan(self) -> tuple[list[dict[str, Any]], list[str]]:
        """Read the deck and its includes, then expand the library sections
        in reference order, each with the sections it references."""
        pending = list(reversed(self._scan(self.deck_path, (), None, True)))
        while pending:
            ref = pending.pop()
            hit = self._follow(_LIB, ref.target, ref.carrier, ref.site)
            if hit is not None and self._begin(hit, ref.section, False):
                pending.extend(
                    reversed(self._scan(hit, ref.site.order, ref.section, False))
                )
        first = itemgetter(0)
        return (
            [item for _, item in sorted(self.includes, key=first)],
            [target for _, target in sorted(self.host_resolved, key=first)],
        )

    def _begin(self, hit: str, section: str | None, collect: bool) -> bool:
        """Whether ``hit`` is read now: a library once per section it is
        selected for; an include once, and again when it is reached from a
        place whose ``.lib`` references are expanded and was not before."""
        key = (os.path.realpath(hit), section)
        if key in self.read and (self.read[key] or not collect):
            return False
        self.read[key] = self.read.get(key, False) or collect
        return True

    def _scan(
        self,
        path: str,
        anchor: tuple[int, ...],
        section: str | None,
        collect: bool,
    ) -> list[_LibraryReference]:
        """Read ``path`` and, depth-first, the includes it loads. Returns the
        ``.lib`` references found where ``collect`` says they are expanded:
        everywhere in a deck or an included file, inside ``section`` in a
        library file."""
        self.search.visit(path)
        lines = self._lines(path)
        name = self._name_of(path)
        state = _Section(section, collect)
        refs: list[_LibraryReference] = []
        for index, line in enumerate(lines):
            site = _Site(name, index, (*anchor, index))
            found = closure_directive_target(line, where=self._where(site))
            if found is None:
                state.track(lines, index)
                continue
            directive, target = found
            if directive == _LIB:
                if state.active:
                    selected = state.named_by(lines, index)
                    refs.append(_LibraryReference(path, site, target, selected))
                continue
            hit = self._follow(directive, target, path, site)
            if directive == _OSDI or hit is None:
                continue
            # A file read before joins the search again by this path. Its own
            # includes need no second look: the search only grows at its end.
            self.search.visit(hit)
            if self._begin(hit, None, state.active):
                refs.extend(self._scan(hit, site.order, None, state.active))
        return refs

    def _follow(
        self, directive: str, target: str, carrier: str, site: _Site
    ) -> str | None:
        """Stage the file ``directive`` loads and return it, or ``None`` when
        the executing host resolves the target."""
        if not target or "$" in target:
            self._leave_to_host(carrier, site, target)
            return None
        hit = self._hit(directive, target, carrier)
        if any(sim_staging._is_under(hit, root) for root in self.roots):
            self._leave_to_host(carrier, site, target)
            return None
        where = self._where(site)
        if os.path.isabs(os.path.expanduser(target)):
            self._refuse_absolute(directive, target, where)
        relative = self._name_of(hit)
        if relative.split(os.sep)[0] == os.pardir:
            raise SimError(
                f"{where}: {directive} target {target!r} climbs above the deck's "
                f"directory: it resolves to '{hit}', which cannot be staged "
                "without modifying the deck -- keep the file below the deck's "
                "directory, or name it under the PDK root or through an "
                "environment variable (e.g. `$PDK_ROOT/...`)"
            )
        if not os.path.isfile(hit):
            raise SimError(
                f"{where}: {directive} target {target!r} does not resolve to a "
                "readable file on this host ("
                f"{self._looked(directive, hit, carrier)}). "
                "A deck-list request ships the deck byte-for-byte, so every "
                "stageable include must exist here -- fix the path, inline the "
                "file, or, if the target is meant to be resolved by the "
                "executing host, name it under the PDK root or through an "
                "environment variable (e.g. `$PDK_ROOT/...`)"
            )
        if os.path.realpath(hit) != self.deck_key:
            self._stage(hit, site.order, where)
        return hit

    def _leave_to_host(self, carrier: str, site: _Site, target: str) -> None:
        """Record a target the executing host resolves, once per directive: a
        file reached both by ``.include`` and by ``.lib`` is read twice."""
        directive = (os.path.realpath(carrier), site.index)
        if directive not in self.reported:
            self.reported.add(directive)
            self.host_resolved.append((site.order, target))

    def _refuse_absolute(self, directive: str, target: str, where: str) -> None:
        raise SimError(
            f"{where}: absolute {directive} target {target!r} cannot be staged "
            "without modifying the deck -- reference the file by a path "
            "relative to the deck, or, for a file in the runner's PDK, write "
            "it as `$PDK_ROOT/<relative path>` (the executing host expands "
            "it; the deck bytes are shipped unchanged)"
        )

    def _hit(self, directive: str, target: str, carrier: str) -> str:
        """The file ngspice loads for ``target`` written in ``carrier``."""
        expanded = os.path.expanduser(target)
        if directive == _OSDI and not os.path.isabs(expanded):
            return os.path.abspath(os.path.join(self.deck_dir, expanded))
        return self.search.resolve(target, carrier)

    def _looked(self, directive: str, hit: str, carrier: str) -> str:
        if directive == _OSDI:
            return f"looked for '{hit}' beside the deck"
        own = os.path.dirname(os.path.abspath(carrier))
        searched = ", ".join(dict.fromkeys((*self.search.dirs, own)))
        return (
            "looked beside the deck and in the directories ngspice has read: "
            f"{searched}"
        )

    def _stage(self, hit: str, order: tuple[int, ...], where: str) -> None:
        name = self._name_of(hit)
        key = (os.path.realpath(hit), name)
        if key in self.staged:
            return
        claim_destination(self.occupied, name, hit, where=where)
        self.staged.add(key)
        self.includes.append((order, {"staged": hit, "name": name}))
        if len(self.includes) > sim_staging.MAX_STAGED_INCLUDES:
            raise SimError(
                f"{where}: include closure exceeds "
                f"{sim_staging.MAX_STAGED_INCLUDES} files -- same remedy as "
                "the byte cap: keep host-resident libraries under the PDK "
                "root or behind an environment variable"
            )

    def _name_of(self, path: str) -> str:
        return os.path.relpath(path, self.deck_dir)

    def _where(self, site: _Site) -> str:
        if site.name == self.deck_name:
            return f"{self.where} line {site.index + 1}"
        return f"{self.where}: {site.name} line {site.index + 1}"

    def _lines(self, path: str) -> list[str]:
        key = os.path.realpath(path)
        if key not in self.lines:
            try:
                with open(path, "rb") as handle:
                    raw = handle.read()
            except OSError as exc:
                raise SimError(
                    f"{self.where}: cannot read include target: {exc}"
                ) from exc
            self.total_bytes += len(raw)
            if self.total_bytes > sim_staging.MAX_STAGED_BYTES:
                raise SimError(
                    f"{self.where}: include closure exceeds "
                    f"{sim_staging.MAX_STAGED_BYTES // (1024 * 1024)} MiB -- keep "
                    "a host-resident library tree under the PDK root or behind "
                    "an environment variable (e.g. `$PDK_ROOT/...`) so it is "
                    "not staged per unit"
                )
            self.lines[key] = raw.decode("utf-8", errors="replace").splitlines()
        return self.lines[key]
