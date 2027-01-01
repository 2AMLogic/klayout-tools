"""The dollar hold of one ``batch-service`` request, computed on the client.

The launch service holds an enforceable worst case against the requesting
repo's monthly compute budget before it accepts a request. ``klt sim`` shows
that figure before it submits anything, so a caller sees what a request can
cost while it can still decline. The service's own computation is the
authoritative one; this module repeats it from the shape table the service
publishes, and ``tests/test_sim_batch_estimate.py`` holds the two equal over
the vendored golden cases.

The rule, with every figure an integer number of micro-USD::

    max_seconds      = the request's bound, default the shape's own
    kill_seconds     = max_seconds + kill_margin_s
    attempts_allowed = min(max_launch_attempts or default_attempts, max_attempts)
    per_attempt      = ceil(rate_usd_micros_per_hour * kill_seconds / 3600)
    hold             = attempts_allowed * per_attempt

Nothing here reads the network or the environment: the caller passes the
service's configuration document in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_int

#: PDK variants the service runs on their own shape when the request names the
#: default one. The service applies the same rule; the client repeats it so
#: the figure it prints is for the shape the job will really run on.
_VARIANT_SHAPES = (("ihp-sg13cmos5l", "cmos5l"),)
_DEFAULT_SHAPE = "sim"


class EstimateError(ValueError):
    """The service configuration cannot price the request."""


@dataclass(frozen=True)
class Hold:
    """One request's hold and the terms it was computed from."""

    shape: str
    max_seconds: int
    kill_seconds: int
    attempts_allowed: int
    per_attempt_usd_micros: int
    hold_usd_micros: int

    def as_fields(self) -> dict[str, Any]:
        return {
            "shape": self.shape,
            "max_seconds": self.max_seconds,
            "kill_seconds": self.kill_seconds,
            "attempts_allowed": self.attempts_allowed,
            "per_attempt_usd_micros": self.per_attempt_usd_micros,
            "hold_usd_micros": self.hold_usd_micros,
        }


def resolved_shape(name: str, pdk_variant: str | None) -> str:
    """The shape a request naming ``name`` runs on for ``pdk_variant``."""
    if name == _DEFAULT_SHAPE and pdk_variant:
        for prefix, shape in _VARIANT_SHAPES:
            if pdk_variant.startswith(prefix):
                return shape
    return name


def _positive_int(document: Any, key: str, what: str) -> int:
    value = document.get(key) if isinstance(document, dict) else None
    if not is_int(value) or value <= 0:
        raise EstimateError(f"the service configuration has no usable {what}")
    return value


def shape_entry(config: dict[str, Any], shape: str) -> dict[str, Any]:
    """``config.shapes[shape]``, refusing an unknown or malformed entry."""
    shapes = config.get("shapes") if isinstance(config, dict) else None
    entry = shapes.get(shape) if isinstance(shapes, dict) else None
    if not isinstance(entry, dict):
        raise EstimateError(f"the service configuration lists no shape {shape!r}")
    return entry


def shape_max_seconds(config: dict[str, Any], shape: str) -> int:
    return _positive_int(
        shape_entry(config, shape), "max_seconds", f"max_seconds for shape {shape!r}"
    )


def attempts_allowed(config: dict[str, Any], max_launch_attempts: int | None) -> int:
    """Paid launches the hold covers: the request's limit, else the service
    default, never above the service maximum."""
    budget = config.get("budget") if isinstance(config, dict) else None
    default = _positive_int(budget, "default_attempts", "budget.default_attempts")
    ceiling = _positive_int(budget, "max_attempts", "budget.max_attempts")
    return min(max_launch_attempts or default, ceiling)


def compute_hold(
    config: dict[str, Any],
    shape: str,
    max_seconds: int | None = None,
    max_launch_attempts: int | None = None,
) -> Hold:
    """The hold for one instance of ``shape`` bounded at ``max_seconds``
    (``None``: the shape's own bound)."""
    entry = shape_entry(config, shape)
    rate = _positive_int(entry, "rate_usd_micros_per_hour", f"rate for shape {shape!r}")
    bound = shape_max_seconds(config, shape) if max_seconds is None else max_seconds
    budget = config.get("budget")
    margin = budget.get("kill_margin_s") if isinstance(budget, dict) else None
    if not is_int(margin) or margin < 0:
        raise EstimateError("the service configuration has no usable kill_margin_s")
    kill_seconds = bound + margin
    attempts = attempts_allowed(config, max_launch_attempts)
    # Integer ceiling: a float division could round a boundary case down.
    per_attempt = -(-rate * kill_seconds // 3600)
    return Hold(
        shape=shape,
        max_seconds=bound,
        kill_seconds=kill_seconds,
        attempts_allowed=attempts,
        per_attempt_usd_micros=per_attempt,
        hold_usd_micros=attempts * per_attempt,
    )


def format_usd(micros: int | None) -> str:
    """``$1.23`` style text for an integer micro-USD amount, rounded up to the
    cent so a printed hold never understates the figure. ``unknown`` for a
    figure the service could not read."""
    if micros is None:
        return "unknown"
    cents = -(-micros // 10_000)
    return f"${cents // 100}.{cents % 100:02d}"


def describe(hold: Hold) -> str:
    """One line stating the hold and how it was reached."""
    plural = "s" if hold.attempts_allowed != 1 else ""
    return (
        f"holds up to {format_usd(hold.hold_usd_micros)} of the repo's monthly "
        f"compute budget ({hold.attempts_allowed} attempt{plural} x "
        f"{format_usd(hold.per_attempt_usd_micros)}; shape {hold.shape}, killed "
        f"at {hold.kill_seconds}s)"
    )
