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
from math import ceil
from typing import Any, NamedTuple

from .fill import FillError
from .fill_rules_enclosure import dbu_units
from .fill_rules_file import FillRule
from .fill_rules_global import GlobalLimits
from .fill_rules_union import local_origin
from .fill_windows import Limit, select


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
    global_limits: GlobalLimits | None = None,
    manufacturing_grid_um: float | None = None,
) -> tuple[list[list[Any]], list[tuple[tuple[float, float], int]]]:
    """The fill of one rule inside ``free``: ``(split, used)``, the boxes of
    each fill layer in file order and ``(size, shape count)`` of each listed
    rectangle that added fill.

    ``limits`` are the rule's density limits, each holding its windows'
    coverage, which the tiles taken are added to, so the totals carry from
    one listed size to the next. ``enclose`` returns the sites of one size
    that the rule may use.

    With ``global_limits`` both passes obey the chip-wide maximum. After the local
    goals have had their turn, the global minimum can request more tiles
    under the same maximums. The preset tries the smallest size from shifted
    origins (:func:`_passes`) and uses the inside test of :func:`_complement`.
    """
    free_box = free.bbox()
    grid, gap_x, gap_y = _grid_and_gaps(rule, dbu, manufacturing_grid_um)
    sizes = rule.fill_sizes_um
    # Validate every size even when no more fill is needed.
    dimensions = [_dims(rule, i, dbu, gap_x, gap_y) for i in range(len(sizes))]
    reserved = kdb.Region()
    split: list[list[Any]] = [[] for _ in rule.fill_layers]
    counts = [0] * len(sizes)
    passes = list(
        _passes(dimensions, anchor, grid, shifted=manufacturing_grid_um is not None)
    )
    outside = None if global_limits is None else _complement(kdb, free)
    if outside is not None:
        # Overlapping any one reserved box is overlapping their union.
        reserved.merged_semantics = False
    quick = () if outside is None else (outside,)

    phases = (limits,) if global_limits is None else global_limits.passes(limits)
    for goals in phases:
        floors = [limit for limit in goals if not limit.is_max]
        for index, origin in passes:
            if floors and not any(floor.unmet() for floor in floors):
                break
            dims = dimensions[index]
            if global_limits and global_limits.would_exceed_max(
                2 * dims.width * dims.length
            ):
                continue
            sites = enclose(_candidates(kdb, free, reserved, dims, origin, *quick))
            picked = select(sites, goals)
            counts[index] += len(picked)
            _split(split, picked, dims, origin[0])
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

    used = [(size, count) for size, count in zip(sizes, counts, strict=True) if count]
    return split, used


def _passes(
    dimensions: list[_Dims], anchor: tuple[int, int], grid: int, *, shifted: bool
) -> Iterator[tuple[int, tuple[int, int]]]:
    """``(size index, lattice origin)`` in the order to try them: every size
    from ``anchor``, then the last listed (the smallest) from each shifted
    origin, to reach free space its one lattice steps over."""
    x, y = (-(-v // grid) * grid for v in anchor)
    for index in range(len(dimensions)):
        yield index, (x, y)
    if shifted:
        last = len(dimensions) - 1
        # Round half a pitch down to a representable manufacturing-grid point.
        dx = dimensions[last].pitch_x // (2 * grid) * grid
        dy = dimensions[last].pitch_y // (2 * grid) * grid
        yield last, (x + dx, y)
        yield last, (x, y + dy)
        yield last, (x + dx, y + dy)


def _grid_and_gaps(
    rule: FillRule, dbu: float, manufacturing_grid_um: float | None
) -> tuple[int, int, int]:
    """The lattice alignment and minimum gaps, in database units."""
    if manufacturing_grid_um is None:
        gx, gy = (round(v / dbu) for v in rule.fill_gap_um)
        return 1, gx, gy

    # For a grid of p/q DBU in lowest terms, its representable coordinates
    # are multiples of p DBU. Both ends of every tile must lie on that grid.
    grid = dbu_units(manufacturing_grid_um, dbu).numerator
    for size in rule.fill_sizes_um:
        if any(dbu_units(v, dbu) % grid for v in size):
            raise FillError(
                f"layer {rule.name}: fill size {size} um cannot be represented "
                f"on the {manufacturing_grid_um} um manufacturing grid at dbu {dbu} um"
            )
    gx, gy = (ceil(dbu_units(v, dbu) / grid) * grid for v in rule.fill_gap_um)
    return grid, gx, gy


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
