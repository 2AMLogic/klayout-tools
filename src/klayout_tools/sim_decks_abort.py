"""A timestep abort ngspice reported inside a deck unit (issue #12487).

In ``-b`` mode ngspice carries on to the next command of a ``.control`` block
after an analysis aborts. A unit whose transient gave up with ``doAnalyses:
TRAN:  Timestep too small`` therefore exits 0 when a later analysis
completes, and it passed with ``diagnostics: []``: only its raw streams said
that one of its analyses has no results past the abort.

:func:`diagnostic` reads those streams once the engine is gone and describes
the abort on the unit's own row, under the code a corner report uses for the
same engine line. It is evidence only. A deck unit is graded on how its
process ended, so the entry rides on a ``pass``, an ``error`` or a
``timeout`` alike and changes none of them.
"""

from __future__ import annotations

import math
import re
from typing import Any

from .sim_homotopy import without_title_echoes

#: The diagnostic's code -- a corner report's, for the same engine line.
CODE = "timestep_too_small"

#: ngspice's abort report to the end of its line, e.g. ``doAnalyses: TRAN:
#: Timestep too small; time = 1e-09, timestep = 1.25e-23: trouble with node
#: "x"``. The analysis name is optional. The letter case is the engine's own:
#: the deck and what it prints are the caller's, and ngspice 47 echoes the
#: title on a deck's first line lowercased. The pattern starts with a literal
#: so a large transcript is searched, not matched position by position;
#: whether a hit starts its line is :func:`_starts_line`'s to say.
_ABORT_RE = re.compile(rb"doAnalyses:[ \t]*(?:\w+:[ \t]*)?Timestep too small[^\r\n]*")

#: Characters of the first abort line quoted in ``message``.
_QUOTED_CHARS = 400


def _starts_line(raw: bytes, start: int) -> bool:
    """Whether only blanks lie between ``start`` and the start of its line.

    A bare carriage return starts a line too: ngspice 47 ends each
    ``Reference value`` progress record with one, so on a stream that carries
    both the abort report follows a record with no newline between them.
    """
    while start and raw[start - 1] in b" \t":
        start -= 1
    return not start or raw[start - 1] in b"\r\n"


def _seconds(text: str | None) -> float | None:
    """A matched number, ``None`` when absent or too large for a float: the
    deck can print the line itself, and JSON has no infinity."""
    value = float(text) if text is not None else None
    return value if value is not None and math.isfinite(value) else None


def diagnostic(*streams: bytes) -> dict[str, Any] | None:
    """Describe the timestep aborts in a caller-owned deck's raw ``streams``.

    ``occurrences`` counts the abort lines over all ``streams``, the deck's
    own title left out (:func:`sim_homotopy.without_title_echoes`).
    ``time_s``, ``timestep_s`` and ``node`` are read from the first of them
    in stream order by the corner classifier's own pattern, and each is
    ``None`` when that line does not carry it as a finite value. ``None`` when
    no stream holds an abort line.
    """
    lines: list[bytes] = []
    for raw in streams:
        found = [
            match[0]
            for match in _ABORT_RE.finditer(raw)
            if _starts_line(raw, match.start())
        ]
        lines += without_title_echoes(found, raw)
    if not lines:
        return None
    # The corner runner's module: needed only once there is a line to read.
    from .sim import _TIMESTEP_TOO_SMALL_RE

    count = len(lines)
    first = lines[0].decode("utf-8", errors="replace")
    fields = _TIMESTEP_TOO_SMALL_RE.search(first)
    assert fields is not None  # the abort line holds the phrase it is matched on
    time_s = _seconds(fields["time"])
    timestep_s = _seconds(fields["timestep"])
    node = fields["node"]
    detail = f" at time = {time_s:g} s" if time_s is not None else ""
    if node is not None:
        detail += f' (trouble with node "{node}")'
    if detail and count > 1:
        detail = f", the first{detail}"
    return {
        "severity": "error",
        "code": CODE,
        "time_s": time_s,
        "timestep_s": timestep_s,
        "node": node,
        "occurrences": count,
        "message": f"ngspice aborted {count} analys{'e' if count > 1 else 'i'}s "
        f"with a timestep too small{detail}; an aborted analysis has no results "
        "past its abort, and the unit's status reports only how the engine "
        f"exited (engine log: {first[:_QUOTED_CHARS]})",
    }
