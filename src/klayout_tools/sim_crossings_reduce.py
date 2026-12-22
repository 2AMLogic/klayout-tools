"""Period / cycle-to-cycle / TIE / pulse-width reductions over a crossing-time
series (#56, #9115).

Pure functions over the interpolated ``times`` that
:mod:`klayout_tools.sim_crossings` already extracts; requested through the
optional ``crossings.reduce`` list and returned as ``crossings.reductions``.

Definitions (stated once; ``docs/cli/sim.md`` mirrors them), with ``t`` the
returned crossing times and ``k`` = 1 for ``edge`` ``rise``/``fall`` or 2 for
``either`` (one full cycle spans two edges):

- ``period[i] = t[i+k] - t[i]``; reported as ``n``, ``mean``, ``std``
  (**population** standard deviation, divisor ``n``), ``min``, ``max``.
- ``cycle_to_cycle[i] = period[i+1] - period[i]``; reported as ``n``, ``rms``,
  ``peak`` (largest absolute value).
- ``tie[i] = t[i] - (a + b*i)`` with ``(a, b)`` the least-squares line over
  every returned crossing; reported as ``n``, ``rms``, ``peak_to_peak`` and
  ``fit_period = k*b`` (the fitted full-cycle period).
- ``pulse_width`` (#9115) is the duration of each maximal run of samples
  strictly above the level (``edge`` ``rise``) or strictly below it
  (``fall``), linearly interpolated where it opens and closes and clipped to
  the ``from``/``to`` window; reported as ``n``, ``min``, ``max`` and
  ``mean`` over the positive-duration pulses. The returned edge list cannot
  yield it -- it carries no opposite polarity, no starting state and no
  edges past ``max`` -- so :func:`pulse_widths` walks the raw samples.

A reduction without enough crossings is reported as ``{"omitted": "<reason>"}``,
never zeros. ``pulse_width`` is the exception that is not an error when
there is nothing to reduce: no excursion is a gradeable answer,
``{"n": 0, "min": None, "max": 0, "mean": None}``.
"""

from __future__ import annotations

import bisect
import math
from typing import Any

from . import sim_window
from .sim_errors import SimError

#: The ``crossings.reduce`` names, in report order.
REDUCTIONS = ("period", "cycle_to_cycle", "tie", "pulse_width")

#: The ``crossings.value_from`` selectors (issue #6913): which reduction the
#: entry's graded ``value`` reads instead of the crossing count. A closed
#: vocabulary -- an arbitrary dotted path into ``reductions`` is refused.
VALUE_FROM = ("period.mean", "frequency", "pulse_width.max")

#: The pulse-width reduction (issue #9115) and the selector that grades its
#: maximum, in seconds.
PULSE_WIDTH = "pulse_width"
PULSE_WIDTH_MAX = "pulse_width.max"

#: The reduction each selector grades, and so has computed on its entry.
_SELECTED_BY = {
    "period.mean": "period",
    "frequency": "period",
    PULSE_WIDTH_MAX: PULSE_WIDTH,
}

#: Reason token a ``value_from`` entry's ``measurement`` diagnostic leads
#: with when the selected reduction cannot be computed (too few edges in
#: the window), per the ``[<reason>]`` convention of ``sim_cycle_mean``.
INSUFFICIENT_EDGES_CODE = "crossings_insufficient_edges"


def validate_reduce(name: Any, reduce: Any) -> None:
    if reduce is None:
        return
    if not isinstance(reduce, list) or not all(isinstance(r, str) for r in reduce):
        raise SimError(
            f"measurement '{name}': crossings.reduce must be a list of "
            f"names drawn from {list(REDUCTIONS)} (got {reduce!r})"
        )
    unknown = sorted(set(reduce) - set(REDUCTIONS))
    if unknown:
        raise SimError(
            f"measurement '{name}': unknown crossings.reduce name(s) "
            f"{unknown}; allowed: {list(REDUCTIONS)}"
        )


def validate_value_from(name: Any, value_from: Any) -> None:
    """Refuse, before any run, a ``crossings.value_from`` that is not one of
    :data:`VALUE_FROM` -- by name, so a typo cannot silently grade counts."""
    if value_from is None:
        return
    if not isinstance(value_from, str) or value_from not in VALUE_FROM:
        raise SimError(
            f"measurement '{name}': crossings.value_from must be one of "
            f"{list(VALUE_FROM)} (got {value_from!r}) -- it selects the "
            "reduction the entry's value grades instead of the crossing "
            "count (seconds for 'period.mean' and 'pulse_width.max', Hz for "
            "'frequency')"
        )


def validate_pulse_width_edge(name: Any, body: dict[str, Any], edge: str) -> None:
    """Refuse ``pulse_width`` under ``edge: "either"`` (issue #9115): that
    edge alternates the excursions above and below the level, so it names no
    single side whose time could be measured."""
    if edge == "either" and requests_pulse_width(body):
        raise SimError(
            f"measurement '{name}': crossings 'pulse_width' measures the time "
            "spent on one side of the level, which crossings.edge 'either' "
            "does not name -- use 'rise' (time strictly above the level) or "
            "'fall' (time strictly below it)"
        )


def requests_pulse_width(body: dict[str, Any]) -> bool:
    """Whether a ``crossings`` body asks for the ``pulse_width`` reduction,
    through its ``reduce`` list or through the ``pulse_width.max`` selector."""
    reduce = body.get("reduce")
    in_reduce = isinstance(reduce, list) and PULSE_WIDTH in reduce
    return in_reduce or body.get("value_from") == PULSE_WIDTH_MAX


def pulse_width_measurements(measurements_spec: list[Any]) -> list[dict[str, Any]]:
    """The ``measurements[]`` entries whose ``crossings`` asks for
    ``pulse_width`` -- the finder the batch runner-feature detector uses."""
    return [
        spec
        for spec in measurements_spec
        if isinstance(spec, dict)
        and isinstance(spec.get("crossings"), dict)
        and requests_pulse_width(spec["crossings"])
    ]


def graded_value_from(
    name: Any, reductions: dict[str, Any] | None, value_from: str
) -> tuple[float | None, str | None]:
    """The value a ``value_from`` selector grades: ``period.mean`` is the
    mean period in seconds, ``frequency`` is ``1 / period.mean`` in Hz, and
    ``pulse_width.max`` the longest excursion in seconds (#9115). Returns
    ``(value, None)``, or ``(None, message)`` -- for the period selectors,
    leading the ``[crossings_insufficient_edges]`` token -- when the
    selected reduction was omitted (too few edges in the window), so the
    entry is an error, never a small number."""
    if value_from == PULSE_WIDTH_MAX:
        return _graded_pulse_width(name, reductions)
    period = (reductions or {}).get("period")
    if not isinstance(period, dict) or "omitted" in period:
        reason = period["omitted"] if isinstance(period, dict) else "was not computed"
        return None, (
            f"[{INSUFFICIENT_EDGES_CODE}] measurement '{name}': "
            f"crossings.period {reason} -- too few edges in the window to "
            f"grade value_from {value_from!r}; widen the crossings.from/to "
            "window or drop value_from to grade the edge count"
        )
    mean = float(period["mean"])
    return (mean if value_from == "period.mean" else 1.0 / mean), None


def _graded_pulse_width(
    name: Any, reductions: dict[str, Any] | None
) -> tuple[float | None, str | None]:
    """``reductions.pulse_width.max`` in seconds. A missing reduction is an
    error message without a stable token: the corner code always computes
    it, so this only names a caller that asked without the samples."""
    pulse_width = (reductions or {}).get(PULSE_WIDTH)
    if not isinstance(pulse_width, dict) or "omitted" in pulse_width:
        reason = (
            pulse_width["omitted"]
            if isinstance(pulse_width, dict)
            else "was not computed"
        )
        return None, (
            f"measurement '{name}': crossings.pulse_width {reason} -- cannot "
            f"grade value_from {PULSE_WIDTH_MAX!r}"
        )
    return float(pulse_width["max"]), None


# --------------------------------------------------------------------------- #
# Pulse width: excursions of the raw samples, not of the returned edge list
# --------------------------------------------------------------------------- #


def _interpolate(
    scale: list[float], values: list[float], index: int, level: float
) -> float:
    t0, t1 = scale[index - 1], scale[index]
    y0, y1 = values[index - 1], values[index]
    if level == y0:
        return t0
    if level == y1:
        return t1
    # y1 != y0 is guaranteed by the caller: `_segment_direction`'s strict
    # inequality, or one endpoint of the segment on the selected side and
    # the other off it.
    return t0 + (level - y0) * (t1 - t0) / (y1 - y0)


def pulse_widths(
    scale: list[float],
    values: list[float],
    level: float,
    *,
    edge: str = "rise",
    start: float | None = None,
    stop: float | None = None,
) -> tuple[list[float], str | None]:
    """Durations, in seconds, of every excursion of ``values`` onto the side
    ``edge`` names (issue #9115) -- ``rise``: strictly above ``level``,
    ``fall``: strictly below it -- linearly interpolated between samples and
    clipped to the ``[start, stop]`` window.

    An excursion is a maximal run of samples on that side, from the level
    crossing that opens it to the one that closes it; open at the first or
    the last sample, it reaches that sample. A sample exactly on the level
    is on neither side, so a span at the threshold contributes no duration
    and separates two excursions. Only positive-duration clipped widths are
    returned, in time order. The second element is the per-measurement
    error if the window misses the sampled span or the samples needed to
    determine the width are non-finite."""
    lo, hi, error = _pulse_window(scale, start, stop)
    if error is not None:
        return [], error
    if not math.isfinite(level):
        return [], "window has a non-finite resolved pulse-width level"
    # Include the samples needed to interpolate each window boundary. At an
    # exact sample time its neighbour outside the window is irrelevant.
    first = bisect.bisect_right(scale, lo) - 1
    last = bisect.bisect_left(scale, hi)
    samples = range(first, last + 1)
    for index in samples:
        if not math.isfinite(values[index]):
            return [], (
                f"window [{lo!r}, {hi!r}] s needs the non-finite signal sample "
                f"at {scale[index]!r} s to determine pulse width"
            )
    clipped = [
        (max(begin, lo), min(end, hi))
        for begin, end in _excursions(scale, values, level, edge, samples)
    ]
    return [end - begin for begin, end in clipped if end > begin], None


def _pulse_window(
    scale: list[float], start: float | None, stop: float | None
) -> tuple[float, float, str | None]:
    """The ``[start, stop]`` window of a pulse-width reduction clipped to the
    sampled span ``[scale[0], scale[-1]]``; the error is set when the two
    share no instant, so no excursion can be observed."""
    if not all(map(math.isfinite, scale)):
        return (
            0.0,
            0.0,
            "window cannot be located on a scale with non-finite sample times",
        )
    lo = scale[0] if start is None else max(start, scale[0])
    hi = scale[-1] if stop is None else min(stop, scale[-1])
    if lo <= hi:
        return lo, hi, None
    first = scale[0] if start is None else start
    last = scale[-1] if stop is None else stop
    error = (
        f"window [{first!r}, {last!r}] s lies entirely outside the sampled "
        f"time span [{scale[0]!r}, {scale[-1]!r}] s, so no excursion can be "
        "measured -- move the from/to window inside the simulated transient"
    )
    return lo, hi, error


def _excursions(
    scale: list[float], values: list[float], level: float, edge: str, samples: range
) -> list[tuple[float, float]]:
    """``(begin, end)`` of every excursion of ``values`` onto the side ``edge``
    names, unclipped and in time order: from the level crossing that opens
    it (the sample itself at the first one) to the level crossing that
    closes it (the last sample when it is still open there)."""
    spans: list[tuple[float, float]] = []
    begin: float | None = None
    for index in samples:
        value = values[index]
        on_side = value > level if edge == "rise" else value < level
        if begin is None:
            if on_side:
                begin = (
                    scale[index]
                    if index == samples.start
                    else _interpolate(scale, values, index, level)
                )
        elif not on_side:
            end = _interpolate(scale, values, index, level)
            spans.append((begin, end))
            begin = None
    if begin is not None:
        spans.append((begin, scale[samples[-1]]))
    return spans


def _pulse_width(widths: list[float]) -> dict[str, Any]:
    if not widths:
        return {"n": 0, "min": None, "max": 0.0, "mean": None}
    return {
        "n": len(widths),
        "min": min(widths),
        "max": max(widths),
        "mean": math.fsum(widths) / len(widths),
    }


# --------------------------------------------------------------------------- #
# Time-series reductions
# --------------------------------------------------------------------------- #


def _periods(times: list[float], step: int) -> list[float]:
    return [times[i + step] - times[i] for i in range(len(times) - step)]


def _period(times: list[float], step: int) -> dict[str, Any]:
    periods = _periods(times, step)
    if not periods:
        return _omitted(f"needs at least {step + 1} crossings (got {len(times)})")
    mean = math.fsum(periods) / len(periods)
    var = math.fsum((p - mean) ** 2 for p in periods) / len(periods)
    return {
        "n": len(periods),
        "mean": mean,
        "std": math.sqrt(var),
        "min": min(periods),
        "max": max(periods),
    }


def _cycle_to_cycle(times: list[float], step: int) -> dict[str, Any]:
    periods = _periods(times, step)
    if len(periods) < 2:
        return _omitted(f"needs at least {step + 2} crossings (got {len(times)})")
    diffs = [periods[i + 1] - periods[i] for i in range(len(periods) - 1)]
    return {
        "n": len(diffs),
        "rms": math.sqrt(math.fsum(d * d for d in diffs) / len(diffs)),
        "peak": max(abs(d) for d in diffs),
    }


def _tie(times: list[float], step: int) -> dict[str, Any]:
    n = len(times)
    if n < 3:
        return _omitted(f"needs at least 3 crossings (got {n})")
    mean_i = (n - 1) / 2
    mean_t = math.fsum(times) / n
    sxx = math.fsum((i - mean_i) ** 2 for i in range(n))
    slope = math.fsum((i - mean_i) * (times[i] - mean_t) for i in range(n)) / sxx
    intercept = mean_t - slope * mean_i
    resid = [times[i] - (intercept + slope * i) for i in range(n)]
    return {
        "n": n,
        "rms": math.sqrt(math.fsum(r * r for r in resid) / n),
        "peak_to_peak": max(resid) - min(resid),
        "fit_period": step * slope,
    }


def _omitted(reason: str) -> dict[str, Any]:
    return {"omitted": reason}


# --------------------------------------------------------------------------- #
# Dispatch
# --------------------------------------------------------------------------- #


def reduce_crossings(
    times: list[float],
    edge: str,
    names: list[str],
    *,
    pulse_widths: list[float] | None = None,
) -> dict[str, dict[str, Any]]:
    """``{name: reduction}`` for each requested name: the time-series
    reductions over ``times``; ``pulse_width`` over the clipped excursion
    widths :func:`pulse_widths` reads off the raw samples (asked for without
    them, it is ``omitted`` -- never a zero that would pass a limit)."""
    step = 2 if edge == "either" else 1
    funcs = {"period": _period, "cycle_to_cycle": _cycle_to_cycle, "tie": _tie}
    reductions = {
        name: funcs[name](times, step)
        for name in REDUCTIONS
        if name in names and name in funcs
    }
    if PULSE_WIDTH in names:
        reductions[PULSE_WIDTH] = (
            _omitted("needs the raw samples (pass pulse_widths)")
            if pulse_widths is None
            else _pulse_width(pulse_widths)
        )
    return reductions


def reduce_series(
    name: Any,
    body: dict[str, Any],
    *,
    times: list[float],
    scale: list[float],
    values: list[float],
    level: float,
) -> tuple[dict[str, Any] | None, str | None]:
    """``crossings.reductions`` for one transient ``crossings`` body: every
    name its ``reduce`` list asks for, plus the one its ``value_from``
    selector grades. ``(None, None)`` when it asks for none; ``(None,
    message)`` when a pulse width cannot be measured in the window.
    ``pulse_width`` is read off the raw ``scale`` / ``values``
    the corner still holds, never off ``times``."""
    edge = body.get("edge", "rise")
    value_from = body.get("value_from")
    names = set(body.get("reduce") or ())
    if value_from is not None:
        names.add(_SELECTED_BY[value_from])
    if not names:
        return None, None
    widths: list[float] | None = None
    if PULSE_WIDTH in names:
        widths, error = pulse_widths(
            scale,
            values,
            level,
            edge=edge,
            start=sim_window.window_bound(name, body, "from", form="crossings"),
            stop=sim_window.window_bound(name, body, "to", form="crossings"),
        )
        if error is not None:
            return None, f"measurement '{name}': crossings.from/to {error}"
    return (
        reduce_crossings(times, edge, sorted(names), pulse_widths=widths),
        None,
    )
