"""A density judged over the whole fill boundary, for ``klt fill`` presets
whose PDK states global rules (:mod:`fill_presets_ihp`).

The rules engine (:mod:`fill_rules`) fills window by window. A global rule
can still be missed that way: windows that cannot reach the goal pull the
whole-boundary figure under it while other windows have room. So the engine
enforces the global maximum from the first tile and tops up within the
window maximums until the global minimum is met or no site is left.

The figure is the one a global density rule takes: drawing and fill, minus
slits, over the boundary area. A ``--rules`` file has no key for it. Only
``klayout.db`` is used.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple

from .fill_rules_enclosure import _drawn_polygons
from .fill_rules_union import _twice_area
from .fill_windows import Limit, Tiling


class GlobalDensity(NamedTuple):
    """One drawing layer's whole-boundary limits, and the layer whose shapes
    are cut out of its metal before it is measured."""

    min_density: float
    max_density: float
    slit_layer: tuple[int, int]


class GlobalLimits:
    """The chip-wide cap counts every accepted tile, including during top-up."""

    def __init__(
        self,
        kdb: Any,
        layout: Any,
        top_cell: Any,
        goal: GlobalDensity,
        drawn: Sequence[Any],
        tiling: Tiling,
        search: Any,
    ) -> None:
        # The PDK divides the entire top cell's metal area by the chip area.
        # Only an explicit --extent also clips the numerator.
        metal = kdb.Region(list(drawn))
        if search is not None:
            metal &= tiling.bounds
        metal -= kdb.Region(
            _drawn_polygons(kdb, layout, top_cell, goal.slit_layer, search)
        )
        self.goal = goal
        self.before = _twice_area(metal)
        self.maximum = Limit(tiling, [self.before], goal.max_density, [False], "max")

    def _minimum(self) -> Limit:
        """Start a top-up goal from the current whole-chip coverage."""
        return Limit(
            self.maximum.tiling,
            self.maximum.have,
            self.goal.min_density,
            [False],
            "min",
            min_tolerance=0,  # density.drc compares against the unrounded ratio.
        )

    def passes(self, windows: list[Limit]) -> Iterator[list[Limit]]:
        """Visit local goals first, then top up under the same caps."""
        capped = [*windows, self.maximum]
        yield capped
        minimum = self._minimum()
        # Only windows that stopped at their minimum can have unused sites.
        if minimum.unmet() and any(lim.reached() for lim in windows if not lim.is_max):
            yield [*capped, minimum]

    def would_exceed_max(self, added_area2: int) -> bool:
        """Every candidate lies inside the single global window."""
        return self.maximum.blocks([(0, added_area2)])

    def report(self) -> dict[str, Any]:
        area = self.maximum.tiling.areas[0]
        after = self.maximum.have[0]
        return {
            "before": round(float(self.before / area), 6),
            "after": round(float(after / area), 6),
            "min": self.goal.min_density,
            "max": self.goal.max_density,
            "min_reached": not self._minimum().unmet(),
            "max_exceeded": self.would_exceed_max(0),
        }
