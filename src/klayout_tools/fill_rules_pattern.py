"""The ``patterns`` entries of a ``klt fill --rules`` file: their schema, the
overlap check on their replicas, and their geometry and lattice sites in
database units.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from .fill import FillError
from .fill_rules_values import (
    _keep_outs,
    _layer,
    _limits_of,
    _number,
    _offset,
    _pair,
    _refuse_unknown,
)

#: Two rectangles this close (um) touch rather than overlap. It absorbs the
#: float error of the file's micrometre values; database units need none.
TOUCH_EPS = 1e-9

#: One rectangle as the overlap check reads it: fill layer, offset and size.
Rect = tuple[tuple[int, int], tuple[float, float], tuple[float, float]]

_LEVEL_REQUIRED = ("layer", "fill_layer", "spacing_um")
_LEVEL_OPTIONAL = ("exclude_layers", "min_density", "max_density")


@dataclass(frozen=True)
class PatternMember:
    """One rectangle of a pattern: ``size_um`` at ``offset_um`` from the tile
    origin, on a ``fill_layer`` that is one of the pattern's levels."""

    fill_layer: tuple[int, int]
    offset_um: tuple[float, float]
    size_um: tuple[float, float]


@dataclass(frozen=True)
class PatternLevel:
    """One validated ``levels`` entry of a pattern: a fill layer the pattern
    writes, with the per-layer values a ``layers`` entry has but no rectangle
    or lattice of its own (the pattern's members carry those)."""

    layer: tuple[int, int]
    fill_layer: tuple[int, int]
    spacing_um: float
    exclude_layers: tuple[tuple[int, int], ...]
    exclude_spacing_um: tuple[float, ...]
    min_density: float | None
    max_density: float | None

    @property
    def name(self) -> str:
        """``layer/datatype`` of the drawing layer, for report rows and errors."""
        return f"{self.layer[0]}/{self.layer[1]}"

    @property
    def fill_layers(self) -> tuple[tuple[int, int], ...]:
        """A pattern level has one fill destination."""
        return (self.fill_layer,)

    @property
    def spacing_to(self) -> dict[tuple[int, int], float]:
        """A level names no neighbours of its own; a ``layers`` entry's
        ``spacing_to`` naming the level's drawing layer still holds for it."""
        return {}


@dataclass(frozen=True)
class FillPattern:
    """One validated ``patterns`` entry: rectangles on several fill layers,
    repeated on a lattice of ``pitch_um`` and placed as a whole at each site."""

    pitch_um: tuple[float, float]
    levels: tuple[PatternLevel, ...]
    members: tuple[PatternMember, ...]


class _Member(NamedTuple):
    """A pattern member in database units: its offset from the tile origin,
    its rectangle and the index of its level."""

    dx: int
    dy: int
    width: int
    height: int
    level: int


def _parse_pattern(entry: Any, where: str) -> FillPattern:
    if not isinstance(entry, dict):
        raise FillError(f"--rules {where} must be a JSON object, got {entry!r}")
    _refuse_unknown(entry, f"--rules {where}", {"pitch_um", "levels", "members"})
    missing = [key for key in ("pitch_um", "levels", "members") if key not in entry]
    if missing:
        raise FillError(f"--rules {where}: missing {', '.join(missing)}")
    levels = _levels(entry["levels"], where)
    members = _members(entry["members"], where, levels)
    for sub, level in enumerate(levels):
        if all(member.fill_layer != level.fill_layer for member in members):
            layer, datatype = level.fill_layer
            raise FillError(
                f"--rules {where}.levels[{sub}]: fill layer {layer}/{datatype} "
                "has no member"
            )
    pitch = _pair(entry["pitch_um"], where, "pitch_um", False)
    rects = [(m.fill_layer, m.offset_um, m.size_um) for m in members]
    _check_replicas(pitch, rects, where)
    return FillPattern(pitch_um=pitch, levels=tuple(levels), members=tuple(members))


def _levels(value: Any, where: str) -> list[PatternLevel]:
    """A pattern's ``levels``: each a fill layer with an entry's per-layer
    values, minus the rectangle."""
    if not isinstance(value, list) or not value:
        raise FillError(f"--rules {where}: levels must be a non-empty array")
    out: list[PatternLevel] = []
    for sub, item in enumerate(value):
        label = f"{where}.levels[{sub}]"
        if not isinstance(item, dict):
            raise FillError(f"--rules {label} must be a JSON object, got {item!r}")
        _refuse_unknown(
            item, f"--rules {label}", set(_LEVEL_REQUIRED) | set(_LEVEL_OPTIONAL)
        )
        missing = [key for key in _LEVEL_REQUIRED if key not in item]
        if missing:
            raise FillError(f"--rules {label}: missing {', '.join(missing)}")
        low, high = _limits_of(item, label)
        keep_outs = _keep_outs(item.get("exclude_layers", []), label)
        out.append(
            PatternLevel(
                layer=_layer(item["layer"], label, "layer"),
                fill_layer=_layer(item["fill_layer"], label, "fill_layer"),
                spacing_um=_number(item["spacing_um"], label, "spacing_um", True),
                exclude_layers=tuple(marker for marker, _spacing in keep_outs),
                exclude_spacing_um=tuple(spacing for _marker, spacing in keep_outs),
                min_density=low,
                max_density=high,
            )
        )
    return out


def _members(value: Any, where: str, levels: list[PatternLevel]) -> list[PatternMember]:
    """A pattern's ``members``: rectangles on the pattern's own levels."""
    if not isinstance(value, list) or not value:
        raise FillError(f"--rules {where}: members must be a non-empty array")
    known = {level.fill_layer for level in levels}
    out: list[PatternMember] = []
    for sub, item in enumerate(value):
        label = f"{where}.members[{sub}]"
        if not isinstance(item, dict):
            raise FillError(f"--rules {label} must be a JSON object, got {item!r}")
        _refuse_unknown(
            item, f"--rules {label}", {"fill_layer", "offset_um", "size_um"}
        )
        missing = [key for key in ("fill_layer", "size_um") if key not in item]
        if missing:
            raise FillError(f"--rules {label}: missing {', '.join(missing)}")
        fill_layer = _layer(item["fill_layer"], label, "fill_layer")
        if fill_layer not in known:
            layer, datatype = fill_layer
            raise FillError(
                f"--rules {label}: fill_layer {layer}/{datatype} is not a "
                f"level of {where}"
            )
        out.append(
            PatternMember(
                fill_layer=fill_layer,
                offset_um=_offset(item.get("offset_um", 0), label, "offset_um"),
                size_um=_pair(item["size_um"], label, "size_um", False),
            )
        )
    return out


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


def _pattern_dims(
    pattern: FillPattern, where: str, dbu: float
) -> tuple[int, int, list[_Member]]:
    """The pattern's pitch and members in database units, each member with
    the index of its level."""
    pitch_x, pitch_y = (round(value / dbu) for value in pattern.pitch_um)
    if pitch_x <= 0 or pitch_y <= 0:
        raise FillError(f"--rules {where}: pitch_um too small to represent at this dbu")
    members: list[_Member] = []
    for index, member in enumerate(pattern.members):
        dx, dy = (round(value / dbu) for value in member.offset_um)
        width, height = (round(value / dbu) for value in member.size_um)
        if width <= 0 or height <= 0:
            raise FillError(
                f"--rules {where}.members[{index}]: size_um too small to "
                "represent at this dbu"
            )
        level = next(
            i
            for i, own in enumerate(pattern.levels)
            if own.fill_layer == member.fill_layer
        )
        members.append(_Member(dx, dy, width, height, level))
    _check_snapped(pattern, pitch_x, pitch_y, members, where, dbu)
    return pitch_x, pitch_y, members


def _check_snapped(
    pattern: FillPattern,
    pitch_x: int,
    pitch_y: int,
    members: Sequence[_Member],
    where: str,
    dbu: float,
) -> None:
    """Repeat the file's overlap check on the geometry that will be written.
    Pitch, offsets and sizes round to the database grid one by one, which can
    push rectangles that are clear of each other in micrometres into each
    other."""
    _check_replicas(
        (pitch_x, pitch_y),
        [
            (own.fill_layer, (m.dx, m.dy), (m.width, m.height))
            for own, m in zip(pattern.members, members, strict=True)
        ],
        f"{where} (snapped to the {dbu} um database grid)",
        dbu=dbu,
    )


def _sites(
    box: Any, members: Sequence[_Member], pitch_x: int, pitch_y: int
) -> list[tuple[int, int]]:
    """Lattice origins counted from (0, 0) at which the whole pattern can
    lie inside ``box``, in (y, x) order: the first and last origin on each
    axis are those at which the member reaching furthest still fits."""
    if box.empty():
        return []
    left = min(m.dx for m in members)
    right = max(m.dx + m.width for m in members)
    bottom = min(m.dy for m in members)
    top = max(m.dy + m.height for m in members)
    first_col = -(-(box.left - left) // pitch_x)
    last_col = (box.right - right) // pitch_x
    first_row = -(-(box.bottom - bottom) // pitch_y)
    last_row = (box.top - top) // pitch_y
    return [
        (col * pitch_x, row * pitch_y)
        for row in range(first_row, last_row + 1)
        for col in range(first_col, last_col + 1)
    ]
