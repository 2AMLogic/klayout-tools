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

A rule with two fill layers splits its level's fill over the two
destinations: the sites are selected once, over the drawing geometry and the
fill already on either destination, and the lattice columns then alternate
between them (an even column goes to the first, an odd one to the second),
so every tile keeps the rule's gap from every other, whichever destination
each goes to.

An entry's ``enclosed_by`` groups tie its fill to another entry's: a
candidate is kept only where it lies inside every group by the group's
margin, where a group is the union of its fill layer's shapes (those of the
input and those placed in this run) and its drawn layers
(:mod:`fill_rules_enclosure`). That filters the entry's own lattice;
spacing, keep-outs and the density limits apply as before. The producers are
filled first, whatever the file order, and the report keeps the file order.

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
from .fill_rules_enclosure import enclosed_candidates
from .fill_rules_file import FillRule, fill_order, load_fill_rules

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
    the run to those drawing layers of the file, and must then include every
    entry whose fill a chosen entry's ``enclosed_by`` names. Returns a
    dict::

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
                 "fill_gap_um": [gx, gy], "grid_um": [x, y] | None,
                 "exclude_layers": ["l/d", ...],
                 "min_density": f | None, "max_density": f | None,
                 "enclosed_by": [{"fill_layer": "l/d", "drawn_layers": ["l/d"],
                                  "margin_um": f}],
                 "misses": [{"window_um": {"left","bottom","right","top",
                                            "width","height"},
                             "missed": "min" | "max", "density_after": f}]},
            ],
        }

    A rule with two fill layers reports ``fill_layer`` as the list of the two
    ``"l/d"`` names and ``fill_counts`` holds, per destination, how many of
    the ``fill_shape_count`` new shapes went there, zero included.
    ``target_reached`` is ``None`` for a layer with neither density limit,
    else ``False`` when it has a miss. An entry with ``enclosed_by`` gets its
    fill only where it lies inside each group by the margin; those groups'
    producers are filled first, whatever the file order, while ``layers``
    follows the file order. The output is refused when its name selects
    Magic output or when it names the input, exactly as
    :func:`~klayout_tools.fill.run_fill` refuses it.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map or one
    that leaves out a needed producer, a bad boundary or an unreadable
    layout.
    """
    rules = load_fill_rules(rules_path)
    chosen = _chosen_rules(rules, layers)
    _check_producers(rules, chosen)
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

    needed = {group.fill_layer for rule in chosen for group in rule.enclosed_by}
    placed: dict[tuple[int, int], Any] = {}
    results: dict[tuple[int, int], tuple[dict[str, Any], list[Any]]] = {}
    for rule in fill_order(chosen):
        report, per_layer = _fill_rule(
            kdb, layout, top_cell, rule, bounds, excluded, tiling, dbu, placed
        )
        results[rule.layer] = (report, per_layer)
        for fill_layer, boxes in per_layer:
            if fill_layer in needed:
                placed[fill_layer] = _region(kdb, boxes)
    new_shapes = [pair for rule in chosen for pair in results[rule.layer][1]]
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
        "layers": [results[rule.layer][0] for rule in chosen],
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


def _check_producers(rules: list[FillRule], chosen: list[FillRule]) -> None:
    """``chosen`` holds every entry whose fill a chosen entry must lie
    inside: without its producer, that fill would be placed against the
    input's alone, and go where the run's fill is not."""
    producers = {layer: rule for rule in rules for layer in rule.fill_layers}
    selected = {layer for rule in chosen for layer in rule.fill_layers}
    omitted = [
        f"{producers[group.fill_layer].name}, whose fill on "
        f"{group.fill_layer[0]}/{group.fill_layer[1]} must enclose the fill "
        f"of {rule.name} (enclosed_by[{index}])"
        for rule in chosen
        for index, group in enumerate(rule.enclosed_by)
        if group.fill_layer not in selected
    ]
    if omitted:
        raise FillError("--layers omits " + "; ".join(omitted))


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
    placed: dict[tuple[int, int], Any],
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], list[Any]]]]:
    """Fill one rule's drawing layer; return ``(report entry, boxes)``,
    the boxes grouped under each of the rule's fill layers, in file order.
    A rule's sites are selected once against the drawing layer and the fill
    already on every destination, then shared out (``_split``). ``placed``
    is the fill earlier rules placed, by fill layer, for this rule's
    ``enclosed_by`` groups."""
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
    dims = _dims(rule, dbu)
    cands = _candidates(kdb, free, dims)
    if rule.enclosed_by:
        cands = enclosed_candidates(
            kdb, layout, top_cell, rule.enclosed_by, cands, placed, dbu
        )
    chosen = _select(cands, before, tiling, floors, caps)
    split = _split(rule, chosen, dims, free)
    after = drawn + _region(kdb, chosen)
    after.merge()
    covered = tiling.covered(after)
    entry = _entry(rule, chosen, split, before, covered, tiling, floors, caps, dbu)
    return entry, list(zip(rule.fill_layers, split, strict=True))


def _region(kdb: Any, boxes: list[Any]) -> Any:
    region = kdb.Region()
    for box in boxes:
        region.insert(box)
    return region


def _dims(rule: FillRule, dbu: float) -> _Dims:
    """The rule's rectangle and lattice in database units.

    Each value is rounded to the dbu on its own, so a ``grid_um`` that holds
    the rectangle plus its gap in microns can fall short of them afterwards.
    Such a grid is refused: its tiles would sit closer than ``fill_gap_um``.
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
    anchor_x, anchor_y = _anchor(free, dims)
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


def _anchor(free: Any, dims: _Dims) -> tuple[int, int]:
    """Where the lattice over a non-empty ``free`` is counted from: the
    layout origin with an alignment grid, else the free area's lower-left
    corner."""
    box = free.bbox()
    return (0, 0) if dims.anchored else (box.left, box.bottom)


def _split(
    rule: FillRule, chosen: list[Any], dims: _Dims, free: Any
) -> list[list[Any]]:
    """``chosen`` under each of the rule's fill layers, in file order. With
    two destinations the lattice columns alternate: an even column's tiles
    go to the first, an odd column's to the second, whatever sites were
    chosen, so a tile's destination follows from its position relative to the
    lattice origin (``_anchor``)."""
    if len(rule.fill_layers) == 1:
        return [chosen]
    groups: list[list[Any]] = [[], []]
    if chosen:
        anchor_x, _ = _anchor(free, dims)
        for box in chosen:
            groups[((box.left - anchor_x) // dims.pitch_x) % 2].append(box)
    return groups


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


def _densities(covered: Sequence[float], areas: Sequence[float]) -> list[float]:
    return [c / area for c, area in zip(covered, areas, strict=True) if area > 0]


def _entry(
    rule: FillRule,
    chosen: list[Any],
    split: list[list[Any]],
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
        "fill_shape_count": len(chosen),
        "fill_counts": dict(zip(names, (len(boxes) for boxes in split), strict=True)),
        "density_before": _density_stats_of(_densities(before, tiling.areas)),
        "density_after": _density_stats_of(_densities(after, tiling.areas)),
        "target_reached": not misses if targeted else None,
        "spacing_um": rule.spacing_um,
        "fill_size_um": list(rule.fill_size_um),
        "fill_gap_um": list(rule.fill_gap_um),
        "grid_um": list(rule.grid_um) if rule.grid_um is not None else None,
        "exclude_layers": [
            f"{layer}/{datatype}" for layer, datatype in rule.exclude_layers
        ],
        "min_density": rule.min_density,
        "max_density": rule.max_density,
        "enclosed_by": [
            {
                "fill_layer": f"{group.fill_layer[0]}/{group.fill_layer[1]}",
                "drawn_layers": [
                    f"{layer}/{datatype}" for layer, datatype in group.drawn_layers
                ],
                "margin_um": group.margin_um,
            }
            for group in rule.enclosed_by
        ],
        "misses": misses,
    }
