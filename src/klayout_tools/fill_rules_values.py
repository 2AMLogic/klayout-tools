"""Validation of the values a ``klt fill --rules`` file holds. Each helper
refuses a wrong shape with a :class:`~klayout_tools.fill.FillError` naming
the entry and key.
"""

from __future__ import annotations

from typing import Any

from ._jsonnum import is_finite_number, is_int, is_number
from .fill import FillError, _finite_positive

#: Largest layer number and datatype a GDSII or OASIS stream carries.
MAX_LAYER = 65535


def _kind(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a string"
    return "an array" if isinstance(value, list) else "an object"


def _refuse_unknown(entry: dict[str, Any], label: str, allowed: set[str]) -> None:
    unknown = sorted(set(entry) - allowed)
    if unknown:
        raise FillError(f"{label}: unknown key(s) {', '.join(unknown)}")


def _limits_of(entry: dict[str, Any], where: str) -> tuple[float | None, float | None]:
    """An entry's or a level's ``(min_density, max_density)``, or ``None``."""
    low = _limit(entry.get("min_density"), where, "min_density")
    high = _limit(entry.get("max_density"), where, "max_density")
    if low is not None and high is not None and low > high:
        raise FillError(
            f"--rules {where}: min_density {low} is above max_density {high}"
        )
    return low, high


def _number(value: Any, where: str, name: str, allow_zero: bool) -> float:
    return _finite_positive(value, f"--rules {where}: {name}", allow_zero=allow_zero)


def _pair(value: Any, where: str, name: str, allow_zero: bool) -> tuple[float, float]:
    """A number, which both axes take, or an ``[x, y]`` pair."""
    if isinstance(value, list) and len(value) == 2:
        return (
            _number(value[0], where, f"{name}[0]", allow_zero),
            _number(value[1], where, f"{name}[1]", allow_zero),
        )
    return (_number(value, where, name, allow_zero),) * 2


def _offset(value: Any, where: str, name: str) -> tuple[float, float]:
    """A number, which both axes take, or an ``[x, y]`` pair: any finite
    number, so a member may sit before the tile origin."""
    if isinstance(value, list) and len(value) == 2:
        return (
            _finite(value[0], f"--rules {where}: {name}[0]"),
            _finite(value[1], f"--rules {where}: {name}[1]"),
        )
    return (_finite(value, f"--rules {where}: {name}"),) * 2


def _finite(value: Any, name: str) -> float:
    if not is_finite_number(value):
        raise FillError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def _layer(value: Any, where: str, name: str) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2
    if ok and all(is_int(v) and 0 <= v <= MAX_LAYER for v in value):
        return value[0], value[1]
    raise FillError(
        f"--rules {where}: {name} must be a [layer, datatype] pair of "
        f"integers in 0..{MAX_LAYER}, got {value!r}"
    )


def _layers(
    value: Any, where: str, name: str = "exclude_layers"
) -> tuple[tuple[int, int], ...]:
    """``exclude_layers`` and a group's ``drawn_layers``: an array of
    ``[layer, datatype]`` pairs."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: {name} must be an array of "
            f"[layer, datatype] pairs, got {value!r}"
        )
    return tuple(
        _layer(marker, where, f"{name}[{index}]") for index, marker in enumerate(value)
    )


def _limit(value: Any, where: str, name: str) -> float | None:
    if value is None:
        return None
    if not is_number(value) or not 0 < value <= 1:
        raise FillError(f"--rules {where}: {name} must be in (0, 1], got {value!r}")
    return float(value)
