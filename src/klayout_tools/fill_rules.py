"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
layers and that layer's own spacing, fill sizes, alignment grid, keep-out
layers and density limits. Everything else is the built-in fill's (``fill.py``):
blockers are the drawn shapes and any fill already on the fill layer, free
area is the boundary minus the blockers, the exclusion boxes and the rule's
keep-out layers, and fill goes into the top cell.

With ``min_density`` / ``max_density`` a window is filled until it reaches the
minimum and never past the maximum, counting every tile's clipped area in
each window it overlaps: a tile that crosses a window edge is one tile for
all of them, refused if any would exceed the maximum. Afterwards a window
still below the minimum, or above the maximum from drawn geometry alone, is
listed in that layer's ``misses``. The built-in path keeps its own selection
and accounting, which this module does not touch.

A rule with two fill layers splits its level's fill over the two
destinations: the sites are selected once, over the drawing geometry and the
fill already on either destination, and the lattice columns then alternate
between them (an even column goes to the first, an odd one to the second),
so every tile keeps the rule's gap from every other, whichever destination
each goes to.

Not a sign-off density check either (see ``fill.py``). Headless invariant:
only ``klayout.db`` (``Region`` booleans) is used.

A rule may list several rectangles (``fill_size_um`` as an array of pairs).
They are tried in the order written, so the largest is listed first: where
one does not fit, the next is used. Every later one keeps the gap, per axis,
from the fill already chosen, never overlaps it, shares the lattice's origin
and counts toward the same density totals. The report names the sizes that
added fill.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from ._layout import bbox_um_dict
from .fill import (
    DEFAULT_WINDOW_UM,
    FillError,
    _area,
    _density_stats_of,
    _exclusion_region,
    _finite_positive,
    _layer_region,
    _load_scene,
    _require_safe_output,
    _windows,
    _write_fill,
)
from .fill_rules_file import FillRule, load_fill_rules

#: A window counts as at a density limit while it is within this of it, so a
#: limit that is exactly met is neither refused nor reported as missed.
DENSITY_EPS = 1e-9


class _Dims(NamedTuple):
    """A rule's fill rectangle and lattice in database units."""

    width: int
    length: int
    pitch_x: int
    pitch_y: int


def run_fill_rules(
    layout_path: str,
    rules_path: str,
    output_path: str,
    layers: list[tuple[int, int]] | None = None,
    boundary: str | None = None,
    extent_um: tuple[float, float, float, float] | None = None,
    exclude_um: list[tuple[float, float, float, float]] | None = None,
    window_um: float = DEFAULT_WINDOW_UM,
    top: str | None = None,
) -> dict[str, Any]:
    """Fill every rule of ``rules_path`` and write the result to
    ``output_path`` (the input file is never modified). ``layers`` narrows
    the run to those drawing layers of the file. Returns a dict::

        {
            "schema_version": 1, "file": ..., "output": ..., "pdk": None,
            "rules": ..., "top_cell": ..., "dbu_um": ..., "boundary_um": ...,
            "window_um": ..., "spacing_um": None, "fill_size_um": None,
            "fill_gap_um": None, "target_density": None, "status": "filled",
            "layers": [
                {"layer": "l/d", "fill_layer": "l/d", "fill_shape_count": n,
                 "fill_counts": {"l/d": n},
                 "density_before": {"min","max","mean"},
                 "density_after": {"min","max","mean"},
                 "target_reached": bool | None,
                 "spacing_um": f, "fill_size_um": [w, l],
                 "fill_sizes_used": [{"fill_size_um": [w, l],
                                      "fill_shape_count": n}, ...],
                 "fill_gap_um": [gx, gy], "grid_um": [x, y] | None,
                 "exclude_layers": ["l/d", ...],
                 "min_density": f | None, "max_density": f | None,
                 "misses": [{"window_um": {"left","bottom","right","top",
                                            "width","height"},
                             "missed": "min" | "max", "density_after": f}]},
            ],
        }

    A rule with two fill layers reports ``fill_layer`` as the list of the two
    ``"l/d"`` names and ``fill_counts`` holds, per destination, how many of
    the ``fill_shape_count`` new shapes went there, zero included.
    ``fill_size_um`` is the first rectangle the rule lists and
    ``fill_sizes_used`` lists each rectangle that added fill, in order,
    with its number of shapes. Both sets of counts sum to ``fill_shape_count``.
    ``target_reached`` is ``None`` for a layer with neither density limit,
    else ``False`` when it has a miss. The output is refused when its name
    selects Magic output or when it names the input, exactly as
    :func:`~klayout_tools.fill.run_fill` refuses it.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map, a bad
    boundary or an unreadable layout.
    """
    rules = _chosen_rules(load_fill_rules(rules_path), layers)
    window = _finite_positive(window_um, "--window")
    _require_safe_output(layout_path, output_path)

    layout, kdb, dbu, top_cell, bounds = _load_scene(
        layout_path, top, boundary, extent_um
    )
    window_dbu = round(window / dbu)
    if window_dbu <= 0:
        raise FillError("--window too small to represent at this dbu")
    excluded = _exclusion_region(kdb, exclude_um, dbu)
    tiling = _Tiling(kdb, bounds, window_dbu)

    new_shapes: list[tuple[tuple[int, int], list[Any]]] = []
    reports: list[dict[str, Any]] = []
    for rule in rules:
        report, per_layer = _fill_rule(
            kdb, layout, top_cell, rule, bounds, excluded, tiling, dbu
        )
        reports.append(report)
        new_shapes.extend(per_layer)

    _write_fill(layout, top_cell, new_shapes, output_path)

    return {
        "schema_version": 1,
        "file": layout_path,
        "output": output_path,
        "pdk": None,
        "rules": rules_path,
        "top_cell": top_cell.name,
        "dbu_um": dbu,
        "boundary_um": bbox_um_dict(bounds.bbox(), dbu),
        "window_um": window,
        "spacing_um": None,
        "fill_size_um": None,
        "fill_gap_um": None,
        "target_density": None,
        "status": "filled",
        "layers": reports,
    }


def _chosen_rules(
    rules: list[FillRule], layers: list[tuple[int, int]] | None
) -> list[FillRule]:
    """``rules`` narrowed to ``layers`` (``None``: every rule), in file order."""
    if layers is None:
        return rules
    if not layers:
        raise FillError("layer set is empty: at least one layer required")
    by_layer = {rule.layer: rule for rule in rules}
    unknown = [f"{lay[0]}/{lay[1]}" for lay in layers if tuple(lay) not in by_layer]
    if unknown:
        raise FillError("no --rules entry for drawing layer(s): " + ", ".join(unknown))
    wanted = {tuple(lay) for lay in layers}
    return [rule for rule in rules if rule.layer in wanted]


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


def _fill_rule(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    bounds: Any,
    excluded: Any,
    tiling: _Tiling,
    dbu: float,
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], list[Any]]]]:
    """Fill one rule's drawing layer; return ``(report entry, boxes)``,
    the boxes grouped under each of the rule's fill layers, in file order.
    Each size is selected against the drawing layer, the fill already on
    every destination and earlier sizes, then shared out (``_split``)."""
    drawn = _layer_region(kdb, layout, top_cell, rule.layer)
    for fill_layer in rule.fill_layers:
        drawn = drawn + _layer_region(kdb, layout, top_cell, fill_layer)
    drawn.merge()
    blocked = excluded
    for marker in rule.exclude_layers:
        blocked = blocked + _layer_region(kdb, layout, top_cell, marker)
    spacing_dbu = round(rule.spacing_um / dbu)
    keep_off = drawn.sized(spacing_dbu) if spacing_dbu else drawn
    free = bounds - blocked - keep_off
    free.merge()

    before = tiling.covered(drawn)
    floors, caps = _limits(rule, tiling.areas)
    have = list(before)
    free_box = free.bbox()
    anchor = (0, 0) if rule.grid_um is not None else (free_box.left, free_box.bottom)
    gap_x, gap_y = (round(value / dbu) for value in rule.fill_gap_um)
    sizes = rule.fill_sizes_um
    # Validate every size even when no more fill is needed.
    dimensions = [_dims(rule, i, dbu, gap_x, gap_y) for i in range(len(sizes))]
    reserved = kdb.Region()
    added = kdb.Region()
    split: list[list[Any]] = [[] for _ in rule.fill_layers]
    used: list[tuple[tuple[float, float], int]] = []
    picked: list[Any] = []
    for size, dims in zip(sizes, dimensions, strict=True):
        if floors is not None and all(
            area >= floor for area, floor in zip(have, floors, strict=True)
        ):
            break
        # Clip the previous size's expanded tiles to the free area's bounds
        # in Python integers before constructing KLayout boxes.
        for tile in picked:
            reserved.insert(
                kdb.Box(
                    max(tile.left - gap_x, free_box.left),
                    max(tile.bottom - gap_y, free_box.bottom),
                    min(tile.right + gap_x, free_box.right),
                    min(tile.top + gap_y, free_box.top),
                )
            )
        avail = free if reserved.is_empty() else free - reserved
        candidates = _candidates(kdb, avail, dims, anchor)
        picked = _select(candidates, have, tiling, floors, caps)
        if not picked:
            continue
        used.append((size, len(picked)))
        _split(split, picked, dims, anchor[0])
        for tile in picked:
            added.insert(tile)
    after = drawn + added
    after.merge()
    covered = tiling.covered(after)
    entry = _entry(rule, split, used, before, covered, tiling, floors, caps, dbu)
    return entry, list(zip(rule.fill_layers, split, strict=True))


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


def _candidates(kdb: Any, area: Any, dims: _Dims, anchor: tuple[int, int]) -> list[Any]:
    """Fill rectangles on the lattice, fully inside ``area``, in (y, x) order.

    Every size shares ``anchor``, the layout origin with an alignment grid
    or the lower-left corner of the rule's free area otherwise. Tiles stay
    separate even where they touch.
    """
    box = area.bbox()
    if box.empty():
        return []
    anchor_x, anchor_y = anchor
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
    boxes = [polygon.bbox() for polygon in rects.inside(area).each()]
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


def _limits(
    rule: FillRule, areas: Sequence[float]
) -> tuple[list[float] | None, list[float] | None]:
    """Per window, the covered area below which it misses ``min_density``
    and the area above which it exceeds ``max_density`` (``None``: no limit)."""
    floors = caps = None
    if rule.min_density is not None:
        floors = [(rule.min_density - DENSITY_EPS) * area for area in areas]
    if rule.max_density is not None:
        caps = [(rule.max_density + DENSITY_EPS) * area for area in areas]
    return floors, caps


def _select(
    cands: list[Any],
    have: list[float],
    tiling: _Tiling,
    floors: list[float] | None,
    caps: list[float] | None,
) -> list[Any]:
    """Candidates to add, in order. A tile goes in only if no window it lies
    in would pass the maximum, and at least one of them still lacks the
    minimum. ``have`` is each window's covered area so far; the tiles taken
    are added to it, so the totals carry from one listed size to the next."""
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


def _densities(covered: Sequence[float], areas: Sequence[float]) -> list[float]:
    return [c / area for c, area in zip(covered, areas, strict=True) if area > 0]


def _entry(
    rule: FillRule,
    split: list[list[Any]],
    used: list[tuple[tuple[float, float], int]],
    before: list[float],
    after: list[float],
    tiling: _Tiling,
    floors: list[float] | None,
    caps: list[float] | None,
    dbu: float,
) -> dict[str, Any]:
    """The per-layer report entry of a rule, with the windows it misses."""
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
    names = rule.fill_names
    return {
        "layer": rule.name,
        "fill_layer": names[0] if len(names) == 1 else names,
        "fill_shape_count": sum(len(boxes) for boxes in split),
        "fill_counts": dict(zip(names, (len(boxes) for boxes in split), strict=True)),
        "density_before": _density_stats_of(_densities(before, tiling.areas)),
        "density_after": _density_stats_of(_densities(after, tiling.areas)),
        "target_reached": not misses if targeted else None,
        "spacing_um": rule.spacing_um,
        "fill_size_um": list(rule.fill_size_um),
        "fill_sizes_used": [
            {"fill_size_um": list(size), "fill_shape_count": count}
            for size, count in used
        ],
        "fill_gap_um": list(rule.fill_gap_um),
        "grid_um": list(rule.grid_um) if rule.grid_um is not None else None,
        "exclude_layers": [
            f"{layer}/{datatype}" for layer, datatype in rule.exclude_layers
        ],
        "min_density": rule.min_density,
        "max_density": rule.max_density,
        "misses": misses,
    }
