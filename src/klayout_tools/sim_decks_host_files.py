"""Digests of the model files the executing host supplies to a deck unit
(issue #12323).

``include_sha256`` covers the closure a unit ships. A ``$VAR``-bearing or
PDK-rooted target stays the executing host's to resolve, so no staged digest
says what it holds. :func:`capture` runs on that host, before the engine
starts. It walks the deck as it is about to run with the deck transport's own
lookup and section rules (:class:`klayout_tools.sim_decks_closure._Closure`),
follows those targets too, and hashes each file it reaches outside the unit
directory. A file no directive reaches is never read.

The walk refuses nothing: what it cannot follow is left ``None`` or makes the
answer incomplete, and the engine reports its own errors.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import os
from collections.abc import Callable
from typing import Any

from . import _digest, sim_deck_expand, sim_spiceinit
from .sim_decks_closure import _Closure
from .sim_decks_library_text import LibraryReference, Site, Text, select
from .sim_errors import SimError
from .sim_include_env import engine_env, expand_leading_variable
from .sim_staging_worker_libs import _inline_library_mode, init_commands

#: Content digest -> the lines of that content a walk can act on. A deck list
#: reads the same model library for every unit.
_SKELETONS: dict[str, list[str]] = {}
#: Stands for a run of lines that names no file. It also ends a card.
_GAP = "x"
_CARDS = (".inc", ".lib", ".end")
_CONTINUES = ("+", "*", "//", "$", ";")


def capture(unit: dict[str, Any], *, unit_dir: str, run_deck: str) -> dict[str, Any]:
    """``{"complete": bool, "sha256": {name: digest | None}}`` for the files
    outside ``unit_dir`` that ``run_deck`` loads through ``.include``/``.inc``,
    ``.lib <file> <section>`` and ``pre_osdi``.

    A file under the PDK root is named ``$PDK_ROOT/<relative path>``, another
    under this host's home directory ``~/<relative path>`` (a report is
    committed as evidence), any other by its path here. A digest is ``None``
    for a target named by no readable file here. ``complete`` is
    ``False`` when such a target, or anything else the walk could not follow,
    means the map may not hold every file the engine loads. Never raises for
    what a deck or a model file holds."""
    env = engine_env(unit.get("pdk_root"))
    deck = os.path.join(unit_dir, run_deck)
    walk: _HostClosure | None = None
    libraries: set[str] = set()
    complete = False
    try:
        # As `scan_deck_closure` does: find the libraries, then read for real.
        for probing in (True, False):
            walk = _HostClosure(deck, unit["deck"]["name"], unit_dir=unit_dir, env=env)
            walk.probing, walk.libraries = probing, libraries
            walk.scan()
        complete = not (walk is None or walk.gap or _lookup_altered(unit_dir))
    except (OSError, SimError, ValueError, RecursionError):
        pass  # what was read so far is still evidence
    if walk is None:
        return {"complete": False, "sha256": {}}
    return _report(walk, env.get("PDK_ROOT"), complete=complete)


def _report(
    walk: _HostClosure, pdk_root: str | None, *, complete: bool
) -> dict[str, Any]:
    name = _namer(pdk_root)
    digests: dict[str, str | None] = {}
    for path, digest in walk.files.items():
        key = name(path)
        if digests.setdefault(key, digest) != digest:  # two files, one name
            digests[key], complete = None, False
    for target in walk.missing:
        # A target no file system call accepts stays as the card wrote it.
        nameable = os.path.isabs(target) and "\0" not in target
        digests.setdefault(name(target) if nameable else target, None)
    return {"complete": complete, "sha256": dict(sorted(digests.items()))}


class _HostClosure(_Closure):
    """The deck walk on the executing host: nothing is staged or refused, and
    every target is read where it lies."""

    def __init__(
        self, deck_path: str, deck_name: str, *, unit_dir: str, env: Any
    ) -> None:
        super().__init__(deck_path, deck_name, roots=(), occupied={}, where="deck")
        self.env = env
        self.unit_real = os.path.realpath(unit_dir)
        self.files: dict[str, str] = {}  # path outside the unit -> digest
        self.missing: set[str] = set()  # targets no readable file answers
        self.gap = False
        self.digests: dict[str, str] = {}  # by real path, of the files parsed
        self.library_at: dict[tuple[int, ...], str] = {}  # `.lib` card -> file
        # A model library's cards name the same files over and over.
        self.real = functools.cache(os.path.realpath)

    def _charge(self, name: str, path: str) -> None:
        """Nothing is staged, so no staging cap applies."""

    def _lines(self, path: str) -> list[str]:
        real = self.real(path)
        if real not in self.lines:
            with open(real, "rb") as handle:
                data = handle.read()
            digest = hashlib.sha256(data).hexdigest()
            if digest not in _SKELETONS:
                text = data.decode("utf-8", errors="replace")
                _SKELETONS[digest] = _skeleton(text.splitlines())
            self.digests[real], self.lines[real] = digest, _SKELETONS[digest]
        return self.lines[real]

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
            self.gap = True  # a card klt cannot read
            return None

    def _follow(
        self, directive: str, target: str, carrier: str, there: str, site: Site
    ) -> tuple[str, str] | None:
        """The one choke point of the walk: every file a card names."""
        expanded = expand_leading_variable(target, self.env)
        hit, digest = "", None
        if expanded and "$" not in expanded:
            with contextlib.suppress(OSError, SimError):
                hit = self._hit(directive, expanded, carrier, site)
                if directive == "`pre_osdi`":  # a binary: never parsed
                    digest = _digest.sha256_file(hit)
                elif os.path.isfile(hit):
                    self._lines(hit)
                    digest = self.digests[self.real(hit)]
        if digest is None:
            self.missing.add(expanded if os.path.isabs(expanded) else target)
            self.gap = True
            return None
        real = self.real(hit)
        if os.path.commonpath([real, self.unit_real]) != self.unit_real:
            self.files[hit] = digest
        if directive == "`.lib`":
            self.library_at[site.order] = real
        return hit, hit

    def _expand(self, ref: LibraryReference) -> list[Text]:
        texts = super()._expand(ref)
        text = self.texts.get(self.library_at.get(ref.site.order, ""))
        if text and select(text, ref.section, None, self.selections)[1] is None:
            self.gap = True  # no such header: what it loads is not known
        return texts


def _skeleton(lines: list[str]) -> list[str]:
    """``lines`` with each run that names no file reduced to one :data:`_GAP`:
    what is kept is every directive the walk reads, ``pre_osdi``, and the lines
    a directive can continue across."""
    kept: list[str] = []
    open_card = False
    for line in lines:
        text = line.lstrip().removeprefix("\ufeff").lstrip()
        head = text[:8].lower()
        if head.startswith(_CARDS) or head == "pre_osdi":
            open_card = True
        elif not (open_card and (not text or text.startswith(_CONTINUES))):
            open_card = False
            if kept and kept[-1] == _GAP:
                continue
            line = _GAP
        kept.append(line)
    return kept


def _lookup_altered(unit_dir: str) -> bool:
    """Whether the init ngspice reads for this unit changes how it finds files
    in a way this walk does not model."""
    path = os.path.join(unit_dir, ".spiceinit")
    if not os.path.isfile(path):
        path = sim_spiceinit.home_spiceinit_path()
        if not os.path.isfile(path):
            return False
    with open(path, "rb") as handle:
        lines = handle.read().decode("utf-8", errors="replace").split("\n")
    return _inline_library_mode(lines) or any(
        "sourcepath" in command.lower() for command in init_commands(lines)
    )


def _namer(pdk_root: str | None) -> Callable[[str], str]:
    """Path -> how the report spells it: see :func:`capture`."""
    home = os.path.abspath(os.path.expanduser("~"))
    root = os.path.abspath(pdk_root) if pdk_root else None
    stores = {os.path.realpath(root): "$PDK_ROOT"} if root else {}
    # ciel/volare layouts: a variant is a link into a per-revision store.
    with contextlib.suppress(OSError), os.scandir(root or os.devnull) as entries:
        for entry in sorted(entries, key=lambda item: item.name):
            if entry.is_symlink() and entry.is_dir():
                real = os.path.realpath(entry.path)
                stores.setdefault(real, f"$PDK_ROOT/{entry.name}")

    def below(label: str, path: str, base: str) -> str | None:
        if os.path.commonpath([path, base]) != base:
            return None
        return f"{label}/{os.path.relpath(path, base)}"

    def name(path: str) -> str:
        real = os.path.realpath(path)
        for base in sorted(stores, key=len, reverse=True):
            if spelled := below(stores[base], real, base):
                return spelled
        full = os.path.abspath(path)
        if root and (spelled := below("$PDK_ROOT", full, root)):
            return spelled
        # A home of "/" would claim every path.
        return (home != os.sep and below("~", full, home)) or full

    return name
