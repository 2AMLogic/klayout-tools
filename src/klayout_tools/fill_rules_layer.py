"""Placement of the ``layers`` entries of ``klt fill --rules``, and the
geometry and density accounting they share with pattern levels. An entry's
limits are checked over their own windows (:mod:`fill_windows`); a pattern
level's over the ``--window`` tiling here. Only ``klayout.db`` is used.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from .fill import FillError, _area, _layer_region, _windows
from .fill_rules_enclosure import enclosed_candidates
from .fill_rules_file import FillRule
from .fill_rules_pattern import PatternLevel
from .fill_rules_spacing import free_area
from .fill_windows import Limit, Tiling, Tilings, choose_fill

#: A level's window counts as at a density limit while it is within this of
#: it, so a limit that is exactly met is neither refused nor reported as missed.
DENSITY_EPS = 1e-9


class _Dims(NamedTuple):
    """A rule's fill rectangle and lattice in database units."""

    width: int
    length: int
    pitch_x: int
    pitch_y: int
    anchored: bool


class _Placement(NamedTuple):
    """Boxes by destination and the level geometry used for the final report."""

    split: list[list[Any]]
    before: list[int]
    after: Any
    limits: list[Limit]


class _Tiling:
    """The density windows over a boundary, each clipped to it, and the
    regular lattice (``fill._windows``) they tile."""

    def __init__(self, kdb: Any, bounds: Any, window_dbu: int) -> None:
        self.window_dbu = window_dbu
        self.windows = _windows(kdb, bounds, window_dbu)
        self.regions = [kdb.Region(win) & bounds for win in self.windows]
        self.areas: list[float] = [_area(region) for region in self.regions]
        box = bounds.bbox()
        self.origin = (box.left, box.bottom)
        self.columns = -(-(box.right - box.left) // window_dbu)

    def covered(self, region: Any) -> list[float]:
        """``region``'s area inside each window, in dbu^2."""
        return [
            _area(region & window) if area else 0.0
            for window, area in zip(self.regions, self.areas, strict=True)
        ]

    def overlapped(self, tile: Any) -> list[tuple[int, float]]:
        """(window index, the tile's area inside it) for every window the tile
        lies in: one entry per window for a tile that crosses an edge.

        The index arithmetic relies on ``fill._windows`` listing its windows
        row by row from the lower left. A tile lies inside the boundary, so
        intersecting it with the unclipped window square is enough."""
        origin_x, origin_y = self.origin
        step = self.window_dbu
        out: list[tuple[int, float]] = []
        first_row = (tile.bottom - origin_y) // step
        last_row = (tile.top - 1 - origin_y) // step
        first_col = (tile.left - origin_x) // step
        last_col = (tile.right - 1 - origin_x) // step
        for row in range(first_row, last_row + 1):
            bottom = origin_y + row * step
            overlap_y = min(tile.top, bottom + step) - max(tile.bottom, bottom)
            for col in range(first_col, last_col + 1):
                index = row * self.columns + col
                if self.areas[index] > 0 and overlap_y > 0:
                    left = origin_x + col * step
                    overlap_x = min(tile.right, left + step) - max(tile.left, left)
                    if overlap_x > 0:
                        out.append((index, overlap_x * overlap_y))
        return out


def _level_geometry(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    lay: tuple[int, int],
    fill_layers: Sequence[tuple[int, int]],
    placed: dict[tuple[int, int], list[Any]],
) -> Any:
    """``lay``'s drawn shapes, the fill the input holds on ``fill_layers`` and
    what this run has ``placed`` there, unmerged: with sloped edges, merging
    the drawing before adding tiles can snap different vertices."""
    region = kdb.Region()
    for layer in dict.fromkeys((lay, *fill_layers)):
        index = layout.find_layer(*layer)
        if index is not None:
            region.insert(top_cell.begin_shapes_rec(index))
    for layer in fill_layers:
        for box in placed.get(layer, []):
            region.insert(box)
    return region


def _free(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    entry: FillRule | PatternLevel,
    area: Any,
    dbu: float,
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
) -> tuple[Any, Any]:
    """``(drawn, free)`` of a pattern level: its drawing layer and fill
    destination merged, and what of ``area`` its fill may occupy
    (:func:`~klayout_tools.fill_rules_spacing.free_area`)."""
    drawn = _layer_region(kdb, layout, top_cell, entry.layer)
    for fill_layer in entry.fill_layers:
        drawn = drawn + _layer_region(kdb, layout, top_cell, fill_layer)
    drawn.merge()
    free = free_area(kdb, layout, top_cell, entry, drawn, area, file_rules, placed, dbu)
    return drawn, free


def _fill_rule(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    source: Any,
    area: Any,
    tilings: Tilings,
    dbu: float,
    coverage: Callable[[tuple[int, int]], Any],
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
) -> _Placement:
    """Choose sites against the current layout and group them by destination.

    ``source`` is the entry's :func:`_level_geometry` before its fill, and
    ``coverage`` that of any drawing layer a sum names. ``file_rules``
    includes all entries and pattern levels. ``placed`` groups the new boxes
    placed so far by fill layer, for spacing and enclosure checks.
    """
    drawn = source.merged()
    free = free_area(kdb, layout, top_cell, rule, drawn, area, file_rules, placed, dbu)

    measuring = tilings.measuring
    before = measuring.covered(drawn)
    marker = kdb.Region()
    for lay in rule.exempt_layers:
        marker = marker + _layer_region(kdb, layout, top_cell, lay)
    marker.merge()
    limits: list[Limit] = []
    if rule.min_density is not None or rule.sum_min is not None:
        limits += _minimums(rule, drawn, before, marker, tilings, measuring, coverage)
    if rule.max_density is not None:
        tiling = tilings.of(rule, "max")
        limits.append(
            Limit(
                tiling,
                before if tiling is measuring else tiling.covered(drawn),
                rule.max_density,
                tiling.exempted(marker),
                "max",
            )
        )
    dims = _dims(rule, dbu)
    cands = _candidates(kdb, free, dims)
    if rule.enclosed_by:
        cands = enclosed_candidates(
            kdb, layout, top_cell, rule.enclosed_by, cands, placed, dbu
        )
    chosen, after = choose_fill(source, drawn, cands, limits)
    split = _split(rule, chosen, dims, free)
    return _Placement(split, before, after, limits)


def _minimums(
    rule: FillRule,
    drawn: Any,
    before: list[int],
    marker: Any,
    tilings: Tilings,
    measuring: Tiling,
    coverage: Callable[[tuple[int, int]], Any],
) -> list[Limit]:
    """The rule's minimums over the minimum's windows, none of them held
    where a window touches ``marker``: its own, then the summed one, whose
    starting coverage adds the other layers' as the output will hold them."""
    tiling = tilings.of(rule, "min")
    exempt = tiling.exempted(marker)
    start = before if tiling is measuring else tiling.covered(drawn)
    minimums: list[Limit] = []
    if rule.min_density is not None:
        minimums.append(Limit(tiling, start, rule.min_density, exempt, "min"))
    if rule.sum_min is not None:
        summed = _summed_areas(tiling, start, rule.sum_min.layers, coverage)
        others = [total - own for total, own in zip(summed, start, strict=True)]
        minimums.append(
            Limit(tiling, summed, rule.sum_min.min_density, exempt, "sum_min", others)
        )
    return minimums


def _summed_areas(
    tiling: Tiling,
    own: list[int],
    layers: tuple[tuple[int, int], ...],
    coverage: Callable[[tuple[int, int]], Any],
) -> list[int]:
    summed = own.copy()
    for lay in layers:
        for index, area in enumerate(tiling.covered(coverage(lay).merged())):
            summed[index] += area
    return summed


def _region(kdb: Any, boxes: list[Any]) -> Any:
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region


def _dims(rule: FillRule, dbu: float) -> _Dims:
    """The rule's rectangle and lattice in database units.

    Check that the independently rounded pitch still includes the rounded
    rectangle and gap on each axis.
    """
    width, length = (round(value / dbu) for value in rule.fill_size_um)
    if width <= 0 or length <= 0:
        raise FillError(
            f"--rules layer {rule.name}: fill_size_um too small to represent "
            "at this dbu"
        )
    gap_x, gap_y = (round(value / dbu) for value in rule.fill_gap_um)
    least = (width + gap_x, length + gap_y)
    if rule.grid_um is None:
        return _Dims(width, length, *least, False)
    pitch_x, pitch_y = (round(value / dbu) for value in rule.grid_um)
    for axis, pitch in enumerate((pitch_x, pitch_y)):
        if pitch < least[axis]:
            raise FillError(
                f"--rules layer {rule.name}: grid_um[{axis}] {rule.grid_um[axis]} "
                f"rounds to {pitch} database units (dbu {dbu} um), below the "
                f"{least[axis]} that fill_size_um[{axis}] + fill_gap_um[{axis}] "
                "round to"
            )
    return _Dims(width, length, pitch_x, pitch_y, True)


def _candidates(kdb: Any, free: Any, dims: _Dims) -> list[Any]:
    """Fill rectangles on the lattice, fully inside ``free``, in (y, x) order.

    With an alignment grid the lattice is counted from the layout origin,
    else from the free area's lower-left corner. Tiles stay separate even
    where they touch.
    """
    box = free.bbox()
    if box.empty():
        return []
    anchor_x, anchor_y = _anchor(box, dims)
    rects = kdb.Region()
    rects.merged_semantics = False
    first_row = (box.bottom - anchor_y - dims.length) // dims.pitch_y + 1
    last_row = (box.top - 1 - anchor_y) // dims.pitch_y
    first_col = (box.left - anchor_x - dims.width) // dims.pitch_x + 1
    last_col = (box.right - 1 - anchor_x) // dims.pitch_x
    for row in range(first_row, last_row + 1):
        y = anchor_y + row * dims.pitch_y
        for col in range(first_col, last_col + 1):
            x = anchor_x + col * dims.pitch_x
            rects.insert(kdb.Box(x, y, x + dims.width, y + dims.length))
    boxes = [polygon.bbox() for polygon in rects.inside(free).each()]
    boxes.sort(key=lambda b: (b.bottom, b.left))
    return boxes


def _anchor(box: Any, dims: _Dims) -> tuple[int, int]:
    """The layout origin with an alignment grid, else the free area's corner."""
    return (0, 0) if dims.anchored else (box.left, box.bottom)


def _split(
    rule: FillRule, chosen: list[Any], dims: _Dims, free: Any
) -> list[list[Any]]:
    """Group the selected boxes by destination, in rules-file order.

    With two destinations, even and odd lattice columns go to the first and
    second destination, respectively, regardless of which sites were selected.
    """
    if len(rule.fill_layers) == 1:
        return [chosen]
    groups: list[list[Any]] = [[], []]
    if chosen:
        anchor_x, _ = _anchor(free.bbox(), dims)
        for box in chosen:
            groups[((box.left - anchor_x) // dims.pitch_x) % 2].append(box)
    return groups


def _limits(
    entry: FillRule | PatternLevel, areas: Sequence[float]
) -> tuple[list[float] | None, list[float] | None]:
    """Per window, the covered area below which it misses ``min_density``
    and the area above which it exceeds ``max_density`` (``None``: no limit)."""
    floors = caps = None
    if entry.min_density is not None:
        floors = [(entry.min_density - DENSITY_EPS) * area for area in areas]
    if entry.max_density is not None:
        caps = [(entry.max_density + DENSITY_EPS) * area for area in areas]
    return floors, caps
