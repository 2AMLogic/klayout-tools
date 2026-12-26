"""``constraints.clock_uncertainty_ns`` validation (issue #4240), split out of
``post_route_sta.py`` to respect the per-file size ratchet (issue #2766)."""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number
from ._tcl import tcl_literal
from .post_route_sta_errors import PostRouteStaError

CLOCK_UNCERTAINTY_KEYS = ("setup_ns", "hold_ns")


def validate_clock_uncertainty(
    constraints: dict[str, Any],
) -> dict[str, float | None] | None:
    """Validate ``constraints.clock_uncertainty_ns`` (issue #4240), returning
    ``{"setup_ns": float | None, "hold_ns": float | None}`` (``None`` on a
    side means unconstrained), or ``None`` when omitted or ``null`` (no
    ``set_clock_uncertainty`` is emitted and the generated script is
    unchanged).

    The value is either a finite number ``>= 0`` (applied to setup and hold)
    or an object with the optional keys ``setup_ns`` / ``hold_ns`` (each a
    finite number ``>= 0`` or ``null``, at least one key required). Booleans,
    non-finite or negative numbers, unknown keys and any other type are
    request errors.
    """
    value = constraints.get("clock_uncertainty_ns")
    if value is None:
        return None

    def _number(number: Any, name: str) -> float:
        if not is_finite_number(number):
            raise PostRouteStaError(f"{name} must be a finite number")
        if number < 0:
            raise PostRouteStaError(f"{name} must be >= 0, got {number}")
        return float(number)

    if not isinstance(value, dict):
        scalar = _number(value, "constraints.clock_uncertainty_ns")
        return {"setup_ns": scalar, "hold_ns": scalar}
    unknown = sorted(set(value) - set(CLOCK_UNCERTAINTY_KEYS))
    if unknown:
        raise PostRouteStaError(
            "constraints.clock_uncertainty_ns has unknown key(s): "
            + ", ".join(unknown)
            + " (allowed: setup_ns, hold_ns)"
        )
    if not value:
        raise PostRouteStaError(
            "constraints.clock_uncertainty_ns must give at least one of "
            "'setup_ns' and 'hold_ns'"
        )
    return {
        key: (
            _number(value[key], f"constraints.clock_uncertainty_ns.{key}")
            if value.get(key) is not None
            else None
        )
        for key in CLOCK_UNCERTAINTY_KEYS
    }


def uncertainty_clock_names(
    clock_port: str, clock_extras: dict[str, Any] | None
) -> list[str]:
    """Every clock one session creates, in the order the session creates
    them (issue #10934): the primary port clock, the secondary
    ``constraints.clocks`` ports, the ``virtual_clocks`` and the
    ``generated_clocks`` (an explicit ``name`` or the default
    ``klt_gen_clk_<i>``). Validation keeps the four kinds disjoint, so no
    name repeats."""
    extras = clock_extras or {}
    return [
        clock_port,
        *(clock["port"] for clock in extras.get("clocks", ())),
        *(clock["name"] for clock in extras.get("virtual_clocks", ())),
        *(clock["name"] for clock in extras.get("generated_clocks", ())),
    ]


def clock_uncertainty_lines(
    clock_port: str,
    clock_uncertainty: dict[str, float | None] | None,
    clock_extras: dict[str, Any] | None = None,
) -> list[str]:
    """``set_clock_uncertainty -setup/-hold`` (issue #4240) on every clock
    the session created (issue #10934), primary first; empty when none was
    requested. Orthogonal to ``set_propagated_clock``."""
    if not clock_uncertainty:
        return []
    return [
        f"set_clock_uncertainty -{key[:-3]} {clock_uncertainty[key]!r} "
        f"[get_clocks {tcl_literal(clock)}]"  # issue #5708: literal word
        for clock in uncertainty_clock_names(clock_port, clock_extras)
        for key in CLOCK_UNCERTAINTY_KEYS
        if clock_uncertainty.get(key) is not None
    ]


def clock_uncertainty_block(
    clock_port: str,
    clock_uncertainty: dict[str, float | None] | None,
    clock_extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The ``clock_uncertainty`` response block (issue #4240): whether any
    uncertainty was applied and -- when it was -- ``clocks`` (issue #10934),
    the name of every clock it was applied to. A side not given is ``null``
    (unconstrained), never copied from the other."""
    if not clock_uncertainty or all(
        value is None for value in clock_uncertainty.values()
    ):
        return {"applied": False}
    return {
        "applied": True,
        "setup_ns": clock_uncertainty.get("setup_ns"),
        "hold_ns": clock_uncertainty.get("hold_ns"),
        "clocks": uncertainty_clock_names(clock_port, clock_extras),
    }
