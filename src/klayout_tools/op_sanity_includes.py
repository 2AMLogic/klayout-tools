"""Include expansion for the operating-point lint (issue #10657).

Split out of :mod:`klayout_tools.op_sanity` to keep that file under the
per-file size ratchet. Each ``.include``/``.inc`` card names the file ngspice
loads for it, through the shared
:class:`klayout_tools.sim_include_reader.ClosureReader`; a card this host
cannot follow is dropped, never raised: the structural lint does not fail a
run over an include.
"""

from __future__ import annotations

import os
import re

from ._spice_text import logical_lines as _logical_lines
from .sim_include_reader import ClosureReader

#: Hard cap on the number of files one netlist may pull in through ``.include``.
_MAX_INCLUDE_FILES = 64

INCLUDE_CARD_RE = re.compile(r"^\.(include|inc)\s+(.+)$", re.IGNORECASE)


class IncludedLine(str):
    """A logical line that came from an ``.include``d file."""


class IncludeState:
    """Files one parse read, and ngspice's search so far (:class:`ClosureReader`)."""

    __slots__ = ("seen", "base_dir", "reader")

    def __init__(self, base_dir: str | None) -> None:
        self.seen: dict[str, str] = {}  # real path -> path as included
        self.base_dir = base_dir
        self.reader = ClosureReader()


def expand_includes(
    lines: list[str], base_dir: str | None, state: IncludeState
) -> list[str]:
    """Replace each resolvable ``.include``/``.inc`` card with the logical
    lines of the file it names, recursively -- the file ngspice loads, from
    the directories it read first (issue #10657). A reference that is unresolved,
    uses a ``$VAR``, or would exceed the file cap is dropped rather than failing
    -- the structural lint never assumes more than it can read."""
    out: list[str] = []
    if base_dir is not None:
        state.reader.enter(base_dir)  # ngspice opens the carrying file
    for line in lines:
        card = INCLUDE_CARD_RE.match(line)
        if card is None:
            out.append(line)
            continue
        if base_dir is None:
            continue
        reference = card.group(2).strip().strip("\"'")
        path = None if "$" in reference else state.reader.include(reference, base_dir)
        if path is None or not os.path.isfile(path):
            continue
        real = os.path.realpath(path)
        if real in state.seen or len(state.seen) >= _MAX_INCLUDE_FILES:
            state.reader.finish(path)  # ngspice reads it, cap or no cap
            continue
        state.seen[real] = path
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        included = expand_includes(_logical_lines(text), os.path.dirname(path), state)
        out.extend(IncludedLine(entry) for entry in included)
        state.reader.finish(path)
    return out
