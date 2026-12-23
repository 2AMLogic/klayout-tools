"""ngspice's sourcepath and per-card fallbacks for design files."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

_FILE_CARD = re.compile(
    r"^[ \t]*\.(?:inc(?:lude)?|lib)\s", re.IGNORECASE | re.MULTILINE
)
_BREAKS = re.compile(r"[ \t,;&<>]+")
_SPECIAL = re.compile(r"""[ \t,;&<>'"{\\\n\x16\x1b]""")


class _UnsupportedDirectory(ValueError):
    pass


@lru_cache(maxsize=512)
def _sourcepath_words(directory: str) -> tuple[str, ...]:
    """Absolute words contributed by cp_doglob(cp_lexer(directory)).

    Ordinary relative words name entries inside the klt-owned corner working
    directory, which holds no design inputs. Never test them in the submitter's
    working directory. Refuse syntax requiring more of the ngspice interpreter.
    """
    if not _SPECIAL.search(directory):
        return (directory,)
    if re.search(r"""["`\n\x16\x1b]""", directory):
        raise _UnsupportedDirectory(directory)
    if _BREAKS.search(directory):
        if re.search(r"""[()\[\]`'{}\\$]""", directory):
            raise _UnsupportedDirectory(directory)
        # A comma starts a literal word when ngspice's token buffer is empty.
        if re.search(r"[ \t,;&<>],", directory):
            raise _UnsupportedDirectory(directory)
        words = _BREAKS.split(directory)
        if any(word.startswith("~") or ".." in word.split(os.sep) for word in words):
            raise _UnsupportedDirectory(directory)
        return tuple(word for word in words if os.path.isabs(word))
    if "{" in directory:
        if "}" in directory or "'" in directory or "\\" in directory:
            raise _UnsupportedDirectory(directory)
        return ()  # unmatched brace: ngspice adds no words
    if directory.endswith("\\") or ("\\" in directory and "'" in directory):
        raise _UnsupportedDirectory(directory)
    return (re.sub(r"\\(.)", r"\1", directory).replace("'", ""),)


class IncludeSearchPath:
    """Directories in first-read order, plus the last inline include to return."""

    def __init__(self) -> None:
        self.dirs: list[str] = []
        self.last_include: str | None = None
        self._fallback: str | None = None
        self._carrier_reads: dict[str, tuple[str, int, str | None]] = {}

    def visit(self, path: str) -> None:
        directory = os.path.dirname(os.path.abspath(path))
        if directory not in self.dirs:
            self.dirs.append(directory)

    def _context(self, path: str) -> tuple[str, int, str | None]:
        return os.path.abspath(path), len(self.dirs), self.last_include

    def read_file(self, path: str, text: str) -> None:
        self.visit(path)
        if _FILE_CARD.search(text):
            self._carrier_reads[os.path.realpath(path)] = self._context(path)

    def visit_include(
        self, path: str, origin: str, line: int, error: type[Exception]
    ) -> None:
        self.visit(path)
        previous = self._carrier_reads.get(os.path.realpath(path))
        if previous is not None and previous != self._context(path):
            # The walkers cache one rewritten copy per file. A non-leaf read
            # in two search contexts can require two different rewrites.
            if note := self.split_directory_note():
                raise error(
                    f"netlist '{origin}' line {line}: repeated include '{path}' "
                    f"may resolve its dependencies differently{note}"
                )

    def finish_include(self, path: str) -> None:
        self.last_include = os.path.dirname(os.path.abspath(path))

    @contextmanager
    def card(
        self, origin: str, line: int, *, include: bool, error: type[Exception]
    ) -> Iterator[None]:
        """Use the recent include fallback only while resolving an inline card."""
        previous = self._fallback
        self._fallback = self.last_include if include else None
        try:
            yield
        except _UnsupportedDirectory as exc:
            raise error(
                f"netlist '{origin}' line {line}: cannot reproduce ngspice's "
                f"sourcepath search through directory {str(exc)!r}"
            ) from exc
        finally:
            self._fallback = previous

    def words(self) -> Iterator[str]:
        for directory in self.dirs:
            yield from _sourcepath_words(directory)

    def split_directory_note(self) -> str:
        changed = [directory for directory in self.dirs if _SPECIAL.search(directory)]
        return (
            f", ngspice splits or transforms: {', '.join(changed)}" if changed else ""
        )

    def relocation_dirs(self) -> list[str] | None:
        """Potential competitors after relocation. Unknown words require a copy."""
        try:
            return list(self.words())
        except _UnsupportedDirectory:
            return None

    def resolve(self, target: str, origin: str) -> str:
        expanded = os.path.expanduser(target)
        if os.path.isabs(expanded):
            return os.path.abspath(expanded)
        for directory in self.words():
            candidate = os.path.abspath(os.path.join(directory, expanded))
            if os.path.isfile(candidate):
                return candidate
        own = os.path.abspath(os.path.join(os.path.dirname(origin), expanded))
        if self._fallback is not None and not os.path.isfile(own):
            # ngspice stores oldpath in a 512-byte buffer.
            directory = os.fsdecode(os.fsencode(self._fallback)[:511])
            recent = os.path.abspath(os.path.join(directory, expanded))
            if os.path.isfile(recent):
                return recent
        return own
