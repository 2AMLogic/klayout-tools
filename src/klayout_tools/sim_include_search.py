"""ngspice's sourcepath and the fallback directories for relative file cards."""

from __future__ import annotations

import os
from collections.abc import Iterator


def _source_dirs(directory: str) -> Iterator[str]:
    """Absolute sourcepath words contributed by a filename's directory.

    ngspice lexes the directory even when the filename was quoted. Commas
    and semicolons separate words outside parentheses or square brackets.
    Relative words start in the engine's per-corner working directory.
    """
    start = depth = 0
    for index, char in enumerate(directory):
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif char in " \t" or (depth <= 0 and char in ",;"):
            word = directory[start:index]
            if os.path.isabs(word):
                yield word
            start = index + 1
    word = directory[start:]
    if os.path.isabs(word):
        yield word


class IncludeSearchPath:
    """Search sourcepath in read order, then try the unsplit carrier directory.

    An inline include can also use the directory of the most recently
    completed include. Library expansion has no such fallback.
    """

    def __init__(self) -> None:
        self.dirs: list[str] = []
        self.last_include: str | None = None

    def visit(self, path: str) -> None:
        directory = os.path.dirname(os.path.abspath(path))
        for word in _source_dirs(directory):
            if word not in self.dirs:
                self.dirs.append(word)

    def finish_include(self, path: str) -> None:
        self.last_include = os.path.dirname(os.path.abspath(path))

    def resolve(self, target: str, origin: str, *, library: bool = False) -> str:
        """First existing target, defaulting to the carrier for diagnostics."""
        expanded = os.path.expanduser(target)
        if os.path.isabs(expanded):
            return os.path.abspath(expanded)
        own = os.path.dirname(os.path.abspath(origin))
        directories = [*self.dirs, own]
        if self.last_include is not None and not library:
            directories.append(self.last_include)
        for directory in directories:
            candidate = os.path.abspath(os.path.join(directory, expanded))
            if os.path.isfile(candidate):
                return candidate
        return os.path.abspath(os.path.join(own, expanded))
