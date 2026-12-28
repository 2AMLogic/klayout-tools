"""The report entries of ``klt fill --rules``: one per ``layers`` entry and
one per pattern level, each with the windows it misses.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from ._layout import bbox_um_dict
from .fill import _density_stats_of
from .fill_rules_file import FillRule
from .fill_rules_layer import _Placement, _summed_areas, _Tiling
from .fill_rules_pattern import PatternLevel
from .fill_rules_spacing import spacing_report
from .fill_windows import Tiling, Tilings


def _layer_name(layer: tuple[int, int]) -> str:
    return f"{layer[0]}/{layer[1]}"


def _densities(covered: Sequence[float], areas: Sequence[float]) -> list[float]:
    return [c / area for c, area in zip(covered, areas, strict=True) if area > 0]


def _entry(
    entry: FillRule | PatternLevel,
    fill_counts: dict[str, int],
    before: list[float],
    after: list[float],
    targeted: bool,
    geometry: dict[str, Any],
    misses: list[dict[str, Any]],
) -> dict[str, Any]:
    """The fields an entry and a pattern level share. ``before`` / ``after``
    are per-window densities; ``geometry`` is a ``layers`` entry's rectangle."""
    names = list(fill_counts)
    return {
        "layer": entry.name,
        "fill_layer": names[0] if len(names) == 1 else names,
        "fill_shape_count": sum(fill_counts.values()),
        **({"fill_counts": fill_counts} if isinstance(entry, FillRule) else {}),
        "density_before": _density_stats_of(before),
        "density_after": _density_stats_of(after),
        "target_reached": not misses if targeted else None,
        "spacing_um": entry.spacing_um,
        **geometry,
        "exclude_layers": [_layer_name(marker) for marker in entry.exclude_layers],
        **spacing_report(entry),
        "min_density": entry.min_density,
        "max_density": entry.max_density,
        "misses": misses,
    }


def _level_entry(
    level: PatternLevel,
    count: int,
    before: list[float],
    after: list[float],
    tiling: _Tiling,
    floors: list[float] | None,
    caps: list[float] | None,
    dbu: float,
) -> dict[str, Any]:
    """A pattern level's report entry, with the windows it misses."""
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
    return _entry(
        level,
        {_layer_name(level.fill_layer): count},
        _densities(before, tiling.areas),
        _densities(after, tiling.areas),
        floors is not None or caps is not None,
        {},
        misses,
    )


def _rule_entry(
    rule: FillRule,
    placed: _Placement,
    tilings: Tilings,
    coverage: Callable[[tuple[int, int]], Any],
) -> dict[str, Any]:
    """A ``layers`` entry's report entry, from the final layout: fill placed
    by later entries and by patterns counts in its sum."""
    measuring = tilings.measuring
    after = measuring.covered(placed.after)
    sum_min = rule.sum_min
    misses = _misses(rule, placed, tilings.dbu, {measuring: after}, coverage)
    names = rule.fill_names
    counts = {name: len(boxes) for name, boxes in zip(names, placed.split, strict=True)}
    report = _entry(
        rule,
        counts,
        _densities(placed.before, measuring.areas),
        _densities(after, measuring.areas),
        bool(placed.limits),
        {
            "fill_size_um": list(rule.fill_size_um),
            "fill_gap_um": list(rule.fill_gap_um),
            "grid_um": list(rule.grid_um) if rule.grid_um is not None else None,
        },
        misses,
    )
    min_window, min_step = tilings.window_of(rule, "min")
    max_window, max_step = tilings.window_of(rule, "max")
    report.update(
        {
            "min_window_um": min_window,
            "min_step_um": min_step,
            "max_window_um": max_window,
            "max_step_um": max_step,
            "exempt_layers": [_layer_name(lay) for lay in rule.exempt_layers],
            "sum_min_density": None
            if sum_min is None
            else {
                "layers": [_layer_name(lay) for lay in sum_min.layers],
                "min": sum_min.min_density,
            },
            "enclosed_by": [
                {
                    "fill_layer": _layer_name(group.fill_layer),
                    "drawn_layers": [_layer_name(lay) for lay in group.drawn_layers],
                    "margin_um": group.margin_um,
                }
                for group in rule.enclosed_by
            ],
        }
    )
    return report


def _misses(
    rule: FillRule,
    placed: _Placement,
    dbu: float,
    measured: dict[Tiling, list[int]],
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
