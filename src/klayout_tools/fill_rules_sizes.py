"""Which lattice sites each listed size of a ``klt fill --rules`` entry takes.

The rectangles of ``fill_size_um`` are tried in the order written. Each has
its own lattice over one shared origin, whose sites are first filtered by the
caller (``enclosed_by``). A later rectangle keeps the gap, per axis, from the
fill already chosen, and all of them count toward the same density totals
(:mod:`fill_windows`). A second pass, for a caller with a whole-boundary
minimum (:mod:`fill_rules_global`), adds sites until that is met too.
Headless invariant: only ``klayout.db`` (``Region`` booleans) is used.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, NamedTuple

from .fill import FillError
from .fill_rules_file import FillRule
from .fill_rules_union import local_origin
from .fill_windows import Limit, select

#: With a ``top_up``, how many lattice origins per axis the smallest size is
#: tried from: the shared one and shifts by equal fractions of its pitch.
_ORIGINS = 2


class _Dims(NamedTuple):
    """A rule's fill rectangle and lattice in database units."""

    width: int
    length: int
    pitch_x: int
    pitch_y: int


def select_sizes(
    kdb: Any,
    rule: FillRule,
    free: Any,
    anchor: tuple[int, int],
    limits: list[Limit],
    dbu: float,
    enclose: Callable[[list[Any]], list[Any]],
    top_up: Limit | None = None,
) -> tuple[list[list[Any]], list[tuple[tuple[float, float], int]]]:
    """The fill of one rule inside ``free``: ``(split, used)``, the boxes of
    each fill layer in file order and ``(size, shape count)`` of each listed
    rectangle that added fill.

    ``limits`` are the rule's density limits, each holding its windows'
    coverage, which the tiles taken are added to, so the totals carry from
    one listed size to the next. ``enclose`` returns the sites of one size
    that the rule may use.

    ``top_up`` is a further minimum that only applies once ``limits`` have had
    their turn: every size is tried again, under the same maximums, while it
    is unmet. Every tile of both passes is counted in it. Passing one also
    tries the smallest size from shifted origins (:func:`_passes`) and uses
    the quicker inside test of :func:`_complement`; without one, sites are
    found as they are for a ``--rules`` file.
    """
    free_box = free.bbox()
    gap_x, gap_y = (round(value / dbu) for value in rule.fill_gap_um)
    sizes = rule.fill_sizes_um
    # Validate every size even when no more fill is needed.
    dimensions = [_dims(rule, i, dbu, gap_x, gap_y) for i in range(len(sizes))]
    reserved = kdb.Region()
    split: list[list[Any]] = [[] for _ in rule.fill_layers]
    counts = [0] * len(sizes)
    passes = list(_passes(dimensions, anchor, 1 if top_up is None else _ORIGINS))
    # The extra passes of a ``top_up`` make the site tests the whole cost.
    outside = None if top_up is None else _complement(kdb, free)
    if outside is not None:
        # Overlapping any one reserved box is overlapping their union.
        reserved.merged_semantics = False
    quick = () if outside is None else (outside,)

    def take(goals: list[Limit]) -> None:
        floors = [limit for limit in goals if not limit.is_max]
        for index, origin in passes:
            if floors and not any(floor.unmet() for floor in floors):
                return
            dims = dimensions[index]
            sites = enclose(_candidates(kdb, free, reserved, dims, origin, *quick))
            picked = select(sites, goals)
            counts[index] += len(picked)
            _split(split, picked, dims, anchor[0])
            # Clip the expanded tiles to the free area's bounds in Python
            # integers before constructing KLayout boxes.
            for tile in picked:
                reserved.insert(
                    kdb.Box(
                        max(tile.left - gap_x, free_box.left),
                        max(tile.bottom - gap_y, free_box.bottom),
                        min(tile.right + gap_x, free_box.right),
                        min(tile.top + gap_y, free_box.top),
                    )
                )

    take(limits)
    if top_up is not None:
        for tile in (box for boxes in split for box in boxes):
            top_up.add(top_up.tiling.overlapped(tile))
        # A window still short of its minimum has taken every site it can, so
        # only windows that stopped there have any left.
        spare = any(limit.reached() for limit in limits if not limit.is_max)
        if top_up.unmet() and spare:
            take([*limits, top_up])
    used = [(size, count) for size, count in zip(sizes, counts, strict=True) if count]
    return split, used


def _passes(
    dimensions: list[_Dims], anchor: tuple[int, int], origins: int
) -> Iterator[tuple[int, tuple[int, int]]]:
    """``(size index, lattice origin)`` in the order to try them: every size
    from ``anchor``, then the last listed (the smallest) from each shifted
    origin, to reach free space its one lattice steps over."""
    for index in range(len(dimensions)):
        yield index, anchor
    last = len(dimensions) - 1
    for row in range(origins):
        for col in range(origins):
            if row or col:
                yield (
                    last,
                    (
                        anchor[0] + col * dimensions[last].pitch_x // origins,
                        anchor[1] + row * dimensions[last].pitch_y // origins,
                    ),
                )


def _dims(rule: FillRule, index: int, dbu: float, gap_x: int, gap_y: int) -> _Dims:
    """The ``index``-th listed rectangle and its lattice in database units.

    Each value is rounded to the dbu on its own, so a ``grid_um`` that holds
    the rectangle plus its gap in microns can fall short of them afterwards.
    Such a grid is refused: its tiles would sit closer than ``fill_gap_um``.
    """
    width, length = (round(value / dbu) for value in rule.fill_sizes_um[index])
    if width <= 0 or length <= 0:
        raise FillError(
            f"--rules layer {rule.name}: {rule.size_name(index)} too small to "
            "represent at this dbu"
        )
    least = (width + gap_x, length + gap_y)
    if rule.grid_um is None:
        return _Dims(width, length, *least)
    pitch_x, pitch_y = (round(value / dbu) for value in rule.grid_um)
    for axis, pitch in enumerate((pitch_x, pitch_y)):
        if pitch < least[axis]:
            raise FillError(
                f"--rules layer {rule.name}: grid_um[{axis}] {rule.grid_um[axis]} "
                f"rounds to {pitch} database units (dbu {dbu} um), below the "
                f"{least[axis]} that {rule.size_name(index)}[{axis}] + "
                f"fill_gap_um[{axis}] round to"
            )
    return _Dims(width, length, pitch_x, pitch_y)


def _complement(kdb: Any, free: Any) -> Any | None:
    """What of ``free``'s bounding box is not ``free``, cut into small
    trapezoids: a site is inside ``free`` when it overlaps none, which is far
    quicker to test than containment in one many-holed polygon. ``None`` when
    a sloped edge would be rounded by the cuts."""
    if any(not polygon.is_rectilinear() for polygon in free.each()):
        return None
    cx, cy = local_origin(free.bbox())
    local = free.moved(-cx, -cy)
    pieces = (kdb.Region(local.bbox()) - local).decompose_trapezoids_to_region()
    pieces.merged_semantics = False
    return pieces.moved(cx, cy)


def _candidates(
    kdb: Any,
    free: Any,
    reserved: Any,
    dims: _Dims,
    anchor: tuple[int, int],
    outside: Any | None = None,
) -> list[Any]:
    """Fill rectangles inside ``free`` and clear of ``reserved``, in (y, x) order.

    Every size shares ``anchor``, the layout origin with an alignment grid
    or the lower-left corner of the rule's free area otherwise. Tiles stay
    separate even where they touch.
    """
    # KLayout uses the extreme coordinates as sentinels in region selection.
    # Test the same lattice in local coordinates, then return layout boxes.
    cx, cy = local_origin(free.bbox())
    free = free.moved(-cx, -cy)
    reserved = reserved.moved(-cx, -cy)
    box = free.bbox()
    if not reserved.is_empty():
        # Narrow the lattice bounds using only axis-aligned boxes. Clipping
        # the free polygon here could round a sloped drawing edge.
        box = (kdb.Region(box) - reserved).bbox()
    if box.empty():
        return []
    anchor_x, anchor_y = anchor[0] - cx, anchor[1] - cy
    rects = kdb.Region()
    rects.merged_semantics = False
    # A tile must fit inside the bounding box before testing the region.
    first_row = -((anchor_y - box.bottom) // dims.pitch_y)
    last_row = (box.top - dims.length - anchor_y) // dims.pitch_y
    first_col = -((anchor_x - box.left) // dims.pitch_x)
    last_col = (box.right - dims.width - anchor_x) // dims.pitch_x
    for row in range(first_row, last_row + 1):
        y = anchor_y + row * dims.pitch_y
        for col in range(first_col, last_col + 1):
            x = anchor_x + col * dims.pitch_x
            rects.insert(kdb.Box(x, y, x + dims.width, y + dims.length))
    # In-place selection keeps raw semantics for the second filter, so
    # touching lattice tiles are still tested individually.
    if outside is None:
        rects.select_inside(free)
        rects.select_not_overlapping(reserved)
    else:
        # The complement first: it leaves few sites to test for occupancy.
        rects.select_not_overlapping(outside.moved(-cx, -cy))
        rects.select_not_overlapping(reserved)
    boxes = [polygon.bbox().moved(cx, cy) for polygon in rects.each()]
    boxes.sort(key=lambda b: (b.bottom, b.left))
    return boxes


def _split(
    groups: list[list[Any]], picked: list[Any], dims: _Dims, anchor_x: int
) -> None:
    """Assign one size's tiles by its own lattice columns. Even columns
    go to the first destination and odd columns to the second."""
    if len(groups) == 1:
        groups[0].extend(picked)
        return
    for box in picked:
        column = (box.left - anchor_x) // dims.pitch_x
        groups[column % 2].append(box)
