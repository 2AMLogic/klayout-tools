"""Validation of the values a ``klt fill --rules`` file holds. Each helper
refuses a wrong shape with a :class:`~klayout_tools.fill.FillError` naming
the entry and key.
"""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_finite_number, is_int, is_number
from .fill import FillError, _finite_positive

#: Largest layer number and datatype a GDSII or OASIS stream carries.
MAX_LAYER = 65535

_LAYER_KEY = re.compile(r"([0-9]+)/([0-9]+)")
_KEEP_OUT = ("layer", "spacing_um")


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


def _layers(value: Any, where: str, name: str) -> tuple[tuple[int, int], ...]:
    """A group's ``drawn_layers`` as an array of layer pairs."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: {name} must be an array of "
            f"[layer, datatype] pairs, got {value!r}"
        )
    return tuple(
        _layer(marker, where, f"{name}[{index}]") for index, marker in enumerate(value)
    )


def _keep_outs(value: Any, where: str) -> tuple[tuple[tuple[int, int], float], ...]:
    """``exclude_layers``: an array of ``(marker, distance)`` keep-outs, each
    a ``[layer, datatype]`` pair or a ``{"layer", "spacing_um"}`` object."""
    if not isinstance(value, list):
        raise FillError(
            f"--rules {where}: exclude_layers must be an array of "
            f"[layer, datatype] pairs or {{layer, spacing_um}} objects, got {value!r}"
        )
    return tuple(
        _keep_out(item, where, f"exclude_layers[{index}]")
        for index, item in enumerate(value)
    )


def _keep_out(item: Any, where: str, name: str) -> tuple[tuple[int, int], float]:
    """One ``exclude_layers`` item and the distance its marker keeps fill
    at: zero for a plain ``[layer, datatype]`` pair, so fill may touch it."""
    if not isinstance(item, dict):
        return _layer(item, where, name), 0.0
    _refuse_unknown(item, f"--rules {where}: {name}", set(_KEEP_OUT))
    missing = [key for key in _KEEP_OUT if key not in item]
    if missing:
        raise FillError(f"--rules {where}: {name}: missing {', '.join(missing)}")
    return (
        _layer(item["layer"], where, f"{name}.layer"),
        _number(item["spacing_um"], where, f"{name}.spacing_um", True),
    )


def _spacing_to(value: Any, where: str) -> dict[tuple[int, int], float]:
    """``spacing_to``: per neighbouring drawing layer (``"l/d"`` key, in file
    order), the distance this entry's fill keeps from it."""
    if not isinstance(value, dict):
        raise FillError(
            f"--rules {where}: spacing_to must be an object of "
            '"layer/datatype": spacing, got '
            f"{value!r}"
        )
    distances: dict[tuple[int, int], float] = {}
    for key, spacing in value.items():
        lay = _layer_key(key, where)
        if lay in distances:
            raise FillError(
                f"--rules {where}: spacing_to names {lay[0]}/{lay[1]} twice"
            )
        distances[lay] = _number(spacing, where, f"spacing_to[{key!r}]", True)
    return distances


def _layer_key(value: Any, where: str) -> tuple[int, int]:
    """A ``"layer/datatype"`` string, the key form of ``spacing_to``."""
    match = _LAYER_KEY.fullmatch(value) if isinstance(value, str) else None
    if match and all(int(part) <= MAX_LAYER for part in match.groups()):
        return int(match[1]), int(match[2])
    raise FillError(
        f'--rules {where}: spacing_to key {value!r} must be "layer/datatype" '
        f"with integers in 0..{MAX_LAYER}"
    )


def _limit(value: Any, where: str, name: str) -> float | None:
    if value is None:
        return None
    if not is_number(value) or not 0 < value <= 1:
        raise FillError(f"--rules {where}: {name} must be in (0, 1], got {value!r}")
    return float(value)


def _size_name(count: int, index: int) -> str:
    """``fill_size_um`` when one rectangle is listed, else ``fill_size_um[i]``."""
    return "fill_size_um" if count == 1 else f"fill_size_um[{index}]"


def _sizes(value: Any, where: str) -> tuple[tuple[float, float], ...]:
    """``fill_size_um``: one rectangle (a number or an ``[x, y]`` pair) or an
    ordered array of ``[x, y]`` pairs, largest first. An array of arrays is
    the list form; a flat ``[x, y]`` is one rectangle, as before."""
    if isinstance(value, list) and value and all(isinstance(v, list) for v in value):
        return tuple(
            _pair(v, where, _size_name(len(value), index), False)
            for index, v in enumerate(value)
        )
    return (_pair(value, where, _size_name(1, 0), False),)


def _check_grid(
    grid: tuple[float, float],
    sizes: tuple[tuple[float, float], ...],
    gap: tuple[float, float],
    where: str,
) -> None:
    """Each axis of the alignment pitch fits every listed rectangle plus its
    gap."""
    for index, size in enumerate(sizes):
        name = _size_name(len(sizes), index)
        for axis in (0, 1):
            needed = size[axis] + gap[axis]
            if grid[axis] < needed - 1e-9:
                raise FillError(
                    f"--rules {where}: grid_um[{axis}] {grid[axis]} is below "
                    f"{name}[{axis}] + fill_gap_um[{axis}] ({needed})"
                )
