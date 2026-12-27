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
  included by two paths (a symlink) brings the directory of each. The
  directives are revisited when the search context changes, and a repeated
  include brings its ``.lib`` references again;
- an ``.include``/``.inc`` is read where its directive stands, depth-first
  in text order;
- a ``.lib <file> <section>`` reference is expanded once the whole deck has
  been read, in reference order. The library file is then read whole, and
  only once -- an include in any of its sections is loaded -- and the ``.lib``
  references inside the selected section, from its ``.lib <section>`` line to
  ``.endl``, are the ones expanded. Includes can supply either boundary, and
  follow the library's parsing rules;
- ngspice takes a library's directory from its absolute real path, so it
  splits the location above the deck too. A unit lies elsewhere: a file that
  would win there is checked for, and a unit that needs a library directory
  is not run below a location ngspice splits;
- ``pre_osdi`` is a control command run after the deck is loaded: its file
  is looked up beside the deck, never beside the carrier.

The results are listed in the deck's own order, each file and library
section where the deck includes it. A file the engine loads from above the
deck's directory cannot be staged under the unit and is refused by name. The
other refusals, and the ``$VAR`` and PDK-rooted targets left to the executing
host, are the ones :mod:`klayout_tools.sim_decks` has always applied.

A file that any ``.lib <file> <section>`` reference reaches is read as a
library, however the deck reached it (#10528): ngspice reads a commented
section header in it either way. So the closure is walked twice -- once to
find those files, refusing nothing, and once to stage.
"""

from __future__ import annotations

import os
import re
from contextlib import suppress
from itertools import takewhile
from operator import itemgetter
from typing import Any

from . import sim_deck_expand, sim_staging
from .sim_decks_library_text import (
    LibraryReference,
    Marker,
    Selections,
    Site,
    Text,
    select,
)
from .sim_errors import SimError
from .sim_include_search import SPLIT_LOCATION, IncludeSearchPath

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
) -> tuple[list[dict[str, Any]], list[str], list[str | None], str | None]:
    """The deck's ``includes`` (``{"staged", "name"}``), its ``host_resolved``
    targets and, position for position, ``host_paths``: the file each names on
    this host or ``None`` (#10656). All are in the deck's own order; see the
    module docstring. Last, why the unit cannot run below a location ngspice
    splits, or ``None``."""
    probe = _Closure(
        deck_path, deck_name, roots=roots, occupied=dict(occupied), where=where
    )
    probe.probing = True
    with suppress(SimError):  # the staging walk raises it again
        probe.scan()
    closure = _Closure(
        deck_path, deck_name, roots=roots, occupied=occupied, where=where
    )
    closure.libraries = probe.libraries
    return closure.scan()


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
        # The unit runs in the deck's directory, so below it ngspice searches
        # -- and splits -- relative names.
        self.search = IncludeSearchPath(SimError, base=self.deck_dir)
        self.probing = False
        self.libraries: set[str] = set()  # reached by a `.lib` reference
        self.includes: list[tuple[tuple[int, ...], dict[str, Any]]] = []
        self.host_resolved: list[tuple[tuple[int, ...], str, str | None]] = []
        self.staged: set[tuple[str, str]] = set()
        self.charged: set[str] = set()  # destinations counted against the cap
        self.reported: set[tuple[str, int]] = set()
        self.expanded: set[tuple[str, str]] = set()
        self.reading = {self.deck_key}
        self.read: dict[tuple[Any, ...], Text] = {}  # inline includes
        self.texts: dict[str, Text] = {}  # libraries, by real path
        self.selections: Selections = {}
        self.walked: set[tuple[Text, int]] = set()
        self.misses: dict[str, tuple[Site, str, str]] = {}
        self.moved: dict[tuple[str, tuple[str, ...]], tuple[Site, str]] = {}
        self.lines: dict[str, list[str]] = {}
        self.total_bytes = 0

    def scan(
        self,
    ) -> tuple[list[dict[str, Any]], list[str], list[str | None], str | None]:
        """Read the deck and its includes, then expand the library sections
        in reference order, each with the sections it references."""
        self.search.visit(self.deck_path)
        self._charge(self.deck_name, self.deck_path)
        pending: list[Any] = [self._scan(self.deck_path, ())]
        while pending:
            item = pending.pop()
            if isinstance(item, LibraryReference):
                pending.extend(self._expand(item))
            elif isinstance(item, Text):
                # Directories are append-only: the same text after the same
                # ones can bring nothing new.
                seen = (item, len(self.search.dirs))
                if seen not in self.walked:
                    self.walked.add(seen)
                    pending.extend(reversed(item.items))
        fragile = self._check_layout()
        first = itemgetter(0)
        host = sorted(self.host_resolved, key=first)
        return (
            [item for _, item in sorted(self.includes, key=first)],
            [target for _, target, _ in host],
            [path for _, _, path in host],
            fragile,
        )

    def _expand(self, ref: LibraryReference) -> list[Text]:
        """The references of the section ``ref`` selects, if it is new."""
        self.search.library = ref.library
        self.search.origin_rooted = ref.rooted
        hit = self._reach(_LIB, ref.target, ref.carrier, ref.site)
        if hit is None:
            return []
        real = os.path.realpath(hit)
        if (real, ref.section) in self.expanded:
            return []
        self.expanded.add((real, ref.section))
        self.libraries.add(real)
        if real not in self.texts:  # ngspice reads a library file once
            self.search.library = hit
            self.search.visit(hit, rooted=True)
            self.texts[real] = self._scan(hit, ref.site.order, rooted=True)
        return [select(self.texts[real], ref.section, False, self.selections)[0]]

    def _scan(
        self,
        path: str,
        anchor: tuple[int, ...],
        origin: str | None = None,
        rooted: bool = False,
    ) -> Text:
        """Read ``path`` and, depth-first, the includes it loads."""
        origin = origin or path  # the spelling ngspice opened
        lines = self._lines(path)
        name = self._name_of(path)
        items: list[LibraryReference | Marker | Text] = []
        library = os.path.realpath(path) in self.libraries
        # A library's included files are read by the library reader too, but a
        # spaced `$ c` / `; c` on a header there stays refused (#10374).
        included = self.search.library is not None
        for index in range(len(lines)):
            site = Site(name, index, (*anchor, index))
            uncut = sim_deck_expand.spice_directive_text(lines[index]) == lines[index]
            card = self._directive(lines, index, site, library or (included and uncut))
            if card is None or card.target is None:
                if card is not None:
                    items.append(Marker(card.section))
                elif _ENDL_RE.match(lines[index]):
                    items.append(Marker(None))
            elif card.section is not None:
                items.append(
                    LibraryReference(
                        path,
                        site,
                        card.target,
                        card.section,
                        self.search.library,
                        rooted,
                    )
                )
            else:
                self.search.origin_rooted = rooted
                hit = self._reach(card.kind, card.target, origin, site)
                if card.kind != _OSDI and hit is not None:
                    items.append(self._include(hit, site))
        return Text(tuple(items))

    def _include(self, hit: str, site: Site) -> Text:
        """Reuse bytes by real path, but revisit cards when the spelling,
        search path, fallback or enclosing library changes."""
        written, rooted = self.search.written, self.search.rooted
        self.search.visit(written, rooted=rooted)
        # Directories are append-only, so their count identifies the prefix.
        key = (
            written,
            rooted,
            len(self.search.dirs),
            self.search.last_include,
            self.search.recent_rooted,
            self.search.library,
        )
        real = os.path.realpath(hit)
        text = self.read.get(key)
        if text is None:
            text = Text(())
            if real not in self.reading:
                self.reading.add(real)
                text = self._scan(hit, site.order, written, rooted)
                self.reading.remove(real)
                self.read[key] = text
        self.search.finish_include(written, rooted=rooted)
        return text

    def _directive(
        self, lines: list[str], index: int, site: Site, library: bool
    ) -> sim_deck_expand.DeckDirective | None:
        try:
            return sim_deck_expand.parse_deck_directive(
                lines[index],
                where=self._where(site),
                library=library or self.probing,
                lines=lines,
                index=index + 1,
            )
        except SimError:
            if self.probing:
                return None
            raise

    def _reach(
        self, directive: str, target: str, carrier: str, site: Site
    ) -> str | None:
        """:meth:`_follow`, which the probing walk never lets refuse."""
        try:
            return self._follow(directive, target, carrier, site)
        except SimError:
            if self.probing:
                return None
            raise

    def _follow(
        self, directive: str, target: str, carrier: str, site: Site
    ) -> str | None:
        """Stage the file ``directive`` loads and return it, or ``None`` when
        the executing host resolves the target."""
        if not target or "$" in target:
            origin_dir = os.path.dirname(os.path.abspath(carrier))
            named = sim_deck_expand.host_target_path(target, origin_dir=origin_dir)
            self._leave_to_host(carrier, site, target, named)
            return None
        hit = self._hit(directive, target, carrier, site)
        if any(sim_staging._is_under(hit, root) for root in self.roots):
            self._leave_to_host(carrier, site, target, hit)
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
            if directive != _OSDI:
                self._charge(relative, hit)
        return hit

    def _leave_to_host(
        self, carrier: str, site: Site, target: str, path: str | None
    ) -> None:
        """Record a target the executing host resolves, once per directive: a
        file reached both by ``.include`` and by ``.lib`` is read twice."""
        directive = (os.path.realpath(carrier), site.index)
        if directive not in self.reported:
            self.reported.add(directive)
            self.host_resolved.append((site.order, target, path))

    def _refuse_absolute(self, directive: str, target: str, where: str) -> None:
        raise SimError(
            f"{where}: absolute {directive} target {target!r} cannot be staged "
            "without modifying the deck -- reference the file by a path "
            "relative to the deck, or, for a file in the runner's PDK, write "
            "it as `$PDK_ROOT/<relative path>` (the executing host expands "
            "it; the deck bytes are shipped unchanged)"
        )

    def _hit(self, directive: str, target: str, carrier: str, site: Site) -> str:
        """The file ngspice loads for ``target`` written in ``carrier``."""
        expanded = os.path.expanduser(target)
        if directive == _OSDI and not os.path.isabs(expanded):
            return os.path.abspath(os.path.join(self.deck_dir, expanded))
        with self.search.card(
            site.name,
            site.index + 1,
            include=directive != _LIB,
            context=self._where(site),
        ):
            misses: list[str] = []
            hit = self.search.resolve(target, carrier, misses=misses)
            if not self.probing and not os.path.isabs(expanded):
                self._record(site, target, carrier, self._name_of(hit), misses)
        return hit

    def _record(
        self, site: Site, target: str, carrier: str, winner: str, misses: list[str]
    ) -> None:
        """Note what must stay true of the unit for ``winner`` to load there:
        nothing ngspice tries first, here or in the unit, may be filled."""
        clean, split = (
            [self._name_of(p) for p in self.search.candidates(target, carrier, at)]
            for at in ("", SPLIT_LOCATION)
        )
        earlier = takewhile(lambda name: name != winner, clean)
        for name in (*map(self._name_of, misses), *earlier):
            if name != winner:
                self.misses.setdefault(name, (site, target, winner))
        self.moved.setdefault((winner, tuple(split)), (site, target))

    def _check_layout(self) -> str | None:
        """A declared input or a later staged file can fill an earlier miss.
        Check the full unit before launch, in the original lookup order.
        Return why the unit needs a location ngspice does not split, if so."""
        for name, (site, target, winner) in self.misses.items():
            if name in self.occupied:
                raise SimError(
                    f"{self._where(site)}: target {target!r} resolves to {winner!r} "
                    f"beside the deck, but the unit would load {name!r} first "
                    f"from {self.occupied[name]!r}"
                )
        for (winner, split), (site, target) in self.moved.items():
            loaded = next((name for name in split if name in self.occupied), None)
            if winner in self.occupied and loaded != winner:
                return (
                    f"{self._where(site)}: target {target!r} resolves to "
                    f"{winner!r} through a `.lib` file's directory, which ngspice "
                    "does not search below a location it splits"
                )
        return None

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

    def _charge(self, name: str, path: str) -> None:
        """Count each destination the unit copies, aliases included."""
        if name in self.charged:
            return
        self.charged.add(name)
        try:
            self.total_bytes += os.path.getsize(path)
        except OSError as exc:
            raise SimError(f"{self.where}: cannot read include target: {exc}") from exc
        if self.total_bytes > sim_staging.MAX_STAGED_BYTES:
            raise SimError(
                f"{self.where}: include closure exceeds "
                f"{sim_staging.MAX_STAGED_BYTES // (1024 * 1024)} MiB -- keep "
                "a host-resident library tree under the PDK root or behind "
                "an environment variable (e.g. `$PDK_ROOT/...`) so it is "
                "not staged per unit"
            )

    def _name_of(self, path: str) -> str:
        return os.path.relpath(path, self.deck_dir)

    def _where(self, site: Site) -> str:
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
            self.lines[key] = raw.decode("utf-8", errors="replace").splitlines()
        return self.lines[key]
