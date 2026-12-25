"""Per-corner clock period maps for ``klt sta`` (issue #5240).

A ``constraints.clocks[].period_ns`` (or the single-clock shorthand's
period, or a ``constraints.virtual_clocks[].period_ns`` -- issue #10192) may
be a ``{corner: period}`` map instead of a scalar, valid only with
``pdk.corners`` and with keys equal to those corner names exactly.
Split out of ``post_route_sta.py`` to respect the per-file size ratchet.
Validation raises the shared ``PostRouteStaError``.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from .post_route_sta_errors import PostRouteStaError


def _period_number(value: Any, where: str) -> float:
    if not is_finite_number(value):
        raise PostRouteStaError(f"{where} must be a positive number")
    if value <= 0:
        raise PostRouteStaError(f"{where} must be greater than zero")
    return float(value)


def validate_period(
    period: Any, where: str, field: str = "period_ns"
) -> float | dict[str, float]:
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


def _secondary_clocks(clock_extras: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Every declared clock after the primary: the ``clocks`` port clocks,
    then the ``virtual_clocks`` entries (issue #10192)."""
    extras = clock_extras or {}
    return [*extras.get("clocks", []), *extras.get("virtual_clocks", [])]


def has_period_maps(clock_period_ns: Any, clock_extras: dict[str, Any] | None) -> bool:
    return isinstance(clock_period_ns, dict) or any(
        isinstance(c["period_ns"], dict) for c in _secondary_clocks(clock_extras)
    )


def _period_maps(
    clock_port: str, clock_period_ns: Any, clock_extras: dict[str, Any] | None
) -> list[tuple[str, dict[str, float]]]:
    """``(where, {corner: period})`` for every declared clock whose period is
    a per-corner map, primary first."""
    maps: list[tuple[str, dict[str, float]]] = []
    if isinstance(clock_period_ns, dict):
        maps.append(
            (
                f"request.constraints.clocks (clock '{clock_port}').period_ns",
                clock_period_ns,
            )
        )
    for clock in _secondary_clocks(clock_extras):
        if isinstance(clock["period_ns"], dict):
            field = "clocks" if "port" in clock else "virtual_clocks"
            name = clock.get("port", clock.get("name"))
            maps.append(
                (
                    f"request.constraints.{field} (clock '{name}').period_ns",
                    clock["period_ns"],
                )
            )
    return maps


def check_period_maps(
    clock_period_ns: Any,
    clock_extras: dict[str, Any] | None,
    clock_port: str,
    requested_corners: list[str] | None,
) -> None:
    """A corner-keyed ``period_ns`` map is valid only with ``pdk.corners``,
    and its keys must equal those corner names exactly."""
    for where, mapping in _period_maps(clock_port, clock_period_ns, clock_extras):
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
                f"{where} keys must equal request.pdk.corners exactly "
                f"({'; '.join(detail)})"
            )


def _at_corner(clock: dict[str, Any], corner: str | None) -> dict[str, Any]:
    """One declared clock with its per-corner ``period_ns`` map resolved."""
    period = clock["period_ns"]
    return {**clock, "period_ns": period[corner]} if isinstance(period, dict) else clock


def clock_period_for_corner(
    corner: str | None,
    clock_port: str,
    clock_period_ns: Any,
    clock_extras: dict[str, Any] | None,
) -> tuple[float, dict[str, Any] | None, dict[str, Any]]:
    """Resolve per-corner period maps to scalars for one corner's session.

    Returns ``(period, extras, extra_response_fields)``; the last carries the
    corner's ``clock_targets`` echo only when a period map is in play."""
    mapped = has_period_maps(clock_period_ns, clock_extras)
    if isinstance(clock_period_ns, dict):
        clock_period_ns = clock_period_ns[corner]
    if mapped and clock_extras:
        resolved: dict[str, Any] = {
            field: [_at_corner(c, corner) for c in clock_extras[field]]
            for field in ("clocks", "virtual_clocks")
            if field in clock_extras
        }
        clock_extras = {**clock_extras, **resolved}
    fields = (
        {"clock_targets": clock_targets(clock_port, clock_period_ns, clock_extras)}
        if mapped
        else {}
    )
    return clock_period_ns, clock_extras, fields


def clock_targets(
    clock_port: str,
    clock_period_ns: float | dict[str, float],
    clock_extras: dict[str, Any] | None,
) -> dict[str, Any]:
    """The response's additive ``clock_targets`` echo (issue #4241): every
    port clock applied (primary first), the asynchronous groups, and -- only
    when the request declared any (issue #10192) -- the ``virtual_clocks``."""
    clocks = [{"port": clock_port, "period_ns": clock_period_ns}]
    targets: dict[str, Any] = {"clocks": clocks, "clock_groups": []}
    if clock_extras:
        clocks += clock_extras["clocks"]
        targets["clock_groups"] = clock_extras["groups"]
        if clock_extras.get("virtual_clocks"):
            targets["virtual_clocks"] = [
                dict(c) for c in clock_extras["virtual_clocks"]
            ]
    return targets
