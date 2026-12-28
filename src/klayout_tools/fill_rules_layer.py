"""Ordinary rules and the per-level geometry and density accounting shared
by ordinary and pattern fill. Only ``klayout.db`` is used.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from ._layout import bbox_um_dict
from .fill import FillError, _area, _density_stats_of, _layer_region, _windows
from .fill_rules_enclosure import enclosed_candidates
from .fill_rules_file import FillRule
from .fill_rules_pattern import PatternLevel
from .fill_rules_spacing import free_area, spacing_report

#: A window counts as at a density limit while it is within this of it, so a
#: limit that is exactly met is neither refused nor reported as missed.
DENSITY_EPS = 1e-9


class _Dims(NamedTuple):
    """A rule's fill rectangle and lattice in database units."""

    width: int
    length: int
    pitch_x: int
    pitch_y: int
    anchored: bool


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
    """``(drawn, free)`` of an entry or a pattern level: its drawing layer
    and fill destinations merged, and what of ``area`` its fill may occupy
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
    area: Any,
    tiling: _Tiling,
    dbu: float,
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], list[Any]]]]:
    """Return the report and the new boxes grouped by fill destination.

    Select sites against the drawing and existing fill on every destination
    before assigning each site to its destination. ``file_rules`` includes
    all entries and pattern levels. ``placed`` is the fill earlier rules
    placed, by fill layer, for spacing and enclosure checks.
    """
    drawn, free = _free(kdb, layout, top_cell, rule, area, dbu, file_rules, placed)
    before = tiling.covered(drawn)
    floors, caps = _limits(rule, tiling.areas)
    dims = _dims(rule, dbu)
    cands = _candidates(kdb, free, dims)
    if rule.enclosed_by:
        cands = enclosed_candidates(
            kdb, layout, top_cell, rule.enclosed_by, cands, placed, dbu
        )
    chosen = _select(cands, before, tiling, floors, caps)
    split = _split(rule, chosen, dims, free)
    fill_counts = dict(
        zip(rule.fill_names, (len(boxes) for boxes in split), strict=True)
    )
    after = drawn + _region(kdb, chosen)
    after.merge()
    covered = tiling.covered(after)
    geometry = {
        "fill_size_um": list(rule.fill_size_um),
        "fill_gap_um": list(rule.fill_gap_um),
        "grid_um": list(rule.grid_um) if rule.grid_um is not None else None,
    }
    return (
        _entry(rule, fill_counts, before, covered, tiling, floors, caps, dbu, geometry),
        list(zip(rule.fill_layers, split, strict=True)),
    )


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


def _select(
    cands: list[Any],
    before: list[float],
    tiling: _Tiling,
    floors: list[float] | None,
    caps: list[float] | None,
) -> list[Any]:
    """Candidates to add, in order. A tile goes in only if no window it lies
    in would pass the maximum, and at least one of them still lacks the
    minimum."""
    have = list(before)
    chosen: list[Any] = []
    for tile in cands:
        overlaps = tiling.overlapped(tile)
        if caps is not None and any(have[i] + a > caps[i] for i, a in overlaps):
            continue
        if floors is not None and all(have[i] >= floors[i] for i, a in overlaps):
            continue
        chosen.append(tile)
        for i, a in overlaps:
            have[i] += a
    return chosen


def _layer_name(layer: tuple[int, int]) -> str:
    return f"{layer[0]}/{layer[1]}"


def _densities(covered: Sequence[float], areas: Sequence[float]) -> list[float]:
    return [c / area for c, area in zip(covered, areas, strict=True) if area > 0]


def _entry(
    entry: FillRule | PatternLevel,
    fill_counts: dict[str, int],
    before: list[float],
    after: list[float],
    tiling: _Tiling,
    floors: list[float] | None,
    caps: list[float] | None,
    dbu: float,
    geometry: dict[str, Any],
) -> dict[str, Any]:
    """The per-layer report entry of an entry or a pattern level, with the
    windows it misses. ``geometry`` is a ``layers`` entry's rectangle."""
    misses: list[dict[str, Any]] = []
    for index, (area, window_area) in enumerate(zip(after, tiling.areas, strict=True)):
        if window_area <= 0:
            continue
        if floors is not None and area < floors[index]:
            missed = "min"
        elif caps is not None and area > caps[index]:
            missed = "max"
        else:
            continue
        misses.append(
            {
                "window_um": bbox_um_dict(tiling.windows[index], dbu),
                "missed": missed,
                "density_after": round(area / window_area, 6),
            }
        )
    targeted = floors is not None or caps is not None
    names = list(fill_counts)
    return {
        "layer": entry.name,
        "fill_layer": names[0] if len(names) == 1 else names,
        "fill_shape_count": sum(fill_counts.values()),
        **({"fill_counts": fill_counts} if isinstance(entry, FillRule) else {}),
        "density_before": _density_stats_of(_densities(before, tiling.areas)),
        "density_after": _density_stats_of(_densities(after, tiling.areas)),
        "target_reached": not misses if targeted else None,
        "spacing_um": entry.spacing_um,
        **geometry,
        "exclude_layers": [_layer_name(marker) for marker in entry.exclude_layers],
        **spacing_report(entry),
        "min_density": entry.min_density,
        "max_density": entry.max_density,
        **(_enclosure_entry(entry) if isinstance(entry, FillRule) else {}),
        "misses": misses,
    }


def _enclosure_entry(rule: FillRule) -> dict[str, Any]:
    """A ``layers`` entry's ``enclosed_by`` report field."""
    return {
        "enclosed_by": [
            {
                "fill_layer": _layer_name(group.fill_layer),
                "drawn_layers": [_layer_name(layer) for layer in group.drawn_layers],
                "margin_um": group.margin_um,
            }
            for group in rule.enclosed_by
        ]
    }
