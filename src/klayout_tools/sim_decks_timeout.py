"""A deck unit's own ``timeout`` diagnostic and the transcript observation
it carries when the engine left one (issue #11359).

``sim_decks._spawn_engine`` reports a unit killed at its ``timeout_s`` with
one ``timeout`` diagnostic: the wall-clock budget and the fact that both raw
streams are preserved. The caller then had to open ``stdout.bin`` to learn
how far the engine had come. ngspice 47 in ``-b`` mode prints a complete
``Reference value :  <t>\\r`` record on stdout every so often during a
transient, so the bytes the kill preserved hold the most recent observation.
:func:`observe` reads them back and puts the last complete valid one on that
diagnostic: ``observed_reference_s`` (seconds) and a sentence in ``message``.

The number is a transcript observation and nothing more. A buffered or silent
engine may have advanced farther than its last flushed record (ngspice 46
printed nothing periodic in the cases #4867 and #5008 investigated), and a
deck with several analyses prints the records of whichever was running. A
record the kill cut off -- no line terminator after the number -- is not an
observation: with two complete records and a truncated third, the second is
reported. Absent or unusable evidence (a banner-only stream, a truncated-only
record, a malformed or non-finite value) leaves the diagnostic exactly as it
was, with no ``observed_reference_s``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from typing import Any

#: The diagnostic's code -- the deck unit's ``timeout`` as before #11359.
CODE = "timeout"

#: One complete ``Reference value`` record as ngspice 47 prints it in ``-b``
#: mode: the keyword, a colon, an ASCII decimal number and the line
#: terminator (a bare carriage return) that makes it complete. Worked on the
#: raw bytes, so a non-UTF-8 transcript is no obstacle; a value that is not
#: a plain decimal never matches and is never a candidate.
_RECORD = re.compile(
    rb"Reference value[ \t]*:[ \t]*"
    rb"([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)[ \t]*[\r\n]"
)

#: Appended to the diagnostic's message, ``format``ted with the value in
#: seconds. It says what the number is and, twice over, what it is not.
_OBSERVATION = (
    "; last complete 'Reference value' in stdout: {:.5e} s -- a transcript "
    "observation, not where the engine stopped: a buffered or silent engine "
    "may have advanced farther, and a deck can contain multiple analyses"
)


def unit_budget_s(unit: dict[str, Any]) -> float:
    """The most wall time one planned unit may take: its engine's
    ``timeout_s``, plus its reducer's own when it declares one (#12336)."""
    reduce = unit.get("reduce")
    return unit["timeout_s"] + (reduce["timeout_s"] if reduce else 0)


def diagnostic(timeout_s: float) -> tuple[str, str]:
    """The ``timeout`` diagnostic's code and message for a unit killed at
    ``timeout_s`` seconds: the wall budget and the preserved streams."""
    return (
        CODE,
        f"ngspice did not complete within {timeout_s:g}s, killed -- partial "
        "streams preserved",
    )


def last_reference_s(stdout: bytes | None) -> float | None:
    """The last complete valid ``Reference value`` on ``stdout``, in
    seconds, else ``None``: the last record that ended with a line
    terminator and whose value is a finite number."""
    observed: float | None = None
    for match in _RECORD.finditer(stdout or b""):
        value = float(match.group(1))
        if math.isfinite(value):
            observed = value
    return observed


def observe(diagnostics: Sequence[dict[str, Any]], stdout: bytes | None) -> None:
    """Put the last observed reference value on the unit's ``timeout``
    diagnostic -- ``observed_reference_s`` and the message sentence -- when
    ``stdout`` holds one; leave every diagnostic alone otherwise."""
    observed = last_reference_s(stdout)
    if observed is None:
        return
    for entry in diagnostics:
        if entry.get("code") == CODE:
            entry["message"] += _OBSERVATION.format(observed)
            entry["observed_reference_s"] = observed
