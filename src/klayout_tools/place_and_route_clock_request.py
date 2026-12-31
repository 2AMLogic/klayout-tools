"""Request validation for ``klt place-and-route``'s clock constraints: the
single-clock shorthand (``clock_port`` / ``clock_period_ns``, and issue
#11014's ``clock_duty_pct``), the ``constraints.clocks`` root list with its
asynchronous ``clock_groups``, and -- in ``klt sta``'s shape, so the two verbs
accept the same request -- ``generated_clocks``, the per-port I/O delays and
the boundary data constraints (:mod:`klayout_tools.place_and_route_boundary`).
Every refusal is this verb's own request error naming the field, raised before
OpenROAD launches.

Split out of ``place_and_route_clock.py`` to respect the per-file size
ratchet; the validated result is that module's :class:`ClockConstraints`.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from . import _sta_generated_clocks as _generated
from ._jsonnum import is_finite_number
from ._sta_clock_domains import clock_fall_ns
from ._sta_clock_uncertainty import validate_clock_uncertainty
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_boundary import (
    BOUNDARY_CONSTRAINT_KEYS,
    validate_boundary_constraints,
)
from .place_and_route_clock import ClockConstraints
from .place_and_route_io_delays import validate_io_delays
from .post_route_sta_errors import PostRouteStaError

#: The ``request.constraints`` keys :func:`validate_clock_constraints` reads.
CLOCK_CONSTRAINT_KEYS = frozenset(
    {
        "clock_port",
        "clock_period_ns",
        "clock_duty_pct",
        "clocks",
        "clock_groups",
        "generated_clocks",
        "input_delays",
        "output_delays",
        "clock_uncertainty_ns",
        *BOUNDARY_CONSTRAINT_KEYS,
    }
)


def _period(value: Any, field: str) -> float:
    if not is_finite_number(value) or value <= 0:
        raise PlaceAndRouteError(
            f"{field} must be a positive number (finite nanoseconds)"
        )
    return float(value)


def _duty(value: Any, period_ns: float, field: str) -> float | None:
    """Validate a scalar duty and its falling edge against the clock period."""
    if value is None:
        return None
    if not is_finite_number(value) or not 0 < value < 100:
        raise PlaceAndRouteError(f"{field} must be a number strictly between 0 and 100")
    duty_pct = float(value)
    try:
        clock_fall_ns(period_ns, duty_pct, field)
    except PostRouteStaError as exc:
        raise PlaceAndRouteError(str(exc)) from exc
    return duty_pct


def _root(entry: Any, where: str) -> tuple[str, float, float | None]:
    if not isinstance(entry, dict):
        raise PlaceAndRouteError(f"{where} must be a {{port, period_ns}} object")
    if unknown := entry.keys() - {"port", "period_ns", "duty_pct"}:
        raise PlaceAndRouteError(
            f"{where} has unknown field(s): {', '.join(sorted(unknown))}"
        )
    port = entry.get("port")
    if not isinstance(port, str) or not port.strip():
        raise PlaceAndRouteError(f"{where}.port must be a non-empty string")
    period = _period(entry.get("period_ns"), f"{where}.period_ns")
    return port, period, _duty(entry.get("duty_pct"), period, f"{where}.duty_pct")


def _groups(raw: Any, ports: set[str]) -> tuple[tuple[str, ...], ...]:
    if not isinstance(raw, list) or len(raw) < 2:
        raise PlaceAndRouteError(
            "request.constraints.clock_groups needs at least two groups"
        )
    groups = []
    for i, group in enumerate(raw):
        field = f"request.constraints.clock_groups[{i}]"
        if not isinstance(group, list) or not group:
            raise PlaceAndRouteError(f"{field} must be a non-empty array")
        for port in group:
            if not isinstance(port, str) or port not in ports:
                raise PlaceAndRouteError(f"{field} names an undeclared clock: {port!r}")
        groups.append(tuple(dict.fromkeys(group)))
    return tuple(groups)


def _validate_root_list(constraints: dict[str, Any]) -> ClockConstraints:
    if mixed := constraints.keys() & {"clock_port", "clock_period_ns"}:
        raise PlaceAndRouteError(
            "request.constraints.clocks cannot be combined with "
            + ", ".join(sorted(mixed))
        )
    if constraints.get("clock_duty_pct") is not None:
        raise PlaceAndRouteError(
            "request.constraints.clocks cannot be combined with clock_duty_pct "
            "-- declare the duty on the clocks entry itself (duty_pct)"
        )
    raw = constraints["clocks"]
    if not isinstance(raw, list) or not raw:
        raise PlaceAndRouteError("request.constraints.clocks must be a non-empty array")
    roots: list[tuple[str, float, float | None]] = []
    seen: set[str] = set()
    for i, entry in enumerate(raw):
        field = f"request.constraints.clocks[{i}]"
        port, period, duty = _root(entry, field)
        if port in seen:
            raise PlaceAndRouteError(f"{field}.port {port!r} is listed more than once")
        seen.add(port)
        roots.append((port, period, duty))
    (port, period, duty), *secondary = roots
    groups = (
        _groups(constraints["clock_groups"], seen)
        if "clock_groups" in constraints
        else ()
    )
    return ClockConstraints(
        port, period, tuple(secondary), duty_pct=duty, groups=groups
    )


def _validate_scalar_clock(constraints: dict[str, Any]) -> ClockConstraints:
    port = constraints.get("clock_port")
    raw_period = constraints.get("clock_period_ns")
    raw_duty = constraints.get("clock_duty_pct")
    duty_field = "request.constraints.clock_duty_pct"
    if raw_duty is not None and raw_period is None:
        raise PlaceAndRouteError(
            f"{duty_field} requires request.constraints.clock_period_ns"
        )
    if port is None and raw_period is None:
        return ClockConstraints()
    if port is not None and not (isinstance(port, str) and port.strip()):
        raise PlaceAndRouteError(
            "request.constraints.clock_port must be a non-empty string"
        )
    period = _period(raw_period, "request.constraints.clock_period_ns")
    return ClockConstraints(port, period, duty_pct=_duty(raw_duty, period, duty_field))


def _generated_clocks(
    constraints: dict[str, Any], ports: tuple[str, ...]
) -> tuple[dict[str, Any], ...]:
    """``klt sta``'s own validation and shape (:mod:`_sta_generated_clocks`),
    surfaced as this verb's request error. A ``port`` target is ``klt
    sta``'s alone (issue #10193): here a generated clock is a CTS root at a
    linked pin."""
    try:
        return tuple(_generated.validate(constraints, ports, port_targets=False))
    except PostRouteStaError as exc:
        raise PlaceAndRouteError(str(exc)) from exc


def _uncertainty(
    constraints: dict[str, Any], period_ns: float | None
) -> dict[str, float | None] | None:
    """``klt sta``'s own validation of ``clock_uncertainty_ns`` (issue
    #12204), surfaced as this verb's request error naming the field."""
    try:
        uncertainty = validate_clock_uncertainty(constraints)
    except PostRouteStaError as exc:
        raise PlaceAndRouteError(f"request.{exc}") from exc
    if uncertainty is not None and period_ns is None:
        raise PlaceAndRouteError(
            "request.constraints.clock_uncertainty_ns requires "
            "request.constraints.clocks or clock_period_ns "
            "-- set_clock_uncertainty applies to a named clock"
        )
    return uncertainty


def validate_clock_constraints(constraints: dict[str, Any]) -> ClockConstraints:
    if "clock_groups" in constraints and "clocks" not in constraints:
        raise PlaceAndRouteError(
            "request.constraints.clock_groups requires constraints.clocks"
        )
    clocks = (
        _validate_root_list(constraints)
        if "clocks" in constraints
        else _validate_scalar_clock(constraints)
    )
    generated = _generated_clocks(constraints, clocks.ports)
    clocks = replace(clocks, generated=generated) if generated else clocks
    input_delays, output_delays = validate_io_delays(constraints, clocks)
    return replace(
        clocks,
        input_delays=input_delays,
        output_delays=output_delays,
        boundary=validate_boundary_constraints(constraints, clocks.ports),
        uncertainty=_uncertainty(constraints, clocks.period_ns),
    )
