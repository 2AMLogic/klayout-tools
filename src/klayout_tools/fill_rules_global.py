"""A density judged over the whole fill boundary, for ``klt fill`` presets
whose PDK states global rules (:mod:`fill_presets_ihp`).

The rules engine (:mod:`fill_rules`) fills window by window. A global rule
can still be missed that way: windows that cannot reach the goal pull the
whole-boundary figure under it while other windows have room. So the engine
tops up, with sites the windows' maximums still allow, until the global
minimum is met or no site is left.

The figure is the one a global density rule takes: drawing and fill, minus
slits, over the boundary area. A ``--rules`` file has no key for it. Only
``klayout.db`` is used.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

from .fill_rules_enclosure import _drawn_polygons
from .fill_windows import Limit, Tiling


class GlobalDensity(NamedTuple):
    """One drawing layer's whole-boundary limits, and the layer whose shapes
    are cut out of its metal before it is measured."""

    min_density: float
    max_density: float
    slit_layer: tuple[int, int]


class GlobalTopUp:
    """The whole-boundary minimum of one layer as a single-window
    :class:`~klayout_tools.fill_windows.Limit` the site selection can take."""

    def __init__(
        self,
        kdb: Any,
        layout: Any,
        top_cell: Any,
        goal: GlobalDensity,
        drawn: Sequence[Any],
        bounds: Any,
        outline: list[Any],
    ) -> None:
        box = bounds.bbox()
        side = max(box.width(), box.height())
        tiling = Tiling(kdb, bounds, side, side, outline)
        metal = kdb.Region(list(drawn))
        metal.merge()
        metal &= bounds
        metal -= kdb.Region(
            _drawn_polygons(kdb, layout, top_cell, goal.slit_layer, box)
        )
        self.goal = goal
        # Areas are doubled, as everywhere in ``fill_windows``.
        self.before = 2 * sum(polygon.area() for polygon in metal.each_merged())
        self.limit = Limit(tiling, [self.before], goal.min_density, [False], "min")

    def report(self) -> dict[str, Any]:
        """The layer's ``global_density`` report entry, after every tile has
        been counted in :attr:`limit`."""
        area = self.limit.tiling.areas[0]
        after = self.limit.have[0]
        return {
            "before": round(float(self.before / area), 6),
            "after": round(float(after / area), 6),
            "min": self.goal.min_density,
            "max": self.goal.max_density,
            "min_reached": not self.limit.unmet(),
            "max_exceeded": float(after / area) > self.goal.max_density + 1e-9,
        }
