"""ngspice's sourcepath and per-card fallbacks for design files."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache

_BREAKS = re.compile(r"[ \t,;&<>]")
_BRACKETS = ("(", ")", "[", "]")
_SPECIAL = re.compile(r"""[ \t,;&<>'"{\\\n\x16\x1b]""")
# A relative word that can name something outside the corner directory.
_ESCAPING_WORD = re.compile(r"~|(?:\./+)*\.\.(?:/|$)")
#: Stands for a location ngspice splits, in :meth:`IncludeSearchPath.candidates`.
SPLIT_LOCATION = "/_ _"


class _UnsupportedDirectory(ValueError):
    pass


class UnsearchedLibrary(ValueError):
    """A ``.lib`` file only its own card's directory holds, where ngspice does
    not look."""


def as_written(path: str, base: str | None = None) -> str:
    """Absolute ``path``, normalised only where that keeps its sourcepath words.

    ngspice splits the directory of the path it opened, so ``b b/../a`` adds
    the words of ``b b`` and never ``a``. Below ``base`` it opens relative paths.
    """
    absolute = path if os.path.isabs(path) else os.path.join(os.getcwd(), path)
    directory = _opened(os.path.dirname(absolute), base)
    if ".." in directory.split(os.sep) and _SPECIAL.search(directory):
        return absolute
    return _file_path(absolute)


def _file_path(absolute: str) -> str:
    """Keep a symlink followed by ``..`` when collapsing it changes the file."""
    normalized = os.path.abspath(absolute)
    if ".." in absolute.split(os.sep) and os.path.realpath(
        absolute
    ) != os.path.realpath(normalized):
        return absolute
    return normalized


def _split_words(directory: str) -> list[str]:
    """cp_lexer's words. ``,`` and ``;`` do not break inside brackets, and a
    ``,`` with no word before it is literal."""
    words = [""]
    depth = 0
    for char in directory:
        depth += (char in "([") - (char in ")]")
        literal = char in ",;" and depth > 0 or char == "," and not words[-1]
        if literal or not _BREAKS.match(char):
            words[-1] += char
        elif words[-1]:
            words.append("")
    return words


def _opened(directory: str, base: str | None) -> str:
    """``directory`` as an engine running in ``base`` spells it."""
    if base is None:
        return directory
    if directory == base:
        return "."
    prefix = os.path.join(base, "")
    return directory[len(prefix) :] if directory.startswith(prefix) else directory


@lru_cache(maxsize=512)
def _sourcepath_words(directory: str, relative: bool = False) -> tuple[str, ...]:
    """Words contributed by cp_doglob(cp_lexer(directory)): the absolute ones,
    and with ``relative`` the others too.

    Ordinary relative words name entries inside the engine's working directory.
    For a netlist that is a klt-owned corner directory, which holds no design
    inputs: never test them in the submitter's working directory. A deck-list
    unit's holds the deck's files (``relative``). Refuse syntax requiring more
    of the ngspice interpreter.
    """
    if not _SPECIAL.search(directory):
        return (directory,)
    if re.search(r"""["`\n\x16\x1b]""", directory):
        raise _UnsupportedDirectory(directory)
    if _BREAKS.search(directory):
        if re.search(r"""[`'{}\\$]""", directory):
            raise _UnsupportedDirectory(directory)
        words = _split_words(directory)
        # With a word that is only a bracket, ngspice reads the list differently.
        if any(word in _BRACKETS or _ESCAPING_WORD.match(word) for word in words):
            raise _UnsupportedDirectory(directory)
        return tuple(w for w in words if w and (relative or os.path.isabs(w)))
    if "{" in directory:
        if "}" in directory or "'" in directory or "\\" in directory:
            raise _UnsupportedDirectory(directory)
        return ()  # unmatched brace: ngspice adds no words
    if directory.endswith("\\") or ("\\" in directory and "'" in directory):
        raise _UnsupportedDirectory(directory)
    return (re.sub(r"\\(.)", r"\1", directory).replace("'", ""),)


def searched_whole(directory: str) -> bool:
    """Whether ngspice searches ``directory`` under its own name."""
    try:
        return _sourcepath_words(directory) == (directory,)
    except _UnsupportedDirectory:
        return False


@dataclass(frozen=True)
class _Card:
    """What one file-naming card of a rewritten copy named when first read."""

    origin: str
    line: int
    target: str
    hit: str | None  # real path, or None when only the executing host knows it
    child: str | None  # the copy an inline include reads, or None on the host
    include: bool


class IncludeSearchPath:
    """Directories in first-read order, plus the last inline include to return.

    Every path given here is the one ngspice takes a directory from: an include
    as written (``written``, set by :meth:`resolve`), a library's real path.

    ``library`` is the library being expanded. Its directory is the one
    fallback of every ``.lib`` card read through it, also of a card in a file
    it includes. The netlist's own ``.lib`` cards (``None``) have no fallback.

    ``in_pdk`` says whether a path lies in a PDK the executing host has. Such a
    file stays there, unless a shipped file needs it (:meth:`beside_link`).
    """

    def __init__(
        self,
        error: type[Exception] = ValueError,
        in_pdk: Callable[[str], bool] | None = None,
        netlist: str | None = None,
        base: str | None = None,
    ) -> None:
        self.error = error  # raised for a search the caller must not guess
        #: The engine's working directory, where it holds the design's files.
        self.base = base
        self.dirs: list[str] = []
        # With `base`: entries of `dirs` ngspice holds by an absolute name (a
        # library's real path), so it splits the location above `base` too.
        self._rooted: set[int] = set()
        self.rooted = False  # whether ngspice opened `written` by such a name
        self.origin_rooted = False  # ... or the carrier of the card resolved
        self.recent_rooted = False  # ... or `last_include`
        self.last_include: str | None = None
        self.target = ""
        self.written = ""
        #: The file each relative target found, by its spelling.
        self.hits: dict[str, str] = {}
        self.library: str | None = None
        self.in_pdk = in_pdk
        # Files the executing host has, and the netlist: no link led to these.
        self.left: set[str | None] = {netlist}
        self._base: str | None = None  # where a relative target was found
        self._linked: set[str] = set()  # PDK directories of shipped files
        # Copies with a card that some later read did not find beside its carrier.
        self.displaced: set[str] = set()
        self._library_card = False
        self._strict = True
        self._fallback: str | None = None
        self._cards: dict[str, dict[int, _Card]] = {}

    def visit(self, path: str, *, shipped: bool = False, rooted: bool = False) -> None:
        """Add the directory of ``path``. ``shipped``: the file is one the
        netlist brings along, so finding it in the PDK means a link led there."""
        directory = os.path.dirname(as_written(path, self.base))
        rooted = rooted and self.base is not None
        if (directory, rooted) not in (
            (known, index in self._rooted) for index, known in enumerate(self.dirs)
        ):
            if rooted:
                self._rooted.add(len(self.dirs))
            self.dirs.append(directory)
        if shipped and self.in_pdk and self.in_pdk(os.path.abspath(path)):
            self._linked.add(directory)

    def beside_link(self, origin: str) -> bool:
        """Whether the target just resolved for a card of ``origin`` ships
        although it lies in the PDK.

        A ``.lib`` is searched from its real path. If the netlist reaches it
        through a link into the PDK, the library ships, and its relative
        dependencies must too: the executing host may lack that path. A target
        the user spells into the PDK, absolute or not, is not one of them."""
        own = os.path.dirname(as_written(origin))
        return self._base is not None and not self._linked.isdisjoint((own, self._base))

    def leaves(self, carrier: str, origin: str, hit: str) -> bool:
        """Whether the executing host supplies ``hit``, just resolved for a
        card of the file ``carrier``. Everything it needs in the PDK is there."""
        if self.in_pdk is None or not self.in_pdk(hit):
            return False
        if carrier not in self.left and self.beside_link(origin):
            return False
        self.left.add(hit)
        return True

    def record(
        self,
        origin: str,
        line: int,
        *,
        copy: str | None = None,
        child: str | None = None,
    ) -> None:
        """Note the file just resolved for a card of ``origin``, and the copy
        ``child`` an inline include reads.

        ``copy`` names the one rewritten copy of ``origin`` (default: its real
        path). Refuse a card that named another file before, because the copy
        can only name one of them."""
        hit = os.path.realpath(self.written)
        card = _Card(origin, line, self.target, hit, child, child is not None)
        cards = self._cards.setdefault(copy or os.path.realpath(origin), {})
        first = cards.setdefault(line, card)
        if first.hit != hit:
            raise self.error(
                f"netlist '{origin}' line {line}: {self._conflict(first, hit)}"
            )

    def leave_to_host(self, copy: str, origin: str, line: int, target: str) -> None:
        """Note an include that the executing host resolves."""
        self.last_include = None
        hit = None if "$" in target else os.path.realpath(self.written)
        card = _Card(origin, line, target, hit, None, True)
        self._cards.setdefault(copy, {}).setdefault(line, card)

    def _conflict(self, first: _Card, hit: str) -> str:
        return (
            f"{first.target!r} names '{hit}' here but '{first.hit}' when "
            f"'{first.origin}' was first read, and one rewritten copy cannot "
            f"name both{self.split_directory_note()}"
        )

    def expanded_before(self, copy: str, origin: str, line: int) -> bool:
        """Whether this ``.lib`` card was expanded before. Refuse it if ngspice
        would now read another library."""
        first = self._cards.get(copy, {}).get(line)
        if first is None:
            return False
        if first.hit is not None and self._altered():
            with self.card(origin, line, include=False):
                self.resolve(first.target, origin)
            self.record(origin, line, copy=copy)
        return True

    def reread(
        self,
        copy: str,
        path: str,
        origin: str,
        line: int,
        strict: bool = True,
    ) -> None:
        """Follow the inline includes of a file that already has a rewritten
        copy, as ngspice does when ``origin`` includes it again.

        With ordinary directory names the first match never changes. Otherwise
        refuse the include if one of those cards now names another file."""
        self.visit(path)
        if not self._altered():
            return
        active = {copy}
        seen: set[tuple[str, str, int, str | None]] = set()
        stack = [(copy, path, self._inline_cards(copy))]
        while stack:
            name, carrier, cards = stack[-1]
            card = next(cards, None)
            if card is None:
                active.discard(name)
                stack.pop()
                if stack:
                    self.finish_include(carrier)
                continue
            if card.hit is None:
                self.last_include = None
                continue
            with self.card(card.origin, card.line, include=True, strict=strict):
                hit = self.resolve(card.target, carrier)
            written = self.written
            if os.path.realpath(hit) != card.hit:
                raise self.error(
                    f"netlist '{origin}' line {line}: repeated include '{path}' may "
                    "resolve its dependencies differently: line "
                    f"{card.line} {self._conflict(card, os.path.realpath(hit))}"
                )
            if hit != os.path.abspath(
                os.path.join(os.path.dirname(carrier), os.path.expanduser(card.target))
            ):
                self.displaced.add(name)
            if card.child is None:
                self.last_include = None
                continue
            self.visit(written)
            context = (card.hit, written, len(self.dirs), self.last_include)
            if card.child in active or context in seen:
                self.finish_include(written)
                continue
            seen.add(context)
            active.add(card.child)
            stack.append((card.child, written, self._inline_cards(card.child)))

    def _inline_cards(self, copy: str) -> Iterator[_Card]:
        cards = self._cards.get(copy, {}).values()
        return iter([card for card in cards if card.include])

    def finish_include(self, path: str, *, rooted: bool = False) -> None:
        self.last_include = os.path.dirname(as_written(path, self.base))
        self.recent_rooted = rooted

    @contextmanager
    def card(
        self,
        origin: str,
        line: int,
        *,
        include: bool,
        strict: bool = True,
        context: str | None = None,
    ) -> Iterator[None]:
        """Use the recent include fallback only while resolving an inline card.

        Without ``strict``, search a directory whose words are not known by its
        whole name instead of refusing the card, and let
        :class:`UnsearchedLibrary` reach the caller."""
        previous = self._fallback, self._library_card, self._strict
        self._fallback = self.last_include if include else None
        self._library_card = not include
        self._strict = strict
        try:
            yield
        except _UnsupportedDirectory as exc:
            where = context or f"netlist '{origin}' line {line}"
            raise self.error(
                f"{where}: cannot reproduce ngspice's "
                f"sourcepath search through directory {str(exc)!r}"
            ) from exc
        except UnsearchedLibrary as exc:
            if not strict:
                raise
            where = context or f"netlist '{origin}' line {line}"
            raise self.error(
                f"{where}: ngspice does not find `.lib` file "
                f"{str(exc)!r}, because it splits or transforms the directory name"
            ) from exc
        finally:
            self._fallback, self._library_card, self._strict = previous

    def words(self) -> Iterator[str]:
        return (word for word, _ in self._entries())

    def _entries(self, location: str | None = None) -> Iterator[tuple[str, bool]]:
        """Each sourcepath word as a path here, and whether ngspice holds it by
        an absolute name. ``location`` moves what rooted entries have below
        ``base`` there; ``""`` is a location ngspice does not split."""
        for index, directory in enumerate(self.dirs):
            rooted = index in self._rooted
            opened = _opened(directory, self.base)
            if rooted:
                opened = (
                    directory if location is None else os.path.join(location, opened)
                )
            try:
                if self.base is None or (opened == directory and not rooted):
                    yield from ((w, False) for w in _sourcepath_words(directory))
                else:
                    for word in _sourcepath_words(opened, relative=True):
                        absolute = rooted and os.path.isabs(word)
                        yield os.path.join(self.base, word), absolute
            except _UnsupportedDirectory:
                if rooted and location:
                    continue  # a hypothetical place: count nothing there
                if self._strict:
                    raise
                yield directory, rooted

    def candidates(self, target: str, origin: str, location: str) -> list[str]:
        """What ngspice would try, in order, for a relative ``target`` of
        ``origin`` with the design moved to ``location``. Call under
        :meth:`card`."""
        expanded = os.path.expanduser(target)
        if self._library_card and self.library is not None:
            origin = self.library
        found = [word for word, _ in self._entries(location)]
        found.append(os.path.dirname(as_written(origin, self.base)))
        if self._fallback is not None:
            found.append(os.fsdecode(os.fsencode(self._fallback)[:511]))
        return [os.path.join(directory, expanded) for directory in found]

    def drop_empty_param_dirs(self) -> None:
        """After reading the parameter file, omit simple unmatched-quote paths
        whose only sourcepath word names no directory. In ``it's m`` the quote
        protects the space, so ngspice searches ``its m``. Keep unknown syntax
        in the list: a later lookup through it must be refused."""
        self.dirs = [
            directory
            for directory in self.dirs
            if not (
                re.fullmatch(r"[\w./-]+'[\w./ -]* [\w./ -]*", directory)
                and not os.path.isdir(directory.replace("'", ""))
            )
        ]

    def _altered(self) -> list[str]:
        return [d for d in self.dirs if _SPECIAL.search(_opened(d, self.base))]

    def split_directory_note(self) -> str:
        changed = self._altered()
        return (
            f", ngspice splits or transforms: {', '.join(changed)}" if changed else ""
        )

    def relocation_dirs(self) -> list[str] | None:
        """Potential competitors after relocation. Unknown words require a copy."""
        try:
            return list(self.words())
        except _UnsupportedDirectory:
            return None

    def resolve(
        self, target: str, origin: str, *, misses: list[str] | None = None
    ) -> str:
        """The local file ``target`` names; ``written`` is how ngspice opens it.

        When supplied, ``misses`` collects the candidates tried before the hit.
        A deck-list unit can put files at those paths when it stages inputs.
        """
        self.target = target
        expanded = os.path.expanduser(target)
        self.written = as_written(self._find(expanded, origin, misses), self.base)
        if not os.path.isabs(expanded) and os.path.isfile(self.written):
            self.hits[expanded] = self.written
        return _file_path(self.written)

    def _find(self, expanded: str, origin: str, misses: list[str] | None) -> str:
        self._base = None
        self.rooted = True
        if os.path.isabs(expanded):
            return expanded
        for directory, absolute in self._entries():
            candidate = os.path.join(directory, expanded)
            if os.path.isfile(candidate):
                self._base, self.rooted = directory, absolute
                return candidate
            if misses is not None:
                misses.append(candidate)
        self.rooted = self.origin_rooted
        if self._library_card and self.library is not None:
            origin, self.rooted = self.library, True
        self._base = os.path.dirname(as_written(origin, self.base))
        own = os.path.join(self._base, expanded)
        if self._library_card and self.library is None and os.path.isfile(own):
            raise UnsearchedLibrary(own)
        if self._fallback is not None and not os.path.isfile(own):
            # ngspice stores oldpath in a 512-byte buffer.
            directory = os.fsdecode(os.fsencode(self._fallback)[:511])
            recent = os.path.join(directory, expanded)
            if os.path.isfile(recent):
                if misses is not None:
                    misses.append(own)
                self._base, self.rooted = directory, self.recent_rooted
                return recent
        return own
