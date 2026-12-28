"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
destinations and that layer's own spacing, fill rectangle, alignment grid, keep-out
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

A ``patterns`` entry is a unit of rectangles on several fill layers, repeated
on a lattice of its ``pitch_um`` counted from the layout origin and placed as
a whole at each site. The site is used only when every member lies in its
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
    FillError,
    _exclusion_region,
    _finite_positive,
    _load_scene,
    _require_safe_output,
    _write_fill,
)
from .fill_rules_file import FillRule, FillRules, load_fill_rules
from .fill_rules_layer import DENSITY_EPS as DENSITY_EPS
from .fill_rules_layer import (
    _fill_rule,
    _free,
    _level_geometry,
    _limits,
    _Placement,
    _region,
    _Tiling,
)
from .fill_rules_order import check_producers, fill_order
from .fill_rules_pattern import (
    FillPattern,
    PatternLevel,
    _Member,
    _pattern_dims,
    _sites,
)
from .fill_rules_report import _layer_name, _level_entry, _rule_entry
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
                            fill_gap_um, grid_um, spacing_to, enclosed_by,
                            the window and step keys, exempt_layers and
                            sum_min_density; its misses have no applied_*
                            keys]},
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
    rules = load_fill_rules(rules_path)
    entries, patterns = _chosen(rules, layers)
    check_producers(rules.layers, entries)
    window = _finite_positive(window_um, "--window")
    _require_safe_output(layout_path, output_path)

    layout, kdb, dbu, top_cell, bounds = _load_scene(
        layout_path, top, boundary, extent_um
    )
    # Validates every chosen entry's windows before any lattice is allocated.
    tilings = Tilings(kdb, bounds, window, dbu, entries)
    excluded = _exclusion_region(kdb, exclude_um, dbu)
    area = bounds - excluded

    levels = [level for pattern in rules.patterns for level in pattern.levels]
    file_rules: list[FillRule | PatternLevel] = [*rules.layers, *levels]
    destinations: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for other in file_rules:
        destinations.setdefault(other.layer, []).extend(other.fill_layers)
    placed: dict[tuple[int, int], list[Any]] = {}
    placements: dict[tuple[int, int], _Placement] = {}

    def geometry(lay: tuple[int, int], fill_layers: Sequence[tuple[int, int]]) -> Any:
        return _level_geometry(kdb, layout, top_cell, lay, fill_layers, placed)

    def coverage(lay: tuple[int, int]) -> Any:
        """A summed layer: its drawing and all the fill the file maps to it."""
        return geometry(lay, destinations.get(lay, ()))

    def place(rule: FillRule) -> None:
        placement = _fill_rule(
            kdb,
            layout,
            top_cell,
            rule,
            geometry(rule.layer, rule.fill_layers),
            area,
            tilings,
            dbu,
            coverage,
            file_rules,
            placed,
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
        tilings.window_dbu,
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


def _fill_patterns(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    patterns: Sequence[tuple[int, FillPattern]],
    bounds: Any,
    area: Any,
    window_dbu: int,
    dbu: float,
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
) -> tuple[list[dict[str, Any]], list[tuple[tuple[int, int], list[Any]]]]:
    """Place each pattern in file order; return ``(report entries,
    [(fill layer, boxes)])``."""
    reports: list[dict[str, Any]] = []
    written: list[tuple[tuple[int, int], list[Any]]] = []
    if not patterns:
        return reports, written
    tiling = _Tiling(kdb, bounds, window_dbu)
    for index, pattern in patterns:
        report, added = _fill_pattern(
            kdb,
            layout,
            top_cell,
            pattern,
            f"patterns[{index}]",
            bounds,
            area,
            tiling,
            dbu,
            file_rules,
            placed,
        )
        reports.append(report)
        written.extend(added)
    return reports, written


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


def _place_tile(
    kdb: Any,
    x: int,
    y: int,
    members: Sequence[_Member],
    levels: Sequence[_Level],
    tiling: _Tiling,
) -> bool:
    """Record the tile's area and boxes only after every level accepts it."""
    boxes = [
        kdb.Box(x + m.dx, y + m.dy, x + m.dx + m.width, y + m.dy + m.height)
        for m in members
    ]
    if not all(
        levels[member.level].admits(box)
        for box, member in zip(boxes, members, strict=True)
    ):
        return False

    added: list[dict[int, float]] = [{} for _ in levels]
    for box, member in zip(boxes, members, strict=True):
        level_areas = added[member.level]
        for index, area in tiling.overlapped(box):
            level_areas[index] = level_areas.get(index, 0.0) + area
    if not all(state.passes(areas) for state, areas in zip(levels, added, strict=True)):
        return False
    if any(state.floors is not None for state in levels) and not any(
        state.lacks(areas) for state, areas in zip(levels, added, strict=True)
    ):
        return False

    for state, areas in zip(levels, added, strict=True):
        for index, area in areas.items():
            state.have[index] += area
    for box, member in zip(boxes, members, strict=True):
        levels[member.level].boxes.append(box)
    return True


def _fill_pattern(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    pattern: FillPattern,
    where: str,
    bounds: Any,
    area: Any,
    tiling: _Tiling,
    dbu: float,
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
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
            *_free(kdb, layout, top_cell, level, area, dbu, file_rules, placed),
            members,
            sites,
            tiling,
        )
        for index, level in enumerate(pattern.levels)
    ]
    count = 0
    for x, y in sites:
        if _place_tile(kdb, x, y, members, levels, tiling):
            count += 1

    entries: list[dict[str, Any]] = []
    written: list[tuple[tuple[int, int], list[Any]]] = []
    for state in levels:
        fill_layer = state.level.fill_layer
        after = state.drawn + _region(kdb, state.boxes)
        after.merge()
        entries.append(
            _level_entry(
                state.level,
                len(state.boxes),
                state.before,
                tiling.covered(after),
                tiling,
                state.floors,
                state.caps,
                dbu,
            )
        )
        written.append((fill_layer, state.boxes))
    report = {
        "pitch_um": list(pattern.pitch_um),
        "placement_count": count,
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
