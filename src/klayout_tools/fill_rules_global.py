"""A density judged over the whole fill boundary, for ``klt fill`` presets
whose PDK states global rules (:mod:`fill_presets_ihp`).

The rules engine (:mod:`fill_rules`) fills window by window. A global rule
can still be missed that way: windows that cannot reach the goal pull the
whole-boundary figure under it while other windows have room. So the engine
enforces the global maximum from the first tile and tops up within the
window maximums until the global minimum is met or no site is left.

The metal a density rule counts is drawing and fill, minus slits
(:func:`without_slits`). The window limits and this global one, which divides
it by the boundary area, are both measured on it. A ``--rules`` file has no
key for either. Only ``klayout.db`` is used.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, NamedTuple

from .fill import FillError
from .fill_rules_enclosure import _drawn_polygons
from .fill_rules_union import _twice_area
from .fill_windows import Limit, Tiling


class GlobalDensity(NamedTuple):
    """One drawing layer's whole-boundary limits, and the layer whose shapes
    are cut out of its metal before it is measured."""

    min_density: float
    max_density: float
    slit_layer: tuple[int, int]


def require_area(
    goals: dict[tuple[int, int], GlobalDensity] | None, bounds: Any, dbu: float
) -> None:
    """Refuse a boundary with no area when a global density is to divide by it.
    A positive ``--extent`` can still round to nothing on the database grid."""
    if goals and bounds.is_empty():
        raise FillError(
            f"the fill boundary has no area at dbu {dbu:g} um; widen it to at "
            "least one database unit on each axis"
        )


def without_slits(
    kdb: Any,
    layout: Any,
    top_cell: Any,
    goal: GlobalDensity,
    drawn: list[Any],
    search: Any,
) -> list[Any]:
    """``drawn`` with the slits cut out, to measure density on. Clearance is
    judged from the drawing and slit shapes themselves, not from this.

    With no slits ``drawn`` is returned as it is: a boolean would round the
    points where sloped edges cross."""
    slits = _drawn_polygons(kdb, layout, top_cell, goal.slit_layer, search)
    if not slits:
        return drawn
    metal = kdb.Region(drawn) - kdb.Region(slits)
    return [polygon.dup() for polygon in metal.each()]


class GlobalLimits:
    """The chip-wide cap counts every accepted tile, including during top-up."""

    def __init__(
        self,
        kdb: Any,
        goal: GlobalDensity,
        metal: Sequence[Any],
        tiling: Tiling,
        search: Any,
    ) -> None:
        """``metal`` is the layer's :func:`without_slits` before its fill."""
        # The PDK divides the entire top cell's metal area by the chip area.
        # Only an explicit --extent also clips the numerator.
        metal = kdb.Region(list(metal))
        if search is not None:
            metal &= tiling.bounds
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
