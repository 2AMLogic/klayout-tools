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
all of them, refused if any would exceed the maximum. Each limit has its own
windows: ``--window``, or the entry's ``min_window_um`` / ``max_window_um``
moved by a step, starting at the boundary's lower-left corner and clipped
where they overhang it. A window that touches one of the entry's
``exempt_layers`` is held to none of its limits. A ``sum_min_density`` is a
minimum over the entry's own density plus that of other layers, fill added in
this run included. Its fill goes to the entry's own destinations. Entries
with summed minimums run last, in file order. Exempt and keep-out markers are
read from the input. Afterwards a window whose final geometry is below a
minimum or above the maximum is listed in that layer's ``misses``. The
built-in path keeps its own selection and accounting, which this module does
not touch.

A rule with two fill layers splits its level's fill over the two
destinations: the sites are selected once, over the drawing geometry and the
fill already on either destination, and the lattice columns then alternate
between them (an even column goes to the first, an odd one to the second),
so every tile keeps the rule's gap from every other, whichever destination
each goes to.

Not a sign-off density check either (see ``fill.py``). Headless invariant:
only ``klayout.db`` (``Region`` booleans) is used.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from ._layout import bbox_um_dict
from .fill import (
    DEFAULT_WINDOW_UM,
    FillError,
    _density_stats_of,
    _exclusion_region,
    _finite_positive,
    _layer_region,
    _load_scene,
    _require_safe_output,
    _write_fill,
)
from .fill_rules_file import FillRule, load_fill_rules
from .fill_windows import Limit, Tiling, Tilings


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
    before: list[float]
    after: Any
    limits: list[Limit]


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
                 "fill_gap_um": [gx, gy], "grid_um": [x, y] | None,
                 "exclude_layers": ["l/d", ...],
                 "min_density": f | None, "max_density": f | None,
                 "min_window_um": f, "min_step_um": f,
                 "max_window_um": f, "max_step_um": f,
                 "exempt_layers": ["l/d", ...],
                 "sum_min_density": {"layers": ["l/d", ...], "min": f} | None,
                 "misses": [{"window_um": {"left","bottom","right","top",
                                            "width","height"},
                             "missed": "min" | "sum_min" | "max",
                             "density_after": f}]},
            ],
        }

    A rule with two fill layers reports ``fill_layer`` as the list of the two
    ``"l/d"`` names and ``fill_counts`` holds, per destination, how many of
    the ``fill_shape_count`` new shapes went there, zero included.
    The densities are measured over the ``--window`` tiling, whatever windows
    the limits use; each limit's window and step are the entry's own, else
    ``--window`` stepping by its own size. ``missed`` is ``sum_min`` for a
    window whose summed density is below ``sum_min_density``, whose
    ``density_after`` is then that sum. ``target_reached`` is ``None`` for a
    layer with no density limit, else ``False`` when it has a miss. The output
    is refused when its name selects Magic output or when it names the input,
    exactly as :func:`~klayout_tools.fill.run_fill` refuses it.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map, a bad
    boundary or an unreadable layout.
    """
    in_file = {rule.layer: rule for rule in load_fill_rules(rules_path)}
    rules = _chosen_rules(list(in_file.values()), layers)
    window = _finite_positive(window_um, "--window")
    _require_safe_output(layout_path, output_path)

    layout, kdb, dbu, top_cell, bounds = _load_scene(
        layout_path, top, boundary, extent_um
    )
    tilings = Tilings(kdb, bounds, window, dbu)
    excluded = _exclusion_region(kdb, exclude_um, dbu)
    placements: dict[tuple[int, int], _Placement] = {}

    def coverage(lay: tuple[int, int]) -> Any:
        """Union the drawing and its fill destinations, including placements so far."""
        if lay in placements:
            return placements[lay].after
        region = _layer_region(kdb, layout, top_cell, lay)
        rule = in_file.get(lay)
        if rule is not None:
            for destination in rule.fill_layers:
                region = region + _layer_region(kdb, layout, top_cell, destination)
        region.merge()
        return region

    new_shapes: list[tuple[tuple[int, int], list[Any]]] = []
    # An entry with a summed minimum goes after the others, in file order, so
    # that it sees the fill they add.
    for rule in sorted(rules, key=lambda r: r.sum_min is not None):
        placed = _fill_rule(
            kdb, layout, top_cell, rule, bounds, excluded, tilings, dbu, coverage
        )
        placements[rule.layer] = placed
        new_shapes.extend(zip(rule.fill_layers, placed.split, strict=True))

    reports = [
        _entry(rule, placements[rule.layer], tilings, coverage) for rule in rules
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


def _fill_rule(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    bounds: Any,
    excluded: Any,
    tilings: Tilings,
    dbu: float,
    coverage: Callable[[tuple[int, int]], Any],
) -> _Placement:
    """Choose sites against the current layout and group them by destination."""
    drawn = coverage(rule.layer)
    blocked = excluded
    for marker in rule.exclude_layers:
        blocked = blocked + _layer_region(kdb, layout, top_cell, marker)
    spacing_dbu = round(rule.spacing_um / dbu)
    keep_off = drawn.sized(spacing_dbu) if spacing_dbu else drawn
    free = bounds - blocked - keep_off
    free.merge()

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
    chosen = _select(cands, limits)
    fill = kdb.Region()
    for box in chosen:
        fill.insert(box)
    after = drawn + fill
    after.merge()
    split = _split(rule, chosen, dims, free)
    return _Placement(split, before, after, limits)


def _minimums(
    rule: FillRule,
    drawn: Any,
    before: list[float],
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
        minimums.append(
            Limit(tiling, summed, rule.sum_min.min_density, exempt, "sum_min")
        )
    return minimums


def _summed_areas(
    tiling: Tiling,
    own: list[float],
    layers: tuple[tuple[int, int], ...],
    coverage: Callable[[tuple[int, int]], Any],
) -> list[float]:
    summed = own.copy()
    for lay in layers:
        for index, area in enumerate(tiling.covered(coverage(lay))):
            summed[index] += area
    return summed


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


def _select(cands: list[Any], limits: list[Limit]) -> list[Any]:
    """Candidates to add, in order. A tile goes in only if no held window it
    lies in would pass a maximum, and at least one held window it lies in
    still lacks one of the minimums; without any limit, every tile goes in."""
    if not limits:
        return list(cands)
    caps = [limit for limit in limits if limit.is_max]
    floors = [limit for limit in limits if not limit.is_max]
    chosen: list[Any] = []
    for tile in cands:
        cap_overlaps = [(cap, cap.tiling.overlapped(tile)) for cap in caps]
        if any(cap.blocks(overlaps) for cap, overlaps in cap_overlaps):
            continue
        floor_overlaps = [(floor, floor.tiling.overlapped(tile)) for floor in floors]
        if floors and not any(
            floor.needs(overlaps) for floor, overlaps in floor_overlaps
        ):
            continue
        chosen.append(tile)
        for limit, overlaps in cap_overlaps + floor_overlaps:
            limit.add(overlaps)
    return chosen


def _densities(covered: Sequence[float], areas: Sequence[float]) -> list[float]:
    return [c / area for c, area in zip(covered, areas, strict=True) if area > 0]


def _entry(
    rule: FillRule,
    placed: _Placement,
    tilings: Tilings,
    coverage: Callable[[tuple[int, int]], Any],
) -> dict[str, Any]:
    """Report the final layout in file order, including fill placed by later rules."""
    measuring = tilings.measuring
    after = measuring.covered(placed.after)
    sum_min = rule.sum_min
    misses = _misses(rule, placed, tilings.dbu, {measuring: after}, coverage)
    names = rule.fill_names
    counts = {name: len(boxes) for name, boxes in zip(names, placed.split, strict=True)}
    return {
        "layer": rule.name,
        "fill_layer": names[0] if len(names) == 1 else names,
        "fill_shape_count": sum(counts.values()),
        "fill_counts": counts,
        "density_before": _density_stats_of(_densities(placed.before, measuring.areas)),
        "density_after": _density_stats_of(_densities(after, measuring.areas)),
        "target_reached": not misses if placed.limits else None,
        "spacing_um": rule.spacing_um,
        "fill_size_um": list(rule.fill_size_um),
        "fill_gap_um": list(rule.fill_gap_um),
        "grid_um": list(rule.grid_um) if rule.grid_um is not None else None,
        "exclude_layers": [
            f"{layer}/{datatype}" for layer, datatype in rule.exclude_layers
        ],
        "min_density": rule.min_density,
        "max_density": rule.max_density,
        "min_window_um": tilings.window_of(rule, "min")[0],
        "min_step_um": tilings.window_of(rule, "min")[1],
        "max_window_um": tilings.window_of(rule, "max")[0],
        "max_step_um": tilings.window_of(rule, "max")[1],
        "exempt_layers": [
            f"{layer}/{datatype}" for layer, datatype in rule.exempt_layers
        ],
        "sum_min_density": None
        if sum_min is None
        else {
            "layers": [f"{layer}/{datatype}" for layer, datatype in sum_min.layers],
            "min": sum_min.min_density,
        },
        "misses": misses,
    }


def _misses(
    rule: FillRule,
    placed: _Placement,
    dbu: float,
    measured: dict[Tiling, list[float]],
    coverage: Callable[[tuple[int, int]], Any],
) -> list[dict[str, Any]]:
    """The misses of the rule's limits, one entry per window and limit it
    fails, tiling by tiling: the minimum's windows first, the maximum's after
    when it has others. Within a tiling they follow the windows, a window's
    minimums (``min``, then ``sum_min``) before its maximum.

    Each limit is judged on the final geometry, measured once per tiling
    (``measured`` holds those already known), not on the running total that
    selected the tiles: merging tiles with sloped edges rounds to the database
    unit, so the two can differ."""
    by_tiling: dict[Tiling, list[tuple[int, dict[str, Any]]]] = {}
    for limit in placed.limits:
        tiling = limit.tiling
        if tiling not in measured:
            measured[tiling] = tiling.covered(placed.after)
        covered = measured[tiling]
        if limit.missed == "sum_min":
            assert rule.sum_min is not None
            covered = _summed_areas(tiling, covered, rule.sum_min.layers, coverage)
        by_tiling.setdefault(tiling, []).extend(limit.misses(dbu, covered))
    return [
        miss
        for listed in by_tiling.values()
        for _, miss in sorted(listed, key=lambda item: item[0])
    ]
