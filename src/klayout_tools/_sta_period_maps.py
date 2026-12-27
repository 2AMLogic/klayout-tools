"""Per-corner clock period maps for ``klt sta`` (issue #5240).

A ``constraints.clocks[].period_ns`` (or the single-clock shorthand's
period, or a ``constraints.virtual_clocks[].period_ns`` -- issue #10192) may
be a ``{corner: period}`` map instead of a scalar, valid only with
``pdk.corners`` and with keys equal to those corner names exactly. The
optional duty cycle declared next to a period (``duty_pct`` on a clock
entry, ``clock_duty_pct`` for the shorthand -- issue #11013) follows the
same rule.
Split out of ``post_route_sta.py`` to respect the per-file size ratchet.
Validation raises the shared ``PostRouteStaError``.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ._jsonnum import is_finite_number
from .post_route_sta_errors import PostRouteStaError

#: A per-clock value (a period, or a duty cycle) that is either one number
#: for every corner or a ``{corner: number}`` map under ``pdk.corners``.
CornerValue = float | dict[str, float]

#: The two per-clock fields that may be a per-corner ``{corner: value}`` map.
_MAPPED_FIELDS = ("period_ns", "duty_pct")


def _period_number(value: Any, where: str) -> float:
    if not is_finite_number(value):
        raise PostRouteStaError(f"{where} must be a positive number")
    if value <= 0:
        raise PostRouteStaError(f"{where} must be greater than zero")
    return float(value)


def validate_period(period: Any, where: str, field: str = "period_ns") -> CornerValue:
    """Validate one clock period: a positive number, or a non-empty
    ``{corner: positive number}`` map (``where`` is the entry's path in the
    request, ``field`` the key name -- ``clock_period_ns`` for the shorthand)."""
    if not isinstance(period, dict):
        return _period_number(period, f"{where}.{field}")
    if not period:
        raise PostRouteStaError(
            f"{where}.{field} corner map must name at least one corner"
        )
    return {
        corner: _period_number(value, f"{where}.{field}['{corner}']")
        for corner, value in period.items()
    }


def _duty_number(value: Any, where: str) -> float:
    if not is_finite_number(value):
        raise PostRouteStaError(f"{where} must be a number strictly between 0 and 100")
    if not 0 < value < 100:
        raise PostRouteStaError(f"{where} must be strictly between 0 and 100")
    return float(value)


def validate_duty(duty: Any, where: str, field: str = "duty_pct") -> CornerValue | None:
    """Validate one declared duty cycle (issue #11013): the clock's high time
    as a percentage of its period -- a finite number strictly between 0 and
    100, or, like :func:`validate_period`, a non-empty ``{corner: value}``
    map for :func:`check_period_maps` to check against ``pdk.corners``.
    ``None`` (omitted or ``null``) is returned unchanged: that clock keeps
    the engine's 50 % default."""
    if duty is None:
        return None
    if not isinstance(duty, dict):
        return _duty_number(duty, f"{where}.{field}")
    if not duty:
        raise PostRouteStaError(
            f"{where}.{field} corner map must name at least one corner"
        )
    return {
        corner: _duty_number(value, f"{where}.{field}['{corner}']")
        for corner, value in duty.items()
    }


def shorthand_duty(constraints: dict[str, Any]) -> CornerValue | None:
    """``constraints.clock_duty_pct`` (issue #11013), the single-clock
    shorthand's duty; ``None`` when the field is omitted or ``null``."""
    return validate_duty(
        constraints.get("clock_duty_pct"), "request.constraints", "clock_duty_pct"
    )


def with_duty(
    clock: dict[str, Any], entry: dict[str, Any], where: str
) -> dict[str, Any]:
    """``clock`` plus the request entry's optional ``duty_pct`` (issue #11013)
    when it declares one; ``clock`` itself otherwise, so an undeclared duty
    adds no key to the clock's dict or to the response echo built from it."""
    duty = validate_duty(entry.get("duty_pct"), where)
    return {**clock, "duty_pct": duty} if duty is not None else clock


def _secondary_clocks(clock_extras: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every declared clock after the primary: the ``clocks`` port clocks,
    then the ``virtual_clocks`` entries (issue #10192)."""
    extras = clock_extras or {}
    return [*extras.get("clocks", []), *extras.get("virtual_clocks", [])]


def _corner_maps(
    clock_port: str,
    clock_period_ns: Any,
    clock_duty_pct: Any,
    clock_extras: dict[str, Any] | None,
) -> list[tuple[str, dict[str, float]]]:
    """``(where, {corner: value})`` for every declared per-corner map, the
    primary clock's period and duty first, then each secondary clock's in
    declaration order."""
    maps: list[tuple[str, dict[str, float]]] = []
    primary = f"request.constraints.clocks (clock '{clock_port}')"
    primary_values = (clock_period_ns, clock_duty_pct)
    for field, value in zip(_MAPPED_FIELDS, primary_values, strict=True):
        if isinstance(value, dict):
            maps.append((f"{primary}.{field}", value))
    for clock in _secondary_clocks(clock_extras):
        list_name = "clocks" if "port" in clock else "virtual_clocks"
        name = clock.get("port", clock.get("name"))
        for field in _MAPPED_FIELDS:
            value = clock.get(field)
            if isinstance(value, dict):
                maps.append(
                    (
                        f"request.constraints.{list_name} (clock '{name}').{field}",
                        value,
                    )
                )
    return maps


def check_corner_map(
    where: str, mapping: dict[str, Any], requested_corners: list[str] | None
) -> None:
    """The rule every ``{corner: value}`` map of a ``klt sta`` request shares
    (a period or duty here, an I/O delay bound in :mod:`._sta_io_delay_clock`
    -- issue #11280): valid only with ``pdk.corners``, and its keys must equal
    those corner names exactly."""
    if requested_corners is None:
        raise PostRouteStaError(
            f"{where} is a per-corner map, which requires request.pdk.corners"
        )
    missing = [c for c in requested_corners if c not in mapping]
    extra = sorted(set(mapping) - set(requested_corners))
    if missing or extra:
        detail = []
        if missing:
            detail.append("missing corner(s): " + ", ".join(missing))
        if extra:
            detail.append("unknown corner(s): " + ", ".join(extra))
        raise PostRouteStaError(
            f"{where} keys must equal request.pdk.corners exactly ({'; '.join(detail)})"
        )


def check_period_maps(
    clock_period_ns: Any,
    clock_extras: dict[str, Any] | None,
    clock_port: str,
    requested_corners: list[str] | None,
    clock_duty_pct: Any = None,
) -> None:
    """A corner-keyed ``period_ns`` (or ``duty_pct``, issue #11013) map is
    valid only with ``pdk.corners``, and its keys must equal those corner
    names exactly (:func:`check_corner_map`)."""
    for where, mapping in _corner_maps(
        clock_port, clock_period_ns, clock_duty_pct, clock_extras
    ):
        check_corner_map(where, mapping, requested_corners)


def _at_corner(clock: dict[str, Any], corner: str | None) -> dict[str, Any]:
    """One declared clock with its per-corner ``period_ns`` / ``duty_pct``
    maps resolved."""
    return {
        **clock,
        **{
            field: clock[field][corner]
            for field in _MAPPED_FIELDS
            if isinstance(clock.get(field), dict)
        },
    }


class CornerClocks(NamedTuple):
    """One corner's resolved clock declarations (:func:`clock_period_for_corner`):
    the primary clock's period and duty as scalars, the secondary clocks with
    their maps resolved, and the response fields a per-corner map adds."""

    period_ns: float
    duty_pct: float | None
    extras: dict[str, Any] | None
    response_fields: dict[str, Any]


def clock_period_for_corner(
    corner: str | None,
    clock_port: str,
    clock_period_ns: Any,
    clock_extras: dict[str, Any] | None,
    clock_duty_pct: Any,
) -> CornerClocks:
    """Resolve every per-corner map to a scalar for one corner's session.
    ``response_fields`` carries that corner's ``clock_targets`` echo only when
    a period or duty map is in play."""
    mapped = bool(
        _corner_maps(clock_port, clock_period_ns, clock_duty_pct, clock_extras)
    )
    if isinstance(clock_period_ns, dict):
        clock_period_ns = clock_period_ns[corner]
    if isinstance(clock_duty_pct, dict):
        clock_duty_pct = clock_duty_pct[corner]
    if mapped and clock_extras:
        resolved: dict[str, Any] = {
            field: [_at_corner(c, corner) for c in clock_extras[field]]
            for field in ("clocks", "virtual_clocks")
            if field in clock_extras
        }
        clock_extras = {**clock_extras, **resolved}
    fields = (
        {
            "clock_targets": clock_targets(
                clock_port, clock_period_ns, clock_extras, clock_duty_pct
            )
        }
        if mapped
        else {}
    )
    return CornerClocks(clock_period_ns, clock_duty_pct, clock_extras, fields)


def clock_targets(
    clock_port: str,
    clock_period_ns: CornerValue,
    clock_extras: dict[str, Any] | None,
    clock_duty_pct: CornerValue | None = None,
) -> dict[str, Any]:
    """The response's additive ``clock_targets`` echo (issue #4241): every
    port clock applied (primary first), the asynchronous groups, and -- only
    when the request declared any (issue #10192) -- the ``virtual_clocks``.
    A clock that declared a duty cycle carries it as ``duty_pct`` (issue
    #11013), in the map form when per-corner."""
    clocks = [{"port": clock_port, "period_ns": clock_period_ns}]
    if clock_duty_pct is not None:
        clocks[0]["duty_pct"] = clock_duty_pct
    targets: dict[str, Any] = {"clocks": clocks, "clock_groups": []}
    if clock_extras:
        clocks += clock_extras["clocks"]
        targets["clock_groups"] = clock_extras["groups"]
        if clock_extras.get("virtual_clocks"):
            targets["virtual_clocks"] = [
                dict(c) for c in clock_extras["virtual_clocks"]
            ]
    return targets
