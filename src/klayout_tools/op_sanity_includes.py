"""Include expansion for the operating-point lint (issue #10657).

Split out of :mod:`klayout_tools.op_sanity` to keep that file under the
per-file size ratchet. Each ``.include``/``.inc`` card names the file ngspice
loads for it, through the shared
:class:`klayout_tools.sim_include_reader.ClosureReader`; a card this host
cannot follow is dropped, never raised: the structural lint does not fail a
run over an include.
"""

from __future__ import annotations

import itertools
import os
import re

from ._spice_text import logical_lines as _logical_lines
from .sim_include_reader import ClosureReader

#: Hard cap on the number of files one netlist may pull in through ``.include``,
#: and on the expansions of those files, counting every repeat.
_MAX_INCLUDE_FILES = 64
_MAX_EXPANSIONS = 512

INCLUDE_CARD_RE = re.compile(r"^\.(include|inc)\s+(.+)$", re.IGNORECASE)


class IncludedLine(str):
    """A logical line that came from an ``.include``d file."""


class IncludeState:
    """Files one parse read, and ngspice's search so far (:class:`ClosureReader`)."""

    __slots__ = (
        "seen",
        "base_dir",
        "reader",
        "texts",
        "active",
        "scope",
        "done",
        "replays",
    )
    #: Names each ``.subckt`` body met, so two bodies never share a scope.
    bodies = itertools.count(1)

    def __init__(self, base_dir: str | None) -> None:
        self.seen: dict[str, str] = {}  # real path -> path as included
        self.base_dir = base_dir
        self.reader = ClosureReader()
        self.texts: dict[str, list[str]] = {}  # real path -> logical lines
        self.active: set[str] = set()  # files being expanded, for cycles
        self.scope: list[int] = [0]  # the `.subckt` bodies open here
        self.done: set[tuple[str, int]] = set()  # (file, body) expanded
        self.replays = 0


def expand_includes(
    lines: list[str], base_dir: str | None, state: IncludeState
) -> list[str]:
    """Replace each resolvable ``.include``/``.inc`` card with the logical
    lines of the file it names, recursively -- the file ngspice loads, from
    the directories it read first (issue #10657). Each ``.subckt`` body that
    includes a file gets its cards; a repeat in the same body adds nothing. A
    reference that is unresolved, uses a ``$VAR``, is a cycle, or would exceed
    a cap is dropped rather than failing -- the structural lint never assumes
    more than it can read."""
    out: list[str] = []
    if base_dir is not None:
        state.reader.enter(base_dir)  # ngspice opens the carrying file
    for line in lines:
        card = INCLUDE_CARD_RE.match(line)
        if card is None:
            word = line.split(maxsplit=1)[0].lower() if line.split() else ""
            if word == ".subckt":
                state.scope.append(next(state.bodies))
            elif word in (".ends", ".eom") and len(state.scope) > 1:
                state.scope.pop()
            out.append(line)
            continue
        if base_dir is None:
            continue
        reference = card.group(2).strip().strip("\"'")
        path = None if "$" in reference else state.reader.include(reference, base_dir)
        if path is None or not os.path.isfile(path):
            continue
        real = os.path.realpath(path)
        included = _lines_of(path, real, state)
        if included is not None:
            state.active.add(real)
            entries = expand_includes(included, os.path.dirname(path), state)
            out.extend(IncludedLine(entry) for entry in entries)
            state.active.discard(real)
        else:
            _replay(path, real, state, set())
        state.reader.finish(path)  # ngspice reads it, cap or no cap
    return out


def _replay(path: str, real: str, state: IncludeState, active: set[str]) -> None:
    """A repeated file adds no cards, but ngspice reads it again, by the path
    this card spells: that directory, and those of its includes, join the
    search."""
    state.reader.enter(os.path.dirname(path))
    if real in active or real not in state.texts or state.replays >= _MAX_EXPANSIONS:
        return
    state.replays += 1
    for line in state.texts[real]:
        card = INCLUDE_CARD_RE.match(line)
        reference = "" if card is None else card.group(2).strip().strip("\"'")
        if not reference or "$" in reference:
            continue
        hit = state.reader.include(reference, os.path.dirname(path))
        if hit is not None and os.path.isfile(hit):
            _replay(hit, os.path.realpath(hit), state, active | {real})
            state.reader.finish(hit)


def _lines_of(path: str, real: str, state: IncludeState) -> list[str] | None:
    """The logical lines this use of ``path`` adds, or ``None`` for none. Each
    distinct file is read once, however often it is used."""
    use = (real, state.scope[-1])
    if real in state.active or use in state.done or len(state.done) >= _MAX_EXPANSIONS:
        return None
    if real not in state.texts:
        if len(state.seen) >= _MAX_INCLUDE_FILES:
            return None
        state.seen[real] = path
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                state.texts[real] = _logical_lines(handle.read())
        except OSError:
            state.texts[real] = []
    state.done.add(use)
    return state.texts[real]
