"""Verify the sweep grid in a capture-only ngspice DC corner."""

from __future__ import annotations

import math
import re

from . import _spice_number, sim_raw

DATA_ROWS_RE = re.compile(r"No\. of Data Rows\s*:\s*(\d+)", re.IGNORECASE)

#: ngspice advances a swept source by ``value += step`` and keeps each point
#: until it passes ``stop`` by more than this absolute slack, so a step that
#: lands on ``stop`` with accumulated rounding still yields its last point
#: (ngspice 47 keeps a 2.22e-13 overshoot and drops a 1e-12 one).
_END_SLACK = 2.22e-13

#: The first rawfile variable of a ``DC transfer characteristic`` plot, by the
#: first letter of the swept name (which fixes the device type in ngspice).
#: A ``temp`` sweep has its own variable whatever its case (ngspice 47).
_AXIS_BY_PREFIX = {"v": "v(v-sweep)", "i": "i(i-sweep)", "r": "res-sweep"}
_TEMP_AXIS = "temp-sweep"

_Sweep = tuple[str, float, float, float]


def _parse_sweep(name: str, bounds: list[str]) -> _Sweep:
    """``(axis, start, stop, step)`` of one literal sweep."""
    axis = (
        _TEMP_AXIS if name.lower() == "temp" else _AXIS_BY_PREFIX.get(name[:1].lower())
    )
    start, stop, step = (_spice_number.parse(token) for token in bounds)
    if axis is None or start is None or stop is None or step is None or step == 0:
        raise ValueError("unrecognized sweep")
    if not all(map(math.isfinite, (start, stop, step))):
        raise ValueError("invalid bounds")
    return axis, start, stop, step


def _parse_args(args: str) -> tuple[_Sweep, _Sweep | None]:
    """``(inner, outer)`` sweeps of a ``dc`` deck line: ngspice varies the
    first source fastest, and that inner one is the rawfile's sweep variable."""
    tokens = args.split()
    if len(tokens) not in (4, 8):
        raise ValueError("unrecognized sweep")
    inner = _parse_sweep(tokens[0], tokens[1:4])
    outer = _parse_sweep(tokens[4], tokens[5:8]) if len(tokens) == 8 else None
    return inner, outer


def _within(value: float, stop: float, step: float) -> bool:
    """Whether ngspice's recurrence still emits ``value``."""
    return value <= stop + _END_SLACK if step > 0 else value >= stop - _END_SLACK


def _on_grid(value: float, expected: float, step: float) -> bool:
    # Allow ASCII rounding without accepting a neighboring grid point.
    tolerance = min(1e-9 * max(abs(expected), abs(step)), abs(step) / 4)
    return math.isclose(value, expected, rel_tol=1e-15, abs_tol=tolerance)


def _consume_pass(axis: list[float], offset: int, sweep: _Sweep) -> int | None:
    """Points of one complete inner sweep starting at ``offset``, or ``None``
    when the axis diverges from the grid or ends inside it."""
    _, start, stop, step = sweep
    expected, count = start, 0
    while offset + count < len(axis) and _within(expected, stop, step):
        if not _on_grid(axis[offset + count], expected, step):
            break
        expected += step
        count += 1
    return count if count and not _within(expected, stop, step) else None


def _pass_count(sweep: _Sweep, cap: int) -> int:
    """Inner passes a complete outer sweep runs, stopping at ``cap``."""
    _, start, stop, step = sweep
    expected, count = start, 0
    while count < cap and _within(expected, stop, step):
        expected += step
        count += 1
    return count


def complete(raw_path: str, args: str, log_text: str | None) -> bool:
    """True only for a decoded DC plot covering the whole requested sweep grid."""
    try:
        inner, outer = _parse_args(args)
        raw = sim_raw.read_complex_ascii_rawfile(raw_path)
        if raw.plotname.lower() != "dc transfer characteristic" or raw.names[:1] != [
            inner[0]
        ]:
            return False
        sweep = raw.column(0)
        if not sweep or any(value.imag for value in sweep):
            return False
        axis = [value.real for value in sweep]
        if any(
            int(count) != len(axis) for count in DATA_ROWS_RE.findall(log_text or "")
        ):
            return False
        offset = passes = 0
        while offset < len(axis):
            count = _consume_pass(axis, offset, inner)
            if count is None:
                return False
            offset, passes = offset + count, passes + 1
        return passes == (_pass_count(outer, len(axis) + 1) if outer else 1)
    except (ValueError, OverflowError):
        # Malformed rawfiles and extents for which no grid can be established.
        return False
