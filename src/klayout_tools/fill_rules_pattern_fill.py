"""Placement of the ``patterns`` entries of ``klt fill --rules``: each unit of
rectangles goes in whole, at every lattice site that all of its levels accept.
A level's limits are checked over the ``--window`` tiling. Only ``klayout.db``
is used.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from .fill_rules_file import FillRule
from .fill_rules_layer import _level_geometry, _limits
from .fill_rules_pattern import (
    FillPattern,
    PatternLevel,
    _Member,
    _pattern_dims,
    _sites,
)
from .fill_rules_report import _layer_name, _level_entry
from .fill_rules_spacing import placement_area
from .fill_rules_union import local_origin
from .fill_windows import Tiling, Tilings


def _fill_patterns(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    patterns: Sequence[tuple[int, FillPattern]],
    bounds: Any,
    area: Any,
    tilings: Tilings,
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
    # The ``--window`` lattice: windows that do not overlap.
    tiling = tilings.measuring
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
    """A pattern level's eligible rectangles and density accounting."""

    def __init__(
        self,
        kdb: Any,
        index: int,
        level: PatternLevel,
        before: list[Any],
        free: Any,
        clear: Callable[[list[Any]], list[Any]],
        members: Sequence[_Member],
        sites: Sequence[tuple[int, int]],
        tiling: Tiling,
    ) -> None:
        self.level = level
        self.before = before
        self.floors, self.caps = _limits(level, tiling.areas)
        self.have = list(self.before)
        self.boxes: list[Any] = []
        # Centre all candidate sites, including ones outside this level's free area.
        cx, cy = local_origin(tiling.bounds.bbox())
        rects = kdb.Region()
        rects.merged_semantics = False
        for x, y in sites:
            for member in members:
                if member.level == index:
                    left, bottom = x + member.dx - cx, y + member.dy - cy
                    rects.insert(
                        kdb.Box(
                            left, bottom, left + member.width, bottom + member.height
                        )
                    )
        rects.select_inside(free.moved(-cx, -cy))
        boxes = [polygon.bbox().moved(cx, cy) for polygon in rects.each()]
        self.inside = {_corners(box) for box in clear(boxes)}

    def admits(self, tile: Any) -> bool:
        return _corners(tile) in self.inside

    def passes(self, added: dict[int, int]) -> bool:
        """The maximum holds in every window the added area lies in."""
        return self.caps is None or all(
            self.have[i] + a <= self.caps[i] for i, a in added.items()
        )

    def lacks(self, added: dict[int, int]) -> bool:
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
    tiling: Tiling,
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

    added: list[dict[int, int]] = [{} for _ in levels]
    for box, member in zip(boxes, members, strict=True):
        level_areas = added[member.level]
        for index, area in tiling.overlapped(box):
            level_areas[index] = level_areas.get(index, 0) + area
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
    tiling: Tiling,
    dbu: float,
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
) -> tuple[dict[str, Any], list[tuple[tuple[int, int], list[Any]]]]:
    """Place one pattern at every site that takes it; return ``(report
    entry, [(fill layer, boxes)])``."""
    pitch_x, pitch_y, members = _pattern_dims(pattern, where, dbu)
    sites = _sites(bounds.bbox(), members, pitch_x, pitch_y)
    levels = []
    for index, level in enumerate(pattern.levels):
        drawn = _level_geometry(
            kdb,
            layout,
            top_cell,
            level.layer,
            level.fill_layers,
            bounds.bbox(),
            placed,
        )
        before = tiling.covered(drawn)
        free, _, clear = placement_area(
            kdb, layout, top_cell, level, area, tiling.outline, file_rules, placed, dbu
        )
        levels.append(
            _Level(kdb, index, level, before, free, clear, members, sites, tiling)
        )
    count = 0
    for x, y in sites:
        if _place_tile(kdb, x, y, members, levels, tiling):
            count += 1

    entries: list[dict[str, Any]] = []
    written: list[tuple[tuple[int, int], list[Any]]] = []
    for state in levels:
        fill_layer = state.level.fill_layer
        entries.append(
            _level_entry(
                state.level,
                len(state.boxes),
                state.before,
                state.have,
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
