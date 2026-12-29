"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
destinations and that layer's own spacing, fill sizes, alignment grid, keep-out
layers and density limits. Everything else is the built-in fill's (``fill.py``):
blockers are the drawn shapes and any fill already on the fill destinations, free
area is the boundary minus the blockers, the exclusion boxes and the rule's
keep-out layers, and fill goes into the top cell.

The distances a rule's fill keeps -- its own, each keep-out marker's and
each neighbouring layer's -- are in :mod:`fill_rules_spacing`. Pattern levels
keep them too, including one a ``layers`` entry's ``spacing_to`` asks of a
level's drawing layer.

With ``min_density`` / ``max_density`` a window is filled until it reaches the
minimum and never past the maximum, counting every tile's clipped area in
each window it overlaps: a tile that crosses a window edge is one tile for
all of them, refused if any would exceed the maximum. Afterwards a window
still below the minimum, or above the maximum from drawn geometry alone, is
listed in that layer's ``misses``. The built-in path keeps its own selection
and accounting, which this module does not touch.

A ``layers`` entry's limits are checked over their own stepped windows
(:mod:`fill_windows`), with exempt markers and a summed minimum
(:mod:`fill_rules_layer`); :mod:`fill_rules_report` reports on the final
geometry. :mod:`fill_rules_order` fills producers first, and ready entries
with a summed minimum after those without. Patterns are placed ahead of the
first summed entry, so its sum sees their fill.

A rule with two fill layers splits its level's fill over the two
destinations: the sites are selected once, over the drawing geometry and the
fill already on either destination, and the lattice columns then alternate
between them (an even column goes to the first, an odd one to the second),
so every tile keeps the rule's gap from every other, whichever destination
each goes to.

A rule may list several rectangles (``fill_size_um`` as an array of pairs).
They are tried in the order written, so the largest is listed first: where
one does not fit, the next is used. Every later one keeps the gap, per axis,
from the fill already chosen, never overlaps it, shares the lattice's origin
and counts toward the same density totals. ``enclosed_by`` filters each
size's sites, so the next size is also used where none of a larger one is
enclosed. The report names the sizes that added fill. The selection itself is
:mod:`fill_rules_sizes`.

A ``patterns`` entry (:mod:`fill_rules_pattern_fill`) is a unit of rectangles
on several fill layers, repeated on a lattice of its ``pitch_um`` counted from
the layout origin and placed as a whole at each site. The site is used only
when every member lies in its
level's free area, and when the members' summed clipped area passes no
level's maximum in any window they touch. A site is placed where a level
with a minimum still lacks it; without minimums every eligible site is
filled, subject to the maximums. Each level is accounted and reported like a
``layers`` entry.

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
from typing import Any

from ._layout import bbox_um_dict
from .fill import (
    DEFAULT_WINDOW_UM,
    PR_BOUNDARY,
    FillError,
    _exclusion_region,
    _finite_positive,
    _load_scene,
    _require_safe_output,
    _write_fill,
)
from .fill_rules_enclosure import _drawn_polygons
from .fill_rules_file import FillRule, FillRules, load_fill_rules
from .fill_rules_global import (
    GlobalDensity,
    GlobalLimits,
    require_area,
    without_slits,
)
from .fill_rules_layer import DENSITY_EPS as DENSITY_EPS
from .fill_rules_layer import _fill_rule, _level_geometry, _Placement
from .fill_rules_order import check_producers, fill_order
from .fill_rules_pattern import FillPattern, PatternLevel
from .fill_rules_pattern_fill import _fill_patterns
from .fill_rules_report import _rule_entry
from .fill_rules_spacing import subtract_keepouts
from .fill_windows import Tilings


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
    layer is named runs, and a pattern only when all of its levels' are. The
    filter must then include every entry whose fill a chosen entry's
    ``enclosed_by`` names. Returns a dict::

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
                 "min_window_um": f, "min_step_um": f,
                 "max_window_um": f, "max_step_um": f,
                 "exempt_layers": ["l/d", ...],
                 "sum_min_density": {"layers": ["l/d", ...], "min": f} | None,
                 "enclosed_by": [{"fill_layer": "l/d", "drawn_layers": ["l/d"],
                                  "margin_um": f}],
                 "misses": [{"window_um": {"left","bottom","right","top",
                                             "width","height"},
                             "applied_window_um": f, "applied_step_um": f,
                             "missed": "min" | "sum_min" | "max",
                             "density_after": f}]},
            ],
            "patterns": [
                {"pitch_um": [x, y], "placement_count": n,
                 "members": [{"fill_layer": "l/d", "offset_um": [x, y],
                              "size_um": [w, h]}],
                 "levels": [a layer entry without fill_counts, fill_size_um,
                            fill_sizes_used, fill_gap_um, grid_um, spacing_to,
                            enclosed_by, the window and step keys,
                            exempt_layers and sum_min_density; its misses have
                            no applied_* keys]},
            ],
        }

    A rule with two fill layers reports ``fill_layer`` as the list of the two
    ``"l/d"`` names and ``fill_counts`` holds, per destination, how many of
    the ``fill_shape_count`` new shapes went there, zero included.
    The densities are measured over the ``--window`` tiling, whatever windows
    the limits use; each limit's window and step are the entry's own, else
    ``--window`` stepping by its own size. Those are the values as requested;
    a miss's ``applied_window_um`` / ``applied_step_um`` are the ones checked,
    rounded to the database unit. ``missed`` is ``sum_min`` for a
    window whose summed density is below ``sum_min_density``, whose
    ``density_after`` is then that sum.
    ``fill_size_um`` is the first rectangle the rule lists and
    ``fill_sizes_used`` lists each rectangle that added fill, in order,
    with its number of shapes. Both sets of counts sum to ``fill_shape_count``.
    ``target_reached`` is ``None`` for a level with no density limit,
    else ``False`` when it has a miss. An entry with ``enclosed_by`` gets its
    fill only where it lies inside each group by the margin. Producers are
    filled first, while ``layers`` follows the file order. Output restrictions
    are the same as in :func:`~klayout_tools.fill.run_fill`.

    Raises :class:`~klayout_tools.fill.FillError` for a malformed or
    incomplete rules file, a ``layers`` entry the file does not map or one
    that leaves out a needed producer, a bad boundary or an unreadable
    layout.
    """
    return _run(
        load_fill_rules(rules_path),
        {"pdk": None, "rules": rules_path},
        layout_path,
        output_path,
        layers,
        boundary=boundary,
        extent_um=extent_um,
        exclude_um=exclude_um,
        window_um=window_um,
        top=top,
    )


def _run(
    rules: FillRules,
    source: dict[str, Any],
    layout_path: str,
    output_path: str,
    layers: list[tuple[int, int]] | None,
    *,
    boundary: str | None,
    extent_um: tuple[float, float, float, float] | None,
    exclude_um: list[tuple[float, float, float, float]] | None,
    window_um: float,
    top: str | None,
    find_outline: Any = None,
    global_goals: dict[tuple[int, int], GlobalDensity] | None = None,
    manufacturing_grid_um: float | None = None,
) -> dict[str, Any]:
    """Fill parsed ``rules`` and return the report, with ``source`` (which
    PDK or file they came from) among its keys.

    A built-in preset also passes ``find_outline``, where its process draws
    ``--boundary prBoundary``, and ``global_goals``, per drawing layer the
    whole-boundary densities the layer is topped up to and reports as
    ``global_density`` (:mod:`fill_rules_global`). Every density of such a
    layer, the windows' included, is measured with its slits cut out, and a
    boundary with no area is refused.
    """
    entries, patterns = _chosen(rules, layers)
    check_producers(rules.layers, entries)
    window = _finite_positive(window_um, "--window")
    _require_safe_output(layout_path, output_path)

    layout, kdb, dbu, top_cell, bounds = _load_scene(
        layout_path, top, boundary, extent_um, find_outline
    )
    require_area(global_goals, bounds, dbu)
    # The boundary as drawn: merging sloped shapes into ``bounds`` rounds them.
    outline = (
        _drawn_polygons(kdb, layout, top_cell, PR_BOUNDARY)
        if boundary is not None and find_outline is None
        else [polygon.dup() for polygon in bounds.each()]
    )
    # Validates every chosen entry's windows before any lattice is allocated.
    tilings = Tilings(kdb, bounds, outline, window, dbu, entries)
    excluded = _exclusion_region(kdb, exclude_um, dbu)
    area = subtract_keepouts(bounds, excluded)

    levels = [level for pattern in rules.patterns for level in pattern.levels]
    file_rules: list[FillRule | PatternLevel] = [*rules.layers, *levels]
    destinations: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for other in file_rules:
        destinations.setdefault(other.layer, []).extend(other.fill_layers)
    placed: dict[tuple[int, int], list[Any]] = {}
    placements: dict[tuple[int, int], _Placement] = {}
    limits_by_layer: dict[tuple[int, int], GlobalLimits] = {}
    search = None if global_goals and boundary is not None else bounds.bbox()

    def geometry(
        lay: tuple[int, int], fill_layers: Sequence[tuple[int, int]]
    ) -> list[Any]:
        return _level_geometry(kdb, layout, top_cell, lay, fill_layers, search, placed)

    def coverage(lay: tuple[int, int]) -> list[Any]:
        """A summed layer: its drawing and all the fill the file maps to it."""
        return geometry(lay, destinations.get(lay, ()))

    def place(rule: FillRule) -> None:
        drawn = geometry(rule.layer, rule.fill_layers)
        global_limits = None
        if goal := (global_goals or {}).get(rule.layer):
            drawn = without_slits(kdb, layout, top_cell, goal, drawn, search)
            global_limits = limits_by_layer[rule.layer] = GlobalLimits(
                kdb, goal, drawn, tilings.whole, search
            )
        placement = _fill_rule(
            kdb,
            layout,
            top_cell,
            rule,
            drawn,
            area,
            tilings,
            dbu,
            coverage,
            file_rules,
            placed,
            global_limits,
            manufacturing_grid_um,
        )
        placements[rule.layer] = placement
        placed.update(zip(rule.fill_layers, placement.split, strict=True))

    order = fill_order(entries)
    summed = (i for i, rule in enumerate(order) if rule.sum_min is not None)
    first_summed = next(summed, len(order))
    for rule in order[:first_summed]:
        place(rule)
    pattern_reports, pattern_fill = _fill_patterns(
        kdb,
        layout,
        top_cell,
        patterns,
        bounds,
        area,
        tilings,
        dbu,
        file_rules,
        placed,
    )
    placed.update(pattern_fill)
    for rule in order[first_summed:]:
        place(rule)

    new_shapes = [
        (layer, placed[layer]) for rule in entries for layer in rule.fill_layers
    ]
    new_shapes.extend(pattern_fill)
    reports = [
        _rule_entry(rule, placements[rule.layer], tilings, coverage) for rule in entries
    ]
    for rule, report in zip(entries, reports, strict=True):
        if rule.layer in limits_by_layer:
            report["global_density"] = limits_by_layer[rule.layer].report()
    _write_fill(layout, top_cell, new_shapes, output_path)

    return {
        "schema_version": 1,
        "file": layout_path,
        "output": output_path,
        **source,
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
) -> tuple[list[FillRule], list[tuple[int, FillPattern]]]:
    """The file's entries and patterns narrowed to ``layers`` (``None``: all
    of them), in file order, each pattern with its index in the file. An entry
    runs when its drawing layer is named; a pattern only when every drawing
    layer of its levels is, since a tile is never split."""
    if layers is None:
        return rules.layers, list(enumerate(rules.patterns))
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
        (index, p)
        for index, p in enumerate(rules.patterns)
        if all(level.layer in wanted for level in p.levels)
    ]
    return entries, patterns
