"""Placement of the ``layers`` entries of ``klt fill --rules``, and the
geometry and density accounting they share with pattern levels. An entry's
limits are checked over their own windows (:mod:`fill_windows`); a pattern
level's over the ``--window`` tiling. Only ``klayout.db`` is used.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, NamedTuple

from .fill_rules_enclosure import _drawn_polygons, enclosed_candidates
from .fill_rules_file import FillRule
from .fill_rules_global import GlobalLimits
from .fill_rules_pattern import PatternLevel
from .fill_rules_sizes import select_sizes
from .fill_rules_spacing import placement_area
from .fill_windows import Area, Limit, Tiling, Tilings

#: A level's window counts as at a density limit while it is within this of
#: it, so a limit that is exactly met is neither refused nor reported as missed.
DENSITY_EPS = 1e-9


class _Placement(NamedTuple):
    """An entry's new boxes by destination, ``(size, shape count)`` of each
    listed rectangle that added fill, the ``--window`` coverage before them and
    the limits, whose coverage counts them."""

    split: list[list[Any]]
    used: list[tuple[tuple[float, float], int]]
    before: list[Area]
    limits: list[Limit]


def _level_geometry(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    lay: tuple[int, int],
    fill_layers: Sequence[tuple[int, int]],
    bounds: Any,
    placed: dict[tuple[int, int], list[Any]],
) -> list[Any]:
    """``lay``'s drawn shapes, the fill the input holds on ``fill_layers`` and
    what this run has ``placed`` there, each polygon as drawn. ``bounds`` is
    the search box, or None to read the entire selected cell."""
    polygons = [
        polygon
        for layer in dict.fromkeys((lay, *fill_layers))
        for polygon in _drawn_polygons(kdb, layout, top_cell, layer, bounds)
    ]
    polygons.extend(
        kdb.Polygon(box) for layer in fill_layers for box in placed.get(layer, [])
    )
    return polygons


def _fill_rule(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    rule: FillRule,
    drawn: list[Any],
    area: Any,
    tilings: Tilings,
    dbu: float,
    coverage: Callable[[tuple[int, int]], list[Any]],
    file_rules: Sequence[FillRule | PatternLevel],
    placed: dict[tuple[int, int], list[Any]],
    global_limits: GlobalLimits | None = None,
    manufacturing_grid_um: float | None = None,
) -> _Placement:
    """Choose sites against the current layout and group them by destination.
    Each listed size is selected in the free area, clear of the earlier sizes,
    then shared out.

    ``drawn`` is the entry's :func:`_level_geometry` before its fill (less
    slits for a preset, as only densities are read from it), and
    ``coverage`` that of any drawing layer a sum names. ``file_rules``
    includes all entries and pattern levels. ``placed`` groups the new boxes
    placed so far by fill layer, for spacing and enclosure checks.
    The optional global limits govern both passes of :func:`select_sizes`.
    Only the window limits contribute to the per-window misses.
    """
    measuring = tilings.measuring
    before = measuring.covered(drawn)
    markers = [
        polygon
        for lay in rule.exempt_layers
        for polygon in _drawn_polygons(
            kdb, layout, top_cell, lay, tilings.bounds.bbox()
        )
    ]
    limits: list[Limit] = []
    if rule.min_density is not None or rule.sum_min is not None:
        limits += _minimums(rule, drawn, before, markers, tilings, coverage)
    if rule.max_density is not None:
        tiling = tilings.of(rule, "max")
        limits.append(
            Limit(
                tiling,
                before if tiling is measuring else tiling.covered(drawn),
                rule.max_density,
                tiling.exempted(markers),
                "max",
            )
        )
    free, anchor, clear = placement_area(
        kdb, layout, top_cell, rule, area, measuring.outline, file_rules, placed, dbu
    )
    split, used = select_sizes(
        kdb,
        rule,
        free,
        anchor,
        limits,
        dbu,
        lambda sites: enclosed_candidates(
            kdb, layout, top_cell, rule.enclosed_by, clear(sites), placed, dbu
        ),
        global_limits,
        manufacturing_grid_um,
    )
    return _Placement(split, used, before, limits)


def _minimums(
    rule: FillRule,
    drawn: list[Any],
    before: list[Area],
    markers: Sequence[Any],
    tilings: Tilings,
    coverage: Callable[[tuple[int, int]], list[Any]],
) -> list[Limit]:
    """The rule's minimums over the minimum's windows, none of them held
    where a window touches a marker: its own, then the summed one, whose
    starting coverage adds the other layers' as the output will hold them."""
    tiling = tilings.of(rule, "min")
    exempt = tiling.exempted(markers)
    start = before if tiling is tilings.measuring else tiling.covered(drawn)
    minimums: list[Limit] = []
    if rule.min_density is not None:
        minimums.append(Limit(tiling, start, rule.min_density, exempt, "min"))
    if rule.sum_min is not None:
        summed = _summed_areas(tiling, start, rule.sum_min.layers, coverage)
        others = [total - own for total, own in zip(summed, start, strict=True)]
        minimums.append(
            Limit(tiling, summed, rule.sum_min.min_density, exempt, "sum_min", others)
        )
    return minimums


def _summed_areas(
    tiling: Tiling,
    own: Sequence[Area],
    layers: tuple[tuple[int, int], ...],
    coverage: Callable[[tuple[int, int]], list[Any]],
) -> list[Area]:
    summed = list(own)
    for lay in layers:
        for index, area in enumerate(tiling.covered(coverage(lay))):
            summed[index] += area
    return summed


def _limits(
    entry: FillRule | PatternLevel, areas: Sequence[Area]
) -> tuple[list[float] | None, list[float] | None]:
    """Per window, the covered area below which it misses ``min_density``
    and the area above which it exceeds ``max_density`` (``None``: no limit)."""
    floors = caps = None
    if entry.min_density is not None:
        floors = [(entry.min_density - DENSITY_EPS) * area for area in areas]
    if entry.max_density is not None:
        caps = [(entry.max_density + DENSITY_EPS) * area for area in areas]
    return floors, caps
