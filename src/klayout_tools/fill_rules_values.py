"""The size, gap and pitch values of a ``klt fill --rules`` entry.

A value is a number, which both axes take, or an ``[x, y]`` pair.
``fill_size_um`` may also list several rectangles, and the alignment pitch has
to hold each of them. The file and its entries are read by
:mod:`fill_rules_file`.
"""

from __future__ import annotations

from typing import Any

from .fill import FillError, _finite_positive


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
