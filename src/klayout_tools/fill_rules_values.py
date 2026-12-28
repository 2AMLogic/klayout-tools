"""The values of a ``klt fill --rules`` file: numbers, layers and the objects
made of them, each checked and refused with the entry and key that hold it
(:mod:`fill_rules_file` puts the entries together).
"""

from __future__ import annotations

import re
from typing import Any

from ._jsonnum import is_int, is_number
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


def _number(value: Any, where: str, name: str, allow_zero: bool) -> float:
    return _finite_positive(value, f"--rules {where}: {name}", allow_zero=allow_zero)


def _optional_number(value: Any, where: str, name: str) -> float | None:
    """A positive finite number, or ``None`` (unset, also as ``null``)."""
    return None if value is None else _number(value, where, name, False)


def _pair(value: Any, where: str, name: str, allow_zero: bool) -> tuple[float, float]:
    """A number, which both axes take, or an ``[x, y]`` pair."""
    if isinstance(value, list) and len(value) == 2:
        return (
            _number(value[0], where, f"{name}[0]", allow_zero),
            _number(value[1], where, f"{name}[1]", allow_zero),
        )
    return (_number(value, where, name, allow_zero),) * 2


def _layer(value: Any, where: str, name: str) -> tuple[int, int]:
    ok = isinstance(value, list) and len(value) == 2
    if ok and all(is_int(v) and 0 <= v <= MAX_LAYER for v in value):
        return value[0], value[1]
    raise FillError(
        f"--rules {where}: {name} must be a [layer, datatype] pair of "
        f"integers in 0..{MAX_LAYER}, got {value!r}"
    )


def _fill_layers(value: Any, where: str) -> tuple[tuple[int, int], ...]:
    """``fill_layer``: one ``[layer, datatype]`` pair, or a list of exactly
    two, the level's two fill destinations."""
    if isinstance(value, list) and value and all(isinstance(v, list) for v in value):
        if len(value) != 2:
            raise FillError(
                f"--rules {where}: fill_layer must be a [layer, datatype] pair or "
                f"a list of two pairs, got {value!r}"
            )
        fill_layers = tuple(
            _layer(pair, where, f"fill_layer[{i}]") for i, pair in enumerate(value)
        )
        if fill_layers[0] == fill_layers[1]:
            layer, datatype = fill_layers[0]
            raise FillError(
                f"--rules {where}: fill_layer names {layer}/{datatype} twice"
            )
        return fill_layers
    return (_layer(value, where, "fill_layer"),)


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


def _layers(value: Any, where: str, name: str) -> tuple[tuple[int, int], ...]:
    """Parse an array of ``[layer, datatype]`` pairs."""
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
