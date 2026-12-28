"""Corner-local transient transition times between fractions of measured levels."""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from typing import Any

from . import sim_crossings, sim_cycle_mean, sim_measurement_kind, sim_raw, sim_window
from ._jsonnum import is_finite_number
from .sim_crossings_signal import let_rhs
from .sim_errors import SimError
from .sim_forms import other_forms, validate_exclusive_form

_WINDOW_KEYS = frozenset({"from", "to"})
_KEYS = _WINDOW_KEYS | {
    "signal",
    "edge",
    "start_level",
    "end_level",
    "fractions",
    "level_tol",
}
_DEFAULT_FRACTIONS = (0.1, 0.9)
_DEFAULT_TOL = 0.01


def is_transition(spec: dict[str, Any]) -> bool:
    return sim_measurement_kind.declares(spec, "transition")


def transition_measurements(specs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [spec for spec in specs if is_transition(spec)]


def _window(name: str, body: dict[str, Any], key: str) -> tuple[float, float]:
    window: Any = body
    path = "transition"
    if key != "edge":
        path += f".{key}"
        window = body.get(key)
        sim_measurement_kind.validate_form_object(
            name,
            window,
            form=path,
            allowed_keys=_WINDOW_KEYS,
            example='{"from": "1n", "to": "2n"}',
        )
    start = sim_window.window_bound(name, window, "from", form=path)
    stop = sim_window.window_bound(name, window, "to", form=path)
    if start is None or stop is None or start >= stop:
        raise SimError(
            f"measurement '{name}': {path} requires from < to (got {start!r}, {stop!r})"
        )
    return start, stop


def _validate(name: str, spec: dict[str, Any]) -> None:
    if spec.get("optional") is True:
        raise SimError(f"measurement '{name}': optional is unsupported on 'transition'")
    body = spec["transition"]
    sim_measurement_kind.validate_form_object(
        name,
        body,
        form="transition",
        allowed_keys=_KEYS,
        example='{"signal": "v(out)", "edge": "rise", "from": 1, "to": 2, '
        '"start_level": {"from": 0, "to": 1}, "end_level": {"from": 2, "to": 3}}',
    )
    signal = body.get("signal")
    if (
        not isinstance(signal, str)
        or not signal.strip()
        or "\n" in signal
        or "\r" in signal
    ):
        raise SimError(
            f"measurement '{name}': transition.signal requires a single-line "
            "vector expression"
        )
    if body.get("edge") not in ("rise", "fall"):
        raise SimError(
            f"measurement '{name}': transition.edge requires 'rise' or 'fall'"
        )
    first = _window(name, body, "start_level")
    edge = _window(name, body, "edge")
    last = _window(name, body, "end_level")
    if first[1] > edge[0] or last[0] < edge[1]:
        raise SimError(
            f"measurement '{name}': transition.start_level {first} must precede "
            f"the edge window {edge}, and end_level {last} must follow it"
        )
    if "fractions" in body:
        fractions = body["fractions"]
        if not (
            isinstance(fractions, list)
            and len(fractions) == 2
            and all(is_finite_number(f) for f in fractions)
            and 0 < fractions[0] < fractions[1] < 1
        ):
            raise SimError(
                f"measurement '{name}': transition.fractions requires two increasing "
                f"numbers strictly between 0 and 1 (got {fractions!r})"
            )
    tol = body.get("level_tol", _DEFAULT_TOL)
    if not is_finite_number(tol) or tol < 0:
        raise SimError(
            f"measurement '{name}': transition.level_tol must be finite and "
            f"nonnegative (got {tol!r})"
        )


def validate_form_exclusive(spec: dict[str, Any]) -> bool:
    return validate_exclusive_form(
        spec, "transition", other_forms("transition"), _validate
    )


def validate_context(specs: list[dict[str, Any]], analysis: dict[str, Any]) -> None:
    declared = transition_measurements(specs)
    if declared:
        sim_measurement_kind.require_analysis_kind(
            declared,
            analysis,
            form="transition",
            required="tran",
            explanation="measures elapsed time across a transient edge",
        )


def control_lines(specs: list[dict[str, Any]], corner_dir: str) -> list[str]:
    lines = []
    for index, spec in enumerate(transition_measurements(specs)):
        vector = f"__klt_transition_{index}"
        path = sim_measurement_kind.rawfile_path(corner_dir, "transition", index)
        lines.append(f"let {vector} = {let_rhs(spec['transition']['signal'])}")
        lines.append(f"write {path} {vector}")
    return lines


@dataclass
class TransitionOutcome:
    value: float | None = None
    details: dict[str, Any] = field(default_factory=dict)
    code: str | None = None
    error: str | None = None

    def report(self) -> dict[str, Any]:
        return self.details


class _ReductionError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = f"transition_{code}"


def _samples(
    scale: list[float], values: list[float], window: tuple[float, float], key: str
) -> tuple[list[float], list[float]]:
    """Include both bracketing samples for interpolation. At the edge window's
    exact left endpoint, keep the arriving segment to count a crossing there."""
    start, stop = window
    _, _, error = sim_window.resolve_sample_window(
        scale, len(scale), start=start, stop=stop
    )
    if error:
        raise _ReductionError("window_outside", f"{key} {window}: {error}")
    left = bisect.bisect_left if key == "edge" else bisect.bisect_right
    low = max(left(scale, start) - 1, 0)
    high = min(bisect.bisect_left(scale, stop) + 1, len(scale))
    for i in range(low, high):
        if not math.isfinite(values[i]):
            raise _ReductionError(
                "vector_missing", f"{key} sample {i} at {scale[i]} s is {values[i]}"
            )
    return scale[low:high], values[low:high]


def _level(
    scale: list[float], values: list[float], window: tuple[float, float], key: str
) -> tuple[float, float]:
    times, signal = _samples(scale, values, window, key)
    start, stop = window
    # Only interior knots and the two interpolated endpoints can be extrema.
    knots = signal[bisect.bisect_right(times, start) : bisect.bisect_left(times, stop)]
    knots.extend(sim_window.value_at(times, signal, t) for t in window)
    excursion = max(knots) - min(knots)
    if excursion == 0:
        # Integrating a constant on different grids can introduce a tiny
        # fictitious swing between two identical plateaus.
        return knots[0], 0.0
    return sim_cycle_mean.time_weighted_mean(times, signal, start, stop), excursion


def _crossing(
    times: list[float],
    signal: list[float],
    threshold: float,
    edge: str,
    window: tuple[float, float],
) -> float:
    found = sim_crossings.find_crossings(
        times,
        signal,
        threshold,
        edge="either",
        start=window[0],
        stop=window[1],
        max_count=2,
    )
    if found.total != 1 or found.edges[0] != edge:
        code = "threshold_ambiguous" if found.total else "threshold_not_reached"
        raise _ReductionError(
            code,
            f"threshold {threshold} has {found.total} crossings in {window} s "
            f"(directions {found.edges}, times {found.times}, expected one {edge})",
        )
    return found.times[0]


def _reduce(
    spec: dict[str, Any], scale: list[float], values: list[float]
) -> TransitionOutcome:
    name, body = spec["name"], spec["transition"]
    for i, t in enumerate(scale):
        if not math.isfinite(t) or (i and t <= scale[i - 1]):
            raise _ReductionError(
                "vector_missing", f"invalid transient time {t} s at sample {i}"
            )
    start, start_excursion = _level(
        scale, values, _window(name, body, "start_level"), "start_level"
    )
    end, end_excursion = _level(
        scale, values, _window(name, body, "end_level"), "end_level"
    )
    swing = end - start
    edge = body["edge"]
    if not math.isfinite(swing) or swing == 0 or (swing > 0) != (edge == "rise"):
        raise _ReductionError(
            "no_swing", f"levels {start} to {end} give swing {swing} for a {edge}"
        )
    allowed = body.get("level_tol", _DEFAULT_TOL) * abs(swing)
    if max(start_excursion, end_excursion) > allowed:
        raise _ReductionError(
            "level_unsettled",
            f"start/end excursions {start_excursion}, {end_excursion} "
            f"exceed the allowed {allowed} for swing {swing}",
        )
    thresholds = [start + f * swing for f in body.get("fractions", _DEFAULT_FRACTIONS)]
    window = _window(name, body, "edge")
    times, signal = _samples(scale, values, window, "edge")
    crossings = [_crossing(times, signal, v, edge, window) for v in thresholds]
    elapsed = crossings[1] - crossings[0]
    if not (math.isfinite(elapsed) and elapsed > 0):
        raise _ReductionError(
            "threshold_ambiguous",
            f"thresholds {thresholds} have unordered crossing times {crossings} s",
        )
    return TransitionOutcome(
        elapsed,
        {
            "start_level": start,
            "end_level": end,
            "start_excursion": start_excursion,
            "end_excursion": end_excursion,
            "thresholds": thresholds,
            "crossing_times": crossings,
        },
    )


def _extract_one(spec: dict[str, Any], path: str) -> TransitionOutcome:
    try:
        raw = sim_raw.read_complex_ascii_rawfile(path)
        if len(raw.names) < 2 or not raw.points:
            raise sim_raw.RawFileError(
                f"expected time and signal, got {len(raw.names)} columns "
                f"and {len(raw.points)} samples"
            )
        # A directional edge requires a real signal. A non-real sample is
        # invalid if one of the requested windows needs it.
        times = [p[0].real if p[0].imag == 0 else math.nan for p in raw.points]
        values = [p[1].real if p[1].imag == 0 else math.nan for p in raw.points]
        return _reduce(spec, times, values)
    except (sim_raw.RawFileError, _ReductionError) as exc:
        code = (
            exc.code
            if isinstance(exc, _ReductionError)
            else "transition_vector_missing"
        )
        signal = spec["transition"]["signal"]
        message = f"measurement '{spec['name']}', signal {signal!r}: {exc}"
        return TransitionOutcome(code=code, error=message)


def extract_corner_transitions(
    specs: list[dict[str, Any]], corner_dir: str
) -> dict[int, TransitionOutcome]:
    return sim_measurement_kind.extract_indexed(
        specs,
        corner_dir,
        prefix="transition",
        predicate=is_transition,
        extractor=sim_measurement_kind.discard_on_success(_extract_one),
    )
