"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
layer and that layer's own spacing, fill rectangle, alignment grid, keep-out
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

A ``patterns`` entry is a unit of rectangles on several fill layers, repeated
on a lattice of its ``pitch_um`` counted from the layout origin and placed as
a whole at each site. The site is used only when every member lies in its
level's free area, and when the members' summed clipped area passes no
level's maximum in any window they touch. A site is placed where a level
with a minimum still lacks it; without minimums every eligible site is
filled, subject to the maximums. Each level is accounted and reported like a
``layers`` entry.

Not a sign-off density check either (see ``fill.py``). Headless invariant:
only ``klayout.db`` (``Region`` booleans) is used.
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
from .fill_rules_file import (
    FillPattern,
    FillRule,
    FillRules,
    PatternLevel,
    load_fill_rules,
)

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


class _Member(NamedTuple):
    """A pattern member in database units: its offset from the tile origin,
    its rectangle and the index of its level."""

    dx: int
    dy: int
    width: int
    height: int
    level: int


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
    the run to those drawing layers of the file: an entry whose drawing
    layer is named runs, and a pattern only when all of its levels' are.
    Returns a dict::

        {
            "schema_version": 1, "file": ..., "output": ..., "pdk": None,
            "rules": ..., "top_cell": ..., "dbu_um": ..., "boundary_um": ...,
            "window_um": ..., "spacing_um": None, "fill_size_um": None,
            "fill_gap_um": None, "target_density": None, "status": "filled",
            "layers": [
                {"layer": "l/d", "fill_layer": "l/d", "fill_shape_count": n,
                 "density_before": {"min","max","mean"},
                 "density_after": {"min","max","mean"},
                 "target_reached": bool | None,
                 "spacing_um": f, "fill_size_um": [w, l],
                 "fill_gap_um": [gx, gy], "grid_um": [x, y] | None,
                 "exclude_layers": ["l/d", ...],
                 "min_density": f | None, "max_density": f | None,
                 "misses": [{"window_um": {"left","bottom","right","top",
                                             "width","height"},
                              "missed": "min" | "max", "density_after": f}]},
            ],
            "patterns": [
                {"pitch_um": [x, y], "placement_count": n,
                 "members": [{"fill_layer": "l/d", "offset_um": [x, y],
                              "size_um": [w, h]}],
                 "levels": [a layer entry without fill_size_um, fill_gap_um
                            and grid_um]},
            ],
        }

    ``target_reached`` is ``None`` for a level with neither density limit,
    else ``False`` when it has a miss. The output is refused when its name
    selects Magic output or when it names the input, exactly as
    :func:`~klayout_tools.fill.run_fill` refuses it.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map, a bad
    boundary or an unreadable layout.
    """
    rules, patterns = _chosen(load_fill_rules(rules_path), layers)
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
        report, chosen = _fill_rule(
            kdb, layout, top_cell, rule, bounds, excluded, tiling, dbu
        )
        reports.append(report)
        new_shapes.append((rule.fill_layer, chosen))

    pattern_reports: list[dict[str, Any]] = []
    for index, pattern in enumerate(patterns):
        report, added = _fill_pattern(
            kdb,
            layout,
            top_cell,
            pattern,
            f"patterns[{index}]",
            bounds,
            excluded,
            tiling,
            dbu,
        )
        pattern_reports.append(report)
        new_shapes.extend(added)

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
        "patterns": pattern_reports,
    }


def _chosen(
    rules: FillRules, layers: list[tuple[int, int]] | None
) -> tuple[list[FillRule], list[FillPattern]]:
    """The file's entries and patterns narrowed to ``layers`` (``None``: all
    of them), in file order. An entry runs when its drawing layer is named;
    a pattern only when every drawing layer of its levels is, since a tile
    is never split."""
    if layers is None:
        return rules.layers, rules.patterns
    if not layers:
        raise FillError("layer set is empty: at least one layer required")
    mapped = {rule.layer for rule in rules.layers}
    mapped.update(level.layer for p in rules.patterns for level in p.levels)
    unknown = [f"{lay[0]}/{lay[1]}" for lay in layers if tuple(lay) not in mapped]
    if unknown:
        raise FillError("no --rules entry for drawing layer(s): " + ", ".join(unknown))
    wanted = {tuple(lay) for lay in layers}
    entries = [rule for rule in rules.layers if rule.layer in wanted]
    patterns = [
        p for p in rules.patterns if all(level.layer in wanted for level in p.levels)
    ]
    return entries, patterns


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
    bounds: Any,
    excluded: Any,
    dbu: float,
) -> tuple[Any, Any]:
    """``(drawn, free)`` of an entry or a pattern level: its drawing layer
    and its fill layer merged, and the boundary minus the exclusion boxes,
    its keep-out layers and the drawn shapes grown by its spacing."""
    drawn = _layer_region(kdb, layout, top_cell, entry.layer) + _layer_region(
        kdb, layout, top_cell, entry.fill_layer
    )
    drawn.merge()
    blocked = excluded
    for marker in entry.exclude_layers:
        blocked = blocked + _layer_region(kdb, layout, top_cell, marker)
    spacing_dbu = round(entry.spacing_um / dbu)
    keep_off = drawn.sized(spacing_dbu) if spacing_dbu else drawn
    free = bounds - blocked - keep_off
    free.merge()
    return drawn, free


def _fill_rule(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    bounds: Any,
    excluded: Any,
    tiling: _Tiling,
    dbu: float,
) -> tuple[dict[str, Any], list[Any]]:
    """Fill one rule's drawing layer; return ``(report entry, boxes)``."""
    drawn, free = _free(kdb, layout, top_cell, rule, bounds, excluded, dbu)
    before = tiling.covered(drawn)
    floors, caps = _limits(rule, tiling.areas)
    cands = _candidates(kdb, free, _dims(rule, dbu))
    chosen = _select(cands, before, tiling, floors, caps)
    added = kdb.Region()
    for box in chosen:
        added.insert(box)
    after = drawn + added
    after.merge()
    covered = tiling.covered(after)
    geometry = {
        "fill_size_um": list(rule.fill_size_um),
        "fill_gap_um": list(rule.fill_gap_um),
        "grid_um": list(rule.grid_um) if rule.grid_um is not None else None,
    }
    return (
        _entry(rule, chosen, before, covered, tiling, floors, caps, dbu, geometry),
        chosen,
    )


def _dims(rule: FillRule, dbu: float) -> _Dims:
    """The rule's rectangle and lattice in database units."""
    width, length = (round(value / dbu) for value in rule.fill_size_um)
    if width <= 0 or length <= 0:
        raise FillError(
            f"--rules layer {rule.name}: fill_size_um too small to represent "
            "at this dbu"
        )
    if rule.grid_um is None:
        gap_x, gap_y = (round(value / dbu) for value in rule.fill_gap_um)
        return _Dims(width, length, width + gap_x, length + gap_y, False)
    pitch_x, pitch_y = (round(value / dbu) for value in rule.grid_um)
    return _Dims(width, length, pitch_x, pitch_y, True)


def _candidates(kdb: Any, free: Any, dims: _Dims) -> list[Any]:
    """Fill rectangles on the lattice, fully inside ``free``, in (y, x) order.

    With an alignment grid the lattice is counted from the layout origin,
    else from the boundary's lower-left corner. Tiles stay separate even
    where they touch.
    """
    box = free.bbox()
    if box.empty():
        return []
    anchor_x, anchor_y = (0, 0) if dims.anchored else (box.left, box.bottom)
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


class _Level:
    """A pattern level over a run: its drawn shapes, its free area, which
    member rectangles at the candidate sites lie in it, the density
    accounting and the rectangles placed so far."""

    def __init__(
        self,
        kdb: Any,
        index: int,
        level: PatternLevel,
        drawn: Any,
        free: Any,
        members: Sequence[_Member],
        sites: Sequence[tuple[int, int]],
        tiling: _Tiling,
    ) -> None:
        self.level = level
        self.drawn = drawn
        self.before = tiling.covered(drawn)
        self.floors, self.caps = _limits(level, tiling.areas)
        self.have = list(self.before)
        self.boxes: list[Any] = []
        rects = kdb.Region()
        rects.merged_semantics = False
        for x, y in sites:
            for member in members:
                if member.level == index:
                    left, bottom = x + member.dx, y + member.dy
                    rects.insert(
                        kdb.Box(
                            left, bottom, left + member.width, bottom + member.height
                        )
                    )
        self.inside = {
            (b.left, b.bottom, b.right, b.top)
            for b in (p.bbox() for p in rects.inside(free).each())
        }

    def admits(self, tile: Any) -> bool:
        return _corners(tile) in self.inside

    def passes(self, added: dict[int, float]) -> bool:
        """The maximum holds in every window the added area lies in."""
        return self.caps is None or all(
            self.have[i] + a <= self.caps[i] for i, a in added.items()
        )

    def lacks(self, added: dict[int, float]) -> bool:
        """A window the added area lies in is still below the minimum."""
        return self.floors is not None and any(
            self.have[i] < self.floors[i] for i in added
        )


def _corners(box: Any) -> tuple[int, int, int, int]:
    return box.left, box.bottom, box.right, box.top


def _fill_pattern(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    pattern: FillPattern,
    where: str,
    bounds: Any,
    excluded: Any,
    tiling: _Tiling,
    dbu: float,
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], list[Any]]]]:
    """Place one pattern at every site that takes it; return ``(report
    entry, [(fill layer, boxes)])``."""
    pitch_x, pitch_y, members = _pattern_dims(pattern, where, dbu)
    sites = _sites(bounds.bbox(), members, pitch_x, pitch_y)
    levels = [
        _Level(
            kdb,
            index,
            level,
            *_free(kdb, layout, top_cell, level, bounds, excluded, dbu),
            members,
            sites,
            tiling,
        )
        for index, level in enumerate(pattern.levels)
    ]
    placed = 0
    for x, y in sites:
        tiles = [
            kdb.Box(x + m.dx, y + m.dy, x + m.dx + m.width, y + m.dy + m.height)
            for m in members
        ]
        if not all(
            levels[m.level].admits(tile) for tile, m in zip(tiles, members, strict=True)
        ):
            continue
        added: list[dict[int, float]] = [{} for _ in levels]
        for tile, member in zip(tiles, members, strict=True):
            for index, area in tiling.overlapped(tile):
                grown = added[member.level]
                grown[index] = grown.get(index, 0.0) + area
        if not all(state.passes(add) for state, add in zip(levels, added, strict=True)):
            continue
        if any(state.floors is not None for state in levels) and not any(
            state.lacks(add) for state, add in zip(levels, added, strict=True)
        ):
            continue
        placed += 1
        for state, add in zip(levels, added, strict=True):
            for index, area in add.items():
                state.have[index] += area
        for tile, member in zip(tiles, members, strict=True):
            levels[member.level].boxes.append(tile)

    entries: list[dict[str, Any]] = []
    written: list[tuple[tuple[int, int], list[Any]]] = []
    for state in levels:
        region = kdb.Region()
        for box in state.boxes:
            region.insert(box)
        after = state.drawn + region
        after.merge()
        entries.append(
            _entry(
                state.level,
                state.boxes,
                state.before,
                tiling.covered(after),
                tiling,
                state.floors,
                state.caps,
                dbu,
                {},
            )
        )
        written.append((state.level.fill_layer, state.boxes))
    report = {
        "pitch_um": list(pattern.pitch_um),
        "placement_count": placed,
        "members": [
            {
                "fill_layer": _layer_name(m.fill_layer),
                "offset_um": list(m.offset_um),
                "size_um": list(m.size_um),
            }
            for m in pattern.members
        ],
        "levels": entries,
    }
    return report, written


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
    return pitch_x, pitch_y, members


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


def _densities(covered: Sequence[float], areas: Sequence[float]) -> list[float]:
    return [c / area for c, area in zip(covered, areas, strict=True) if area > 0]


def _entry(
    entry: FillRule | PatternLevel,
    chosen: list[Any],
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
    return {
        "layer": entry.name,
        "fill_layer": _layer_name(entry.fill_layer),
        "fill_shape_count": len(chosen),
        "density_before": _density_stats_of(_densities(before, tiling.areas)),
        "density_after": _density_stats_of(_densities(after, tiling.areas)),
        "target_reached": not misses if targeted else None,
        "spacing_um": entry.spacing_um,
        **geometry,
        "exclude_layers": [_layer_name(marker) for marker in entry.exclude_layers],
        "min_density": entry.min_density,
        "max_density": entry.max_density,
        "misses": misses,
    }
