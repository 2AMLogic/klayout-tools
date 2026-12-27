"""Rectangle geometry and overlap validation for repeated fill patterns."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .fill import FillError

#: Two rectangles this close (um) touch rather than overlap. It absorbs the
#: float error of the file's micrometre values; database units need none.
TOUCH_EPS = 1e-9

#: One rectangle as the overlap check reads it: fill layer, offset and size.
Rect = tuple[tuple[int, int], tuple[float, float], tuple[float, float]]


@dataclass(frozen=True)
class PatternMember:
    """One rectangle of a pattern: ``size_um`` at ``offset_um`` from the tile
    origin, on a ``fill_layer`` that is one of the pattern's levels."""

    fill_layer: tuple[int, int]
    offset_um: tuple[float, float]
    size_um: tuple[float, float]


def _check_replicas(
    pitch: tuple[float, float],
    rects: Sequence[Rect],
    where: str,
    *,
    dbu: float | None = None,
) -> None:
    """The pattern can repeat: on no fill layer do two replicas of it
    overlap. Two members of one tile on one layer count, as does a member
    and its own neighbour when the pitch is too small for it.

    ``pitch`` and ``rects`` are either in um, as the file states them
    (``dbu`` is ``None``), or in the whole database units of ``dbu`` um that
    will be written. The latter are compared exactly: converted back to um,
    edges that meet on a fractional grid would no longer meet. A message
    quotes the pitch in um either way."""
    tolerance = TOUCH_EPS if dbu is None else 0
    for first, a in enumerate(rects):
        for second in range(first, len(rects)):
            b = rects[second]
            if a[0] != b[0]:
                continue
            xs = _overlap_range(a, b, pitch, 0, tolerance)
            ys = _overlap_range(a, b, pitch, 1, tolerance)
            if xs is None or ys is None:
                continue
            (k0, k1), (l0, l1) = xs, ys
            layer, datatype = a[0]
            if k0 <= 0 <= k1 and l0 <= 0 <= l1 and first != second:
                raise FillError(
                    f"--rules {where}: members[{first}] overlaps "
                    f"members[{second}] on fill layer {layer}/{datatype}"
                )
            if (k0, l0) == (0, 0):
                continue
            other = f"members[{second}]" if first != second else "itself"
            x, y = pitch if dbu is None else (round(v * dbu, 9) for v in pitch)
            raise FillError(
                f"--rules {where}: pitch_um [{x}, {y}] is too "
                f"small: members[{first}] overlaps {other} on fill layer "
                f"{layer}/{datatype} at lattice offset [{k0}, {l0}]"
            )


def _overlap_range(
    a: Rect, b: Rect, pitch: tuple[float, float], axis: int, tolerance: float
) -> tuple[int, int] | None:
    """The first and last lattice steps ``n`` by which ``b``'s replica
    overlaps ``a`` on ``axis`` (touching does not count), or ``None`` when
    none does. The overlapping steps are one run: ``n * pitch`` falls
    strictly between ``a``'s two edges as seen from the replica. Integer
    input with no ``tolerance`` stays in integer arithmetic."""
    base = a[1][axis] - b[1][axis]
    low, high, step = base - b[2][axis], base + a[2][axis], pitch[axis]
    first = int((low + tolerance) // step) + 1
    last = -int((tolerance - high) // step) - 1
    return None if first > last else (first, last)
