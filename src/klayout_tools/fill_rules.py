"""``klt fill --rules``: fill any process from the rules file the user gives.

Each rule of the file (:mod:`fill_rules_file`) names a drawing layer, its fill
destinations and that layer's own spacing, fill rectangle, alignment grid, keep-out
layers and density limits. Everything else is the built-in fill's (``fill.py``):
blockers are the drawn shapes and any fill already on the fill destinations, free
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
from dataclasses import replace
from typing import Any, NamedTuple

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
from .fill_rules_file import (
    FillPattern,
    FillRule,
    FillRules,
    PatternLevel,
    load_fill_rules,
)
from .fill_rules_layer import DENSITY_EPS as DENSITY_EPS
from .fill_rules_layer import _entry, _fill_rule, _free, _layer_name, _limits, _Tiling
from .fill_rules_pattern import _check_replicas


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
                 "fill_counts": {"l/d": n},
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
                 "levels": [a layer entry without fill_counts, fill_size_um,
                            fill_gap_um and grid_um]},
            ],
        }

    A rule with two fill layers reports ``fill_layer`` as the list of the two
    ``"l/d"`` names and ``fill_counts`` holds, per destination, how many of
    the ``fill_shape_count`` new shapes went there, zero included.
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
        report, per_layer = _fill_rule(
            kdb, layout, top_cell, rule, bounds, excluded, tiling, dbu
        )
        reports.append(report)
        new_shapes.extend(per_layer)

    pattern_reports: list[dict[str, Any]] = []
    for index, pattern in patterns:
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
        if _place_tile(kdb, x, y, members, levels, tiling):
            placed += 1

    entries: list[dict[str, Any]] = []
    written: list[tuple[tuple[int, int], list[Any]]] = []
    for state in levels:
        fill_layer = state.level.fill_layer
        region = kdb.Region()
        for box in state.boxes:
            region.insert(box)
        after = state.drawn + region
        after.merge()
        entries.append(
            _entry(
                state.level,
                {_layer_name(fill_layer): len(state.boxes)},
                state.before,
                tiling.covered(after),
                tiling,
                state.floors,
                state.caps,
                dbu,
                {},
            )
        )
        written.append((fill_layer, state.boxes))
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
    _check_snapped(pattern, pitch_x, pitch_y, members, where, dbu)
    return pitch_x, pitch_y, members


def _check_snapped(
    pattern: FillPattern,
    pitch_x: int,
    pitch_y: int,
    members: Sequence[_Member],
    where: str,
    dbu: float,
) -> None:
    """Repeat the file's overlap check on the geometry that will be written.
    Pitch, offsets and sizes round to the database grid one by one, which can
    push rectangles that are clear of each other in micrometres into each
    other."""

    def um(x: int, y: int) -> tuple[float, float]:
        return round(x * dbu, 9), round(y * dbu, 9)

    _check_replicas(
        um(pitch_x, pitch_y),
        [
            replace(own, offset_um=um(m.dx, m.dy), size_um=um(m.width, m.height))
            for own, m in zip(pattern.members, members, strict=True)
        ],
        f"{where} (snapped to the {dbu} um database grid)",
    )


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
