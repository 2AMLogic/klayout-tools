"""Transient reductions over literal or first-crossing time bounds.

Two literal bounds expand to the original .meas card. Event bounds stay on
the wire so each corner can resolve them against its own transient samples.
"""

from __future__ import annotations

import bisect
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import sim_crossings, sim_measurement_kind, sim_supply_relative
from ._jsonnum import is_finite_number
from .sim_corner_point import CornerPoint
from .sim_crossings_signal import let_rhs
from .sim_errors import SimError
from .sim_forms import other_forms, validate_exclusive_form
from .sim_window import (
    resolve_sample_window,
    validate_window_inside_tran,
    value_at,
    window_bound,
)

_KEYS = {"reduce", "of", "from", "to"}
_REDUCTIONS = ("min", "max", "avg", "rms", "pp")
_EVENT_KEYS = {"when", "crosses", "edge", "after"}
_BOUNDS = ("from", "to")


def is_windowed(spec: dict[str, Any]) -> bool:
    return spec.get("windowed") is not None


def validate_form_exclusive(spec: dict[str, Any]) -> bool:
    return validate_exclusive_form(
        spec, "windowed", other_forms("windowed"), _validate_body
    )


def _declared(measurements: Any) -> list[dict[str, Any]]:
    if not isinstance(measurements, list):
        return []
    return [
        spec for spec in measurements if isinstance(spec, dict) and is_windowed(spec)
    ]


def _events(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Event bounds in the same order for deck emission and rawfile reading."""
    return {k: body[k] for k in _BOUNDS if isinstance(body.get(k), dict)}


def uses_event_bounds(request: dict[str, Any]) -> bool:
    return any(
        isinstance(spec["windowed"], dict) and _events(spec["windowed"])
        for spec in _declared(request.get("measurements"))
    )


def _validate_event(name: str, key: str, event: dict[str, Any]) -> None:
    label = f"measurement '{name}': windowed.{key}"
    unknown = event.keys() - _EVENT_KEYS
    if unknown:
        raise SimError(f"{label} has unknown key '{min(unknown)}'")
    signal = event.get("when")
    if (
        not isinstance(signal, str)
        or not signal.strip()
        or re.search(r"[\r\n\x00<>`;]", signal)
    ):
        raise SimError(
            f"{label}.when requires a single-line vector expression without "
            "redirection, semicolons or backticks"
        )
    level = event.get("crosses")
    if sim_supply_relative.is_supply_relative(level):
        try:
            sim_supply_relative.validate(level, f"{label}.crosses")
        except sim_supply_relative.SupplyRelativeError as exc:
            raise SimError(str(exc)) from exc
    elif not is_finite_number(level):
        raise SimError(f"{label}.crosses requires a finite number or a supply fraction")
    if event.get("edge", "rise") not in sim_crossings.CROSSING_EDGES:
        raise SimError(f"{label}.edge must be one of {sim_crossings.CROSSING_EDGES}")
    if (
        "after" in event
        and window_bound(name, event, "after", form=f"windowed.{key}") is None
    ):
        raise SimError(f"{label}.after must be a time in seconds")


def _validate_bounds(name: str, body: dict[str, Any]) -> None:
    events = _events(body)
    if events and re.search(r"[<>`;]", body["of"]):
        raise SimError(
            f"measurement '{name}': windowed.of cannot contain redirection, "
            "semicolons or backticks in an event window"
        )
    literals = {}
    for key in _BOUNDS:
        if key in events:
            _validate_event(name, key, events[key])
            continue
        time = window_bound(name, body, key, form="windowed")
        if time is None:
            raise SimError(
                f"measurement '{name}': windowed.{key} requires a time or event"
            )
        literals[key] = time
    if not events and literals["from"] >= literals["to"]:
        raise SimError(f"measurement '{name}': windowed requires from < to")


def _validate_body(name: Any, spec: dict[str, Any]) -> None:
    label = f"measurement '{name}': windowed"
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise SimError(f"{label} requires a measurement identifier")
    body = spec["windowed"]
    if not isinstance(body, dict):
        raise SimError(f"{label} must be an object")
    unknown = body.keys() - _KEYS
    if unknown:
        raise SimError(f"{label} has unknown key '{min(unknown)}'")
    missing = _KEYS - body.keys()
    if missing:
        raise SimError(f"{label} requires '{min(missing)}'")
    reduction = body["reduce"]
    if reduction not in _REDUCTIONS:
        raise SimError(f"{label}.reduce must be one of {', '.join(_REDUCTIONS)}")
    expr = body["of"]
    if (
        not isinstance(expr, str)
        or not expr.strip()
        or re.search(r"""['"{}\r\n\x00]""", expr)
    ):
        raise SimError(
            f"{label}.of requires a single-line expression without quotes or braces"
        )
    _validate_bounds(name, body)


def _expand_one(spec: dict[str, Any]) -> dict[str, Any]:
    validate_form_exclusive(spec)
    body = spec["windowed"]
    if _events(body):
        return spec
    expression = body["of"].strip()
    expanded = {key: value for key, value in spec.items() if key != "windowed"}
    expanded["spice"] = (
        f".meas tran {spec['name']} {body['reduce'].upper()} par('{expression}') "
        f"FROM={str(body['from']).strip()} TO={str(body['to']).strip()}"
    )
    return expanded


def _step_measurements(steps: Any) -> list[dict[str, Any]]:
    if not isinstance(steps, list):
        return []
    return [
        spec
        for step in steps
        if isinstance(step, dict)
        for spec in _declared(step.get("measurements"))
    ]


def _explicit_save_set(options: Any) -> list[str]:
    if not isinstance(options, dict):
        return []
    declared = []
    if options.get("save_mode") == "netlist":
        declared.append('options.save_mode "netlist"')
    if "save_vectors" in options:
        declared.append("options.save_vectors")
    return declared


def _plain_reduction(body: Any) -> str:
    """The .meas keyword for the entry's own reduction, so the remedy card
    grades the same quantity. The save-set refusal runs before body validation,
    so an unusable ``reduce`` falls back to a placeholder."""
    reduction = body.get("reduce") if isinstance(body, dict) else None
    if isinstance(reduction, str) and reduction in _REDUCTIONS:
        return reduction.upper()
    return "<REDUCE>"


def _explicit_save_refusal(spec: dict[str, Any], declared: list[str]) -> SimError:
    name = spec.get("name")
    if isinstance(spec.get("windowed"), dict) and _events(spec["windowed"]):
        return SimError(
            f"measurement '{name}': windowed cannot be combined with "
            f"{' and '.join(declared)}: use the default save all to retain "
            "the expression and event signals"
        )
    keyword = _plain_reduction(spec.get("windowed"))
    return SimError(
        f"measurement '{name}': windowed cannot be combined with "
        f"{' and '.join(declared)}: the expanded par('...') card reads an "
        "ngspice-generated helper vector (v(pa_NN)) whose name the request "
        "cannot state, so the explicit save set leaves it out and the "
        "measurement errors on every corner -- omit options.save_mode / "
        "options.save_vectors (the default save all keeps the helper vector), "
        "or expose the expression as a named node in the netlist (a "
        "behavioral B source plus a .save v(<node>) card) and grade it with a "
        f"plain .meas tran <name> {keyword} v(<node>) FROM=<from> TO=<to> card "
        "(keep the entry's own reduction and window)"
    )


def expand_windowed(request: dict[str, Any]) -> dict[str, Any]:
    """Expand only literal windows. Keep untouched requests by identity."""
    entries = _declared(request.get("measurements"))
    steps = request.get("analysis_steps")
    if steps is not None:
        unsupported = entries or _step_measurements(steps)
        if unsupported:
            raise SimError(
                f"measurement '{unsupported[0].get('name')}': "
                "windowed is not supported with analysis_steps"
            )
    if not entries:
        return request
    if request.get("engine") == "xyce":
        raise SimError(
            f"measurement '{entries[0].get('name')}': windowed requires ngspice"
        )
    explicit = _explicit_save_set(request.get("options"))
    if explicit:
        raise _explicit_save_refusal(entries[0], explicit)
    measurements = [
        _expand_one(spec) if isinstance(spec, dict) and is_windowed(spec) else spec
        for spec in request["measurements"]
    ]
    analysis = request.get("analysis")
    if not isinstance(analysis, dict):
        analysis = {}
    sim_measurement_kind.require_analysis_kind(
        entries,
        analysis,
        form="windowed",
        required="tran",
        explanation="reduces a transient expression",
    )
    validate_window_inside_tran(entries, analysis, form="windowed")
    return {**request, "measurements": measurements}


def _level(name: str, key: str, event: dict[str, Any], supply: dict[str, Any]) -> float:
    level = event["crosses"]
    if not sim_supply_relative.is_supply_relative(level):
        return float(level)
    field = f"measurement '{name}': windowed.{key}.crosses"
    try:
        resolved = sim_supply_relative.resolve(level, field, supply)
    except sim_supply_relative.SupplyRelativeError as exc:
        raise SimError(str(exc)) from exc
    if not math.isfinite(resolved):
        raise SimError(f"{field} must resolve to a finite level")
    return resolved


def validate_corners(
    measurements: list[dict[str, Any]], points: list[CornerPoint]
) -> None:
    """Check supply keys and any shorter per-corner transient before dispatch."""
    entries = _declared(measurements)
    if not entries:
        return
    for point in points:
        if args := point.analysis_args:
            validate_window_inside_tran(entries, {"args": args}, form="windowed")
        for spec in entries:
            for key, event in _events(spec["windowed"]).items():
                _level(spec["name"], key, event, point.supply_v)


def clear_stale(measurements: list[dict[str, Any]], corner_dir: str) -> None:
    """A failed write in a reused artifact directory must not read an old run."""
    for index in range(len(_declared(measurements))):
        path = sim_measurement_kind.rawfile_path(corner_dir, "windowed", index)
        Path(path).unlink(missing_ok=True)


def control_lines(measurements: list[dict[str, Any]], corner_dir: str) -> list[str]:
    """Write the expression and both event signals on the same time grid."""
    lines = []
    for index, spec in enumerate(_declared(measurements)):
        body = spec["windowed"]
        signals = {"of": body["of"]}
        signals.update({key: event["when"] for key, event in _events(body).items()})
        vectors = []
        for key, signal in signals.items():
            vector = f"__klt_window_{index}_{key}"
            lines.append(f"let {vector} = {let_rhs(signal.strip())}")
            vectors.append(vector)
        path = sim_measurement_kind.rawfile_path(corner_dir, "windowed", index)
        # ngspice pads a shorter vector with zeros on write. That could
        # invent a falling crossing or silently lower a minimum.
        full_length = " and ".join(f"(length({v}) eq length(time))" for v in vectors)
        lines.extend([f"if {full_length}", f"write {path} {' '.join(vectors)}", "end"])
    return lines


@dataclass
class WindowOutcome:
    value: float | None = None
    start: float | None = None
    stop: float | None = None
    error: str | None = None
    unreached: str | None = None

    def report(self) -> dict[str, Any]:
        return {"from": self.start, "to": self.stop}


def _reduce(
    reduction: str, scale: list[float], values: list[float], start: float, stop: float
) -> float:
    """Clip to the interpolated edges and integrate the piecewise linear signal.

    Over a segment with endpoint values a and b, the mean square is
    (a² + ab + b²) / 3. Weight segments by duration on the adaptive grid.
    """
    first, last = bisect.bisect_right(scale, start), bisect.bisect_left(scale, stop)
    samples = [
        value_at(scale, values, start),
        *values[first:last],
        value_at(scale, values, stop),
    ]
    if reduction == "min":
        return min(samples)
    if reduction == "max":
        return max(samples)
    if reduction == "pp":
        return max(samples) - min(samples)
    times = [start, *scale[first:last], stop]
    area = 0.0
    for i in range(1, len(times)):
        a, b = samples[i - 1], samples[i]
        mean = (a + b) / 2 if reduction == "avg" else (a * a + a * b + b * b) / 3
        area += mean * (times[i] - times[i - 1])
    mean = area / (stop - start)
    return mean if reduction == "avg" else math.sqrt(mean)


def _resolve_bound(
    name: str,
    body: dict[str, Any],
    key: str,
    scale: list[float],
    signals: dict[str, list[float]],
    supply: dict[str, Any],
) -> float | None:
    if key not in signals:
        return window_bound(name, body, key, form="windowed")
    event = body[key]
    series = sim_crossings.find_crossings(
        scale,
        signals[key],
        _level(name, key, event, supply),
        edge=event.get("edge", "rise"),
        start=window_bound(name, event, "after", form=f"windowed.{key}"),
        max_count=1,
    )
    return series.times[0] if series.times else None


def _extract_one(
    spec: dict[str, Any], path: str, supply: dict[str, Any]
) -> WindowOutcome:
    name, body = spec["name"], spec["windowed"]
    label = f"measurement '{name}': windowed"
    events = _events(body)
    columns, error = sim_measurement_kind.read_real_columns(
        path,
        name=name,
        columns=2 + len(events),
        missing_error=f"{label} requires a full transient vector for of and each when",
        empty_error=f"{label} has missing vectors or no samples",
        rawfile_label="windowed rawfile",
    )
    if columns is None:
        return WindowOutcome(error=error)
    scale, values, *event_columns = columns
    if len(scale) < 2 or not all(
        math.isfinite(x) for column in columns for x in column
    ):
        return WindowOutcome(
            error=f"{label} requires at least two finite samples per signal"
        )
    signals = dict(zip(events, event_columns, strict=True))
    bounds = {}
    for key in _BOUNDS:
        time = _resolve_bound(name, body, key, scale, signals, supply)
        if time is None:
            return WindowOutcome(
                unreached=f"{label}.{key} target not reached ({events[key]!r})"
            )
        bounds[key] = time
    lo, hi, error = resolve_sample_window(
        scale, len(scale), start=bounds["from"], stop=bounds["to"]
    )
    if error:
        return WindowOutcome(error=f"{label}: {error}")
    value = _reduce(body["reduce"], scale, values, lo, hi)
    if not math.isfinite(value):
        return WindowOutcome(error=f"{label} reduction is not finite")
    return WindowOutcome(value=value, start=lo, stop=hi)


def extract_corner(
    measurements: list[dict[str, Any]], corner_dir: str, supply: dict[str, Any]
) -> dict[int, WindowOutcome]:
    return sim_measurement_kind.extract_indexed(
        measurements,
        corner_dir,
        prefix="windowed",
        predicate=is_windowed,
        extractor=sim_measurement_kind.discard_on_success(
            lambda spec, path: _extract_one(spec, path, supply)
        ),
    )


# A development runner may share the first release segment but only accept
# literal bounds. Ask its own parser before launching the user's deck.
WORKER_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -f "$probe/deck.spice" "$probe/probe.json"; rmdir "$probe"' EXIT
    echo 'V1 out 0 1' > "$probe/deck.spice" || exit 1
    cat > "$probe/probe.json" <<'KLT_WINDOWED_PROBE' || exit 1
{"netlist":"deck.spice","analysis":{"kind":"tran","args":"1n 4n"},
 "measurements":[{"name":"peak","on_unreached":"null","windowed":{
 "reduce":"max","of":"v(out)","from":0,"to":{"when":"v(out)","crosses":0.5}}}]}
KLT_WINDOWED_PROBE
    klt sim "$probe/probe.json" --backend local --dry-run --format json
)"""
