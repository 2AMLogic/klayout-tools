"""The density windows of ``klt fill --rules`` and the limits checked over
them.

:class:`Tiling` is one lattice of windows over the boundary: squares that
start at its lower-left corner, move by a step and are clipped where they
overhang it. :class:`Tilings` builds them once per (window, step) of a run,
the ``--window`` one that measures the densities included. :class:`Limit` is
one density limit over one tiling: the area each window must reach or may
not pass, the windows an entry exempts, and the running coverage that grows
as fill is chosen. :mod:`fill_rules` selects tiles against the limits and
reports their misses.

Headless invariant: only ``klayout.db`` (``Region`` booleans) is used.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ._layout import bbox_um_dict
from .fill import FillError, _area
from .fill_rules_file import FillRule

#: A window counts as at a density limit while it is within this of it, so a
#: limit that is exactly met is neither refused nor reported as missed.
DENSITY_EPS = 1e-9


class Tiling:
    """The density windows over a boundary: ``window_dbu`` squares starting
    at its lower-left corner, ``step_dbu`` apart on each axis (the window
    size itself: they do not overlap), each clipped to the boundary, row by
    row from the lower left. With ``step_dbu`` below ``window_dbu`` the
    windows overlap and the last row and column of them overhang the
    boundary, clipped like every other.
    """

    def __init__(self, kdb: Any, bounds: Any, window_dbu: int, step_dbu: int) -> None:
        self.kdb = kdb
        self.window_dbu = window_dbu
        self.step_dbu = step_dbu
        box = bounds.bbox()
        self.origin = (box.left, box.bottom)
        self.right = box.right
        self.top = box.top
        self.columns = -(-(box.right - box.left) // step_dbu)
        self.rows = -(-(box.top - box.bottom) // step_dbu)
        self.windows = [
            kdb.Box(x, y, min(x + window_dbu, box.right), min(y + window_dbu, box.top))
            for y in (box.bottom + row * step_dbu for row in range(self.rows))
            for x in (box.left + col * step_dbu for col in range(self.columns))
        ]
        self.regions = [
            kdb.Region(win) & bounds if not bounds.is_box() else kdb.Region(win)
            for win in self.windows
        ]
        self.areas: list[float] = [_area(region) for region in self.regions]

    def covered(self, region: Any) -> list[float]:
        """``region``'s area inside each window, in dbu^2.

        A row of windows is served from the part of ``region`` in the row's
        band, so a large region costs one operation against the whole of it
        per row, and only small ones per window. A cut through a sloped edge
        rounds to the database unit, so only rectilinear geometry is cut to
        the band: with sloped edges the row keeps whole polygons, and each
        window is one intersection with them."""
        out = [0.0] * len(self.regions)
        box = region.bbox()
        if box.empty():
            return out
        origin_x, origin_y = self.origin
        exact_cut = region.non_rectilinear().is_empty()
        for row in range(self.rows):
            bottom = origin_y + row * self.step_dbu
            top = min(bottom + self.window_dbu, self.top)
            if bottom >= box.top or top <= box.bottom:
                continue
            band = self.kdb.Region(self.kdb.Box(origin_x, bottom, self.right, top))
            strip = region & band if exact_cut else region.interacting(band)
            if strip.is_empty():
                continue
            for col in range(self.columns):
                index = row * self.columns + col
                if self.areas[index] > 0 and self.windows[index].touches(box):
                    out[index] = _area(strip & self.regions[index])
        return out

    def overlapped(self, tile: Any) -> list[tuple[int, float]]:
        """(window index, the tile's area inside it) for every window the tile
        lies in: one entry per window for a tile that crosses an edge.

        The index arithmetic relies on the windows being listed row by row
        from the lower left. A tile lies inside the boundary, so
        intersecting it with the unclipped window square is enough."""
        origin_x, origin_y = self.origin
        window, step = self.window_dbu, self.step_dbu
        first_row = max(0, -((origin_y + window - tile.bottom - 1) // step))
        last_row = (tile.top - 1 - origin_y) // step
        first_col = max(0, -((origin_x + window - tile.left - 1) // step))
        last_col = (tile.right - 1 - origin_x) // step
        out: list[tuple[int, float]] = []
        for row in range(first_row, last_row + 1):
            bottom = origin_y + row * step
            overlap_y = min(tile.top, bottom + window) - max(tile.bottom, bottom)
            for col in range(first_col, last_col + 1):
                index = row * self.columns + col
                if self.areas[index] > 0 and overlap_y > 0:
                    left = origin_x + col * step
                    overlap_x = min(tile.right, left + window) - max(tile.left, left)
                    if overlap_x > 0:
                        out.append((index, overlap_x * overlap_y))
        return out

    def exempted(self, marker: Any) -> list[bool]:
        """Which windows touch ``marker``: share any point with it, be that
        an area, an edge or a corner."""
        box = marker.bbox()
        if box.empty():
            return [False] * len(self.windows)
        return [
            window.touches(box) and not marker.interacting(region).is_empty()
            for window, region in zip(self.windows, self.regions, strict=True)
        ]


class Tilings:
    """The window tilings of a run, built once per (window, step) in database
    units. ``measuring`` is the ``--window`` one, over which the densities are
    reported; each limit uses the tiling :meth:`of` its kind."""

    def __init__(self, kdb: Any, bounds: Any, window_um: float, dbu: float) -> None:
        self.kdb = kdb
        self.bounds = bounds
        self.window_um = window_um
        self.dbu = dbu
        self.window_dbu = round(window_um / dbu)
        if self.window_dbu <= 0:
            raise FillError("--window too small to represent at this dbu")
        self._built: dict[tuple[int, int], Tiling] = {}

    @property
    def measuring(self) -> Tiling:
        return self._build(self.window_dbu, self.window_dbu)

    def window_of(self, rule: FillRule, kind: str) -> tuple[float, float]:
        """The ``min`` or ``max`` window of ``rule`` in um, and its step: the
        entry's own, else ``--window`` stepping by its own size."""
        window = getattr(rule, f"{kind}_window_um")
        step = getattr(rule, f"{kind}_step_um")
        window = self.window_um if window is None else window
        return window, window if step is None else step

    def of(self, rule: FillRule, kind: str) -> Tiling:
        """The ``min`` or ``max`` windows of ``rule``."""
        window, step = self.window_of(rule, kind)
        window_dbu = round(window / self.dbu)
        step_dbu = round(step / self.dbu)
        where = f"--rules layer {rule.name}"
        # In um, as written: rounding could bring a longer step down to the
        # window. It keeps the order, so step_dbu <= window_dbu follows.
        if step > window:
            raise FillError(
                f"{where}: {kind}_step_um {step} is above {kind}_window_um {window}"
            )
        if window_dbu <= 0:
            raise FillError(
                f"{where}: {kind}_window_um {window} too small to represent at this dbu"
            )
        if step_dbu <= 0:
            raise FillError(
                f"{where}: {kind}_step_um {step} too small to represent at this dbu"
            )
        return self._build(window_dbu, step_dbu)

    def _build(self, window_dbu: int, step_dbu: int) -> Tiling:
        key = (window_dbu, step_dbu)
        if key not in self._built:
            self._built[key] = Tiling(self.kdb, self.bounds, window_dbu, step_dbu)
        return self._built[key]


class Limit:
    """One density limit over one tiling. ``level`` is the covered area each
    window must reach (``missed`` ``min`` or ``sum_min``) or may not pass
    (``max``), ``None`` where the window is exempt. ``have`` is the running
    coverage, which grows as tiles are chosen."""

    def __init__(
        self,
        tiling: Tiling,
        before: Sequence[float],
        density: float,
        exempt: Sequence[bool],
        missed: str,
    ) -> None:
        self.tiling = tiling
        self.missed = missed
        self.is_max = missed == "max"
        self.have = list(before)
        shift = DENSITY_EPS if self.is_max else -DENSITY_EPS
        self.level: list[float | None] = [
            None if skip else (density + shift) * area
            for area, skip in zip(tiling.areas, exempt, strict=True)
        ]

    def _held(
        self, overlaps: list[tuple[int, float]]
    ) -> list[tuple[int, float, float]]:
        """(window index, tile area, level) for the windows this limit holds."""
        return [
            (i, a, level) for i, a in overlaps if (level := self.level[i]) is not None
        ]

    def blocks(self, overlaps: list[tuple[int, float]]) -> bool:
        """A maximum: a held window the tile would push past its level."""
        return self.is_max and any(
            self.have[i] + a > level for i, a, level in self._held(overlaps)
        )

    def needs(self, overlaps: list[tuple[int, float]]) -> bool:
        """A minimum: a held window the tile lies in that still lacks it."""
        return not self.is_max and any(
            self.have[i] < level for i, a, level in self._held(overlaps)
        )

    def add(self, overlaps: list[tuple[int, float]]) -> None:
        for i, a in overlaps:
            self.have[i] += a

    def misses(
        self, dbu: float, covered: Sequence[float]
    ) -> list[tuple[int, dict[str, Any]]]:
        """The held windows still past the limit, as ``(window index, report
        ``misses`` entry)`` in tiling order."""
        out: list[tuple[int, dict[str, Any]]] = []
        for index, (area, window_area) in enumerate(
            zip(covered, self.tiling.areas, strict=True)
        ):
            level = self.level[index]
            if level is None or window_area <= 0:
                continue
            if (area > level) if self.is_max else (area < level):
                out.append(
                    (
                        index,
                        {
                            "window_um": bbox_um_dict(self.tiling.windows[index], dbu),
                            "missed": self.missed,
                            "density_after": round(area / window_area, 6),
                        },
                    )
                )
        return out
