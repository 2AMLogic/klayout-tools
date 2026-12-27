"""Rectangle geometry and overlap validation for repeated fill patterns."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .fill import FillError

#: Two rectangles this close (um) touch rather than overlap.
TOUCH_EPS = 1e-9


@dataclass(frozen=True)
class PatternMember:
    """One rectangle of a pattern: ``size_um`` at ``offset_um`` from the tile
    origin, on a ``fill_layer`` that is one of the pattern's levels."""

    fill_layer: tuple[int, int]
    offset_um: tuple[float, float]
    size_um: tuple[float, float]


def _check_replicas(
    pitch: tuple[float, float], members: list[PatternMember], where: str
) -> None:
    """The pattern can repeat: on no fill layer do two replicas of it
    overlap. Two members of one tile on one layer count, as does a member
    and its own neighbour when the pitch is too small for it."""
    for first, a in enumerate(members):
        for second in range(first, len(members)):
            b = members[second]
            if a.fill_layer != b.fill_layer:
                continue
            xs, ys = _overlap_range(a, b, pitch, 0), _overlap_range(a, b, pitch, 1)
            if xs is None or ys is None:
                continue
            (k0, k1), (l0, l1) = xs, ys
            layer, datatype = a.fill_layer
            if k0 <= 0 <= k1 and l0 <= 0 <= l1 and first != second:
                raise FillError(
                    f"--rules {where}: members[{first}] overlaps "
                    f"members[{second}] on fill layer {layer}/{datatype}"
                )
            if (k0, l0) == (0, 0):
                continue
            other = f"members[{second}]" if first != second else "itself"
            raise FillError(
                f"--rules {where}: pitch_um [{pitch[0]}, {pitch[1]}] is too "
                f"small: members[{first}] overlaps {other} on fill layer "
                f"{layer}/{datatype} at lattice offset [{k0}, {l0}]"
            )


def _overlap_range(
    a: PatternMember, b: PatternMember, pitch: tuple[float, float], axis: int
) -> tuple[int, int] | None:
    """The first and last lattice steps ``n`` by which ``b``'s replica
    overlaps ``a`` on ``axis`` (touching does not count), or ``None`` when
    none does. The overlapping steps are one run: ``n * pitch`` falls
    strictly between ``a``'s two edges as seen from the replica."""
    base = a.offset_um[axis] - b.offset_um[axis]
    low, high, step = base - b.size_um[axis], base + a.size_um[axis], pitch[axis]
    first = math.floor((low + TOUCH_EPS) / step) + 1
    last = math.ceil((high - TOUCH_EPS) / step) - 1
    return None if first > last else (first, last)
