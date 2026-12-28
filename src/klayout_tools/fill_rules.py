"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
layers and that layer's own spacing, fill sizes, alignment grid, keep-out
layers and density limits. Everything else is the built-in fill's (``fill.py``):
blockers are the drawn shapes and any fill already on the fill layer, free
area is the boundary minus the blockers, the exclusion boxes and the rule's
keep-out layers, and fill goes into the top cell.

The distances a rule's fill keeps -- its own, each keep-out marker's and
each neighbouring layer's -- are in :mod:`fill_rules_spacing`.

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

A rule may list several rectangles (``fill_size_um`` as an array of pairs).
They are tried in the order written, so the largest is listed first: where
one does not fit, the next is used. Every later one keeps the gap, per axis,
from the fill already chosen, never overlaps it, shares the lattice's origin
and counts toward the same density totals. ``enclosed_by`` filters each
size's sites, so the next size is also used where none of a larger one is
enclosed. The report names the sizes that added fill. The selection itself is
:mod:`fill_rules_sizes`.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._layout import bbox_um_dict
from .fill import (
    DEFAULT_WINDOW_UM,
    PR_BOUNDARY,
    FillError,
    _density_stats_of,
    _exclusion_region,
    _finite_positive,
    _layer_region,
    _load_scene,
    _require_safe_output,
    _windows,
    _write_fill,
)
from .fill_rules_enclosure import _drawn_polygons, enclosed_candidates
from .fill_rules_exact import covered_areas
from .fill_rules_file import FillRule, fill_order, load_fill_rules
from .fill_rules_sizes import select_sizes
from .fill_rules_spacing import free_area, slope_filter, spacing_report
from .fill_rules_union import areas_in

#: A window counts as at a density limit while it is within this of it, so a
#: limit that is exactly met is neither refused nor reported as missed.
DENSITY_EPS = 1e-9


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
                 "fill_sizes_used": [{"fill_size_um": [w, l],
                                      "fill_shape_count": n}, ...],
                 "fill_gap_um": [gx, gy], "grid_um": [x, y] | None,
                 "exclude_layers": ["l/d", ...],
                 "exclude_spacing_um": {"l/d": f, ...},
                 "spacing_to": {"l/d": f, ...},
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
    ``fill_size_um`` is the first rectangle the rule lists and
    ``fill_sizes_used`` lists each rectangle that added fill, in order,
    with its number of shapes. Both sets of counts sum to ``fill_shape_count``.
    ``target_reached`` is ``None`` for a layer with neither density limit,
    else ``False`` when it has a miss. An entry with ``enclosed_by`` gets its
    fill only where it lies inside each group by the margin. Producers are
    filled first, while ``layers`` follows the file order. Output restrictions
    are the same as in :func:`~klayout_tools.fill.run_fill`.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map or one
    that leaves out a needed producer, a bad boundary or an unreadable
    layout.
    """
    file_rules = load_fill_rules(rules_path)
    chosen = _chosen_rules(file_rules, layers)
    _check_producers(file_rules, chosen)
    window = _finite_positive(window_um, "--window")
    _require_safe_output(layout_path, output_path)

    layout, kdb, dbu, top_cell, bounds = _load_scene(
        layout_path, top, boundary, extent_um
    )
    window_dbu = round(window / dbu)
    if window_dbu <= 0:
        raise FillError("--window too small to represent at this dbu")
    excluded = _exclusion_region(kdb, exclude_um, dbu)
    # The boundary as drawn: merging sloped shapes into ``bounds`` rounds them.
    outline = (
        _drawn_polygons(kdb, layout, top_cell, PR_BOUNDARY)
        if boundary is not None
        else [polygon.dup() for polygon in bounds.each()]
    )
    tiling = _Tiling(kdb, bounds, window_dbu, outline)

    placed: dict[tuple[int, int], list[Any]] = {}
    reports: dict[tuple[int, int], dict[str, Any]] = {}
    area = bounds - excluded
    for rule in fill_order(chosen):
        report, per_layer = _fill_rule(
            kdb, layout, top_cell, rule, area, tiling, dbu, file_rules, placed
        )
        reports[rule.layer] = report
        placed.update(per_layer)
    new_shapes = [
        (layer, placed[layer]) for rule in chosen for layer in rule.fill_layers
    ]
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
        "layers": [reports[rule.layer] for rule in chosen],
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

    def __init__(
        self, kdb: Any, bounds: Any, window_dbu: int, outline: list[Any]
    ) -> None:
        self.kdb = kdb
        self.window_dbu = window_dbu
        self.windows = _windows(kdb, bounds, window_dbu)
        self.outline = outline
        self.areas: list[float] = [
            float(area) for area in areas_in(kdb, outline, self.windows)
        ]
        box = bounds.bbox()
        self.origin = (box.left, box.bottom)
        self.columns = -(-(box.right - box.left) // window_dbu)

    def covered(self, polygons: list[Any]) -> list[float]:
        """The area ``polygons`` cover of each window, in dbu^2."""
        return covered_areas(self.kdb, polygons, self.outline, self.windows)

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
    area: Any,
    tiling: _Tiling,
    dbu: float,
    file_rules: list[FillRule],
    placed: dict[tuple[int, int], list[Any]],
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], list[Any]]]]:
    """Fill one rule's drawing layer; return ``(report entry, boxes)``,
    the boxes grouped under each of the rule's fill layers, in file order.
    Each listed size is selected in the free area, clear of the earlier
    sizes, then shared out. ``file_rules`` is every entry, for the neighbour
    distances. ``placed`` is the fill earlier rules placed, by fill layer,
    for those distances and this rule's ``enclosed_by`` groups."""
    drawn = _layer_region(kdb, layout, top_cell, rule.layer)
    for fill_layer in rule.fill_layers:
        drawn = drawn + _layer_region(kdb, layout, top_cell, fill_layer)
    drawn.merge()
    free = free_area(kdb, layout, top_cell, rule, drawn, area, file_rules, placed, dbu)

    shapes = [
        polygon
        for lay in (rule.layer, *rule.fill_layers)
        for polygon in _drawn_polygons(kdb, layout, top_cell, lay)
    ]
    before = tiling.covered(shapes)
    floors, caps = _limits(rule, tiling.areas)
    clear = slope_filter(kdb, layout, top_cell, rule, tiling.outline, file_rules, dbu)
    split, used, covered = select_sizes(
        kdb,
        rule,
        free,
        before,
        tiling,
        floors,
        caps,
        dbu,
        lambda sites: enclosed_candidates(
            kdb, layout, top_cell, rule.enclosed_by, clear(sites), placed, dbu
        ),
    )
    entry = _entry(rule, split, used, before, covered, tiling, floors, caps, dbu)
    return entry, list(zip(rule.fill_layers, split, strict=True))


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
        **spacing_report(rule),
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
