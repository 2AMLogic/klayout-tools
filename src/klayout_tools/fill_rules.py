"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
layer and that layer's own spacing, fill rectangle, alignment grid, keep-out
layers and density limits. Everything else is the built-in fill's (``fill.py``):
blockers are the drawn shapes and any fill already on the fill layer, free
area is the boundary minus the blockers, the exclusion boxes and the rule's
keep-out layers, and fill goes into the top cell.

A rule's fill keeps three kinds of distance, each from the edges of the
shapes it names (:func:`_fill_rule`). ``spacing_um`` is from the entry's own
drawing and fill layer. An ``exclude_layers`` marker keeps fill out of its
shapes, and its own distance further away when it carries one (a plain
marker: fill may touch). ``spacing_to`` is from a neighbouring layer's
shapes: its drawn shapes, the fill on its fill layer when the file has an
entry for it, and the fill an earlier entry of the same run added. That
distance holds both ways between two entries, the larger where both name
each other, whichever is listed first. None of those shapes count towards
the entry's own density.

With ``min_density`` / ``max_density`` a window is filled until it reaches the
minimum and never past the maximum, counting every tile's clipped area in
each window it overlaps: a tile that crosses a window edge is one tile for
all of them, refused if any would exceed the maximum. Afterwards a window
still below the minimum, or above the maximum from drawn geometry alone, is
listed in that layer's ``misses``. The built-in path keeps its own selection
and accounting, which this module does not touch.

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
    the run to those drawing layers of the file. Returns a dict::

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
                 "exclude_spacing_um": {"l/d": f, ...},
                 "spacing_to": {"l/d": f, ...},
                 "min_density": f | None, "max_density": f | None,
                 "misses": [{"window_um": {"left","bottom","right","top",
                                            "width","height"},
                             "missed": "min" | "max", "density_after": f}]},
            ],
        }

    ``target_reached`` is ``None`` for a layer with neither density limit,
    else ``False`` when it has a miss. ``exclude_spacing_um`` is per
    ``exclude_layers`` marker and ``spacing_to`` per neighbouring layer, as
    the file gives them. The output is refused when its name selects Magic
    output or when it names the input, exactly as
    :func:`~klayout_tools.fill.run_fill` refuses it.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map, a bad
    boundary or an unreadable layout.
    """
    file_rules = load_fill_rules(rules_path)
    rules = _chosen_rules(file_rules, layers)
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
    placed: dict[tuple[int, int], Any] = {}
    for rule in rules:
        report, chosen, added = _fill_rule(
            kdb,
            layout,
            top_cell,
            rule,
            bounds,
            excluded,
            tiling,
            dbu,
            file_rules,
            placed,
        )
        reports.append(report)
        new_shapes.append((rule.fill_layer, chosen))
        placed[rule.layer] = added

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
    file_rules: list[FillRule],
    placed: dict[tuple[int, int], Any],
) -> tuple[dict[str, Any], list[Any], Any]:
    """Fill one rule's drawing layer; return ``(report entry, boxes, new
    fill)``.

    Fill keeps ``spacing_um`` from the entry's own drawn shapes, each
    ``exclude_layers`` distance from that marker, and each neighbour
    distance (:func:`_neighbours`) from the neighbour's shapes
    (:func:`_neighbour_shapes`). ``file_rules`` is every entry of the file,
    not only the ``--layers`` subset, and ``placed`` the new fill of the
    entries filled before this one, by drawing layer.
    """
    drawn = _layer_region(kdb, layout, top_cell, rule.layer) + _layer_region(
        kdb, layout, top_cell, rule.fill_layer
    )
    drawn.merge()
    blocked = excluded
    for marker, spacing in zip(
        rule.exclude_layers, rule.exclude_spacing_um, strict=True
    ):
        blocked = blocked + _sized(
            _layer_region(kdb, layout, top_cell, marker), spacing, dbu
        )
    keep_off = _sized(drawn, rule.spacing_um, dbu)
    fill_layers = {other.layer: other.fill_layer for other in file_rules}
    for neighbour, spacing in _neighbours(rule, file_rules).items():
        shapes = _neighbour_shapes(
            kdb, layout, top_cell, neighbour, fill_layers, placed
        )
        keep_off = keep_off + _sized(shapes, spacing, dbu)
    free = bounds - blocked - keep_off
    free.merge()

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
    return (
        _entry(rule, chosen, before, covered, tiling, floors, caps, dbu),
        chosen,
        added,
    )


def _sized(region: Any, spacing_um: float, dbu: float) -> Any:
    """``region`` grown by ``spacing_um`` on every side (square corners):
    what fill keeps out of. A spacing of zero leaves it as it is, so fill
    may touch."""
    spacing_dbu = round(spacing_um / dbu)
    return region.sized(spacing_dbu) if spacing_dbu else region


def _neighbours(
    rule: FillRule, rules: Sequence[FillRule]
) -> dict[tuple[int, int], float]:
    """Per neighbouring drawing layer, how far ``rule``'s fill keeps from
    its shapes: the rule's own ``spacing_to``, and what another entry that
    names ``rule``'s drawing layer asks for. Where both name each other,
    the larger distance applies."""
    distances = dict(rule.spacing_to)
    for other in rules:
        if other.layer != rule.layer:
            back = other.spacing_to.get(rule.layer, 0.0)
            if back > distances.get(other.layer, 0.0):
                distances[other.layer] = back
    return distances


def _neighbour_shapes(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    lay: tuple[int, int],
    fill_layers: dict[tuple[int, int], tuple[int, int]],
    placed: dict[tuple[int, int], Any],
) -> Any:
    """A neighbour's shapes: its drawn shapes, the fill on its entry's fill
    layer when the file has an entry for it, and the fill this run has
    already added for it. A neighbour without an entry counts its drawn
    shapes alone."""
    shapes = _layer_region(kdb, layout, top_cell, lay)
    fill_layer = fill_layers.get(lay)
    if fill_layer is not None:
        shapes = shapes + _layer_region(kdb, layout, top_cell, fill_layer)
    new = placed.get(lay)
    if new is not None:
        shapes = shapes + new
    shapes.merge()
    return shapes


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
    return {
        "layer": rule.name,
        "fill_layer": f"{rule.fill_layer[0]}/{rule.fill_layer[1]}",
        "fill_shape_count": len(chosen),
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
        "exclude_spacing_um": {
            f"{layer}/{datatype}": spacing
            for (layer, datatype), spacing in zip(
                rule.exclude_layers, rule.exclude_spacing_um, strict=True
            )
        },
        "spacing_to": {
            f"{layer}/{datatype}": spacing
            for (layer, datatype), spacing in rule.spacing_to.items()
        },
        "min_density": rule.min_density,
        "max_density": rule.max_density,
        "misses": misses,
    }
