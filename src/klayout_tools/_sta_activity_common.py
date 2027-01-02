"""What the VCD and SAIF readers behind ``klt sta``'s activity file share
(issue #12032). An FST (issue #12585) is read as the VCD it converts to.

Both reduce a file to per-bit switching statistics for the signals at or below
one DUT scope. Signal names are relative to that scope, joined with ``/``
(``n1``, ``d[0]``, ``u1/Y``), with Verilog escape backslashes removed -- the
same canonical form :mod:`._sta_activity_file` gives the design's own names.

Parsing happens here, not in OpenSTA's ``read_vcd`` / ``read_saif``, because
those annotate only ports and ``instance/PIN`` names: a net recorded by its
net name alone is silently skipped.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

#: Nanoseconds per VCD/SAIF time unit.
_UNIT_NS = {"s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1.0, "ps": 1e-3, "fs": 1e-6}

#: How many scope paths a "scope not found" error lists.
_SCOPE_SAMPLE = 8


class ActivityFileError(ValueError):
    """The file is malformed, or holds nothing usable under the scope."""


@dataclass(frozen=True)
class FileActivity:
    """What one activity file says about the signals under the DUT scope."""

    format: str  # "vcd", "saif" or "fst"
    duration_ns: float
    #: canonical relative name -> (toggles per ns, fraction of time at 1).
    #: A signal that never took a known 0/1 value is absent.
    signals: dict[str, tuple[float, float]]
    #: The clock signal's period in the file; ``None`` when not measurable.
    clock_period_ns: float | None
    clock_toggles: int = 0

    def clock_matches(self, period_ns: float) -> bool | None:
        """Whether the file's clock ran at ``period_ns``; ``None`` if unknown.

        A VCD or FST has the edge times, so its period is compared directly
        (0.1 %).
        A SAIF has only a toggle count over a duration, which one truncated
        edge at the window boundary moves by one.
        """
        if self.clock_period_ns is None:
            return None
        if self.format == "saif":
            expected = 2 * self.duration_ns / period_ns
            return abs(self.clock_toggles - expected) <= 1 + 1e-6
        return abs(self.clock_period_ns - period_ns) <= 1e-3 * period_ns


def canonical_name(name: str) -> str:
    """A signal or design name without Verilog/SAIF escape backslashes."""
    return name.replace("\\", "")


def scope_parts(scope: str) -> tuple[str, ...]:
    """``tb/dut`` as ``("tb", "dut")``."""
    return tuple(canonical_name(part) for part in scope.split("/") if part)


def flat_signals(
    records: Iterable[tuple[str, tuple[float, float] | None]],
) -> dict[str, tuple[float, float]]:
    """``{name: statistics}`` of the records that took a 0 or 1 value.

    A name is its components joined with ``/`` (a bus bit's index in ``[]``),
    so an escaped identifier such as ``\\u/Y `` reads the same as ``Y`` in
    instance ``u``. Records that agree are one signal declared twice (an
    alias, or a SAIF ``NET`` and ``PORT`` entry). Records that differ,
    including one that was never 0 or 1 (``None``), are an error: whichever
    was kept would be applied to both.
    """
    merged: dict[str, tuple[float, float] | None] = {}
    for name, stats in records:
        if merged.setdefault(name, stats) != stats:
            raise ActivityFileError(
                f"'{name}' names two signals with different activity (an "
                "escaped name containing '/' or '[' reads the same as a "
                "hierarchical or bus-bit name)"
            )
    return {name: stats for name, stats in merged.items() if stats is not None}


def scope_missing(scope: tuple[str, ...], seen: Iterable[tuple[str, ...]]) -> str:
    names = ["/".join(path) for path in seen]
    listed = ", ".join(names[:_SCOPE_SAMPLE]) or "none"
    if len(names) > _SCOPE_SAMPLE:
        listed += f", ... ({len(names)} in all)"
    return f"scope '{'/'.join(scope)}' is not in the file (scopes: {listed})"


def timescale_ns(text: str) -> float:
    """``1ns`` / ``100 ps`` as nanoseconds per time step."""
    match = re.fullmatch(r"\s*(\d+)\s*([a-z]+)\s*", text)
    if not match or match[2] not in _UNIT_NS or int(match[1]) <= 0:
        raise ActivityFileError(f"unsupported timescale {text.strip()!r}")
    return int(match[1]) * _UNIT_NS[match[2]]
