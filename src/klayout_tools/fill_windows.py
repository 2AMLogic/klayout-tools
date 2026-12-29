"""The density windows of ``klt fill --rules`` and the limits checked over
them.

:class:`Tiling` is one lattice of windows over the boundary: squares that
start at its lower-left corner, move by a step and are clipped where they
overhang it. :class:`Tilings` builds them once per (window, step) of a run,
the ``--window`` one that measures the densities included. :class:`Limit` is
one density limit over one tiling: the area each window must reach or may
not pass, the windows an entry exempts, and the coverage so far.
:func:`select` takes the tiles the limits allow. :mod:`fill_rules` reports the
final misses.

Areas are exact, of the shapes as drawn (:mod:`fill_rules_exact`), in units of
half a DBU²: ``int``, or ``Fraction`` where a sloped edge is cut between whole
units. Tiles are clear of the drawing and of each other, so a window's
coverage is what it held before plus each tile's clipped area.

Headless invariant: only ``klayout.db`` (``Region`` booleans) is used.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from fractions import Fraction
from typing import Any

from ._layout import bbox_um_dict
from .fill import FillError
from .fill_rules_exact import covered_areas, touching_windows
from .fill_rules_file import FillRule
from .fill_rules_union import areas_in

#: Tolerance for a minimum expressed as a fraction of the window area.
DENSITY_EPS = Fraction(1, 10**9)

#: An exact area in units of half a DBU².
Area = int | Fraction


def _twice(area: Fraction) -> Area:
    """``area`` in half DBU², as an ``int`` when it is whole."""
    value = 2 * area
    return value.numerator if value.denominator == 1 else value


class Tiling:
    """The density windows over a boundary: ``window_dbu`` squares starting
    at its lower-left corner, ``step_dbu`` apart on each axis (the window
    size itself: they do not overlap), each clipped to the boundary, row by
    row from the lower left. With ``step_dbu`` below ``window_dbu`` the
    windows overlap and the last row and column of them overhang the
    boundary, clipped like every other. ``outline`` is the boundary's
    polygons as drawn (``None``: those of ``bounds``).
    """

    def __init__(
        self,
        kdb: Any,
        bounds: Any,
        window_dbu: int,
        step_dbu: int,
        outline: list[Any] | None = None,
    ) -> None:
        self.kdb = kdb
        self.bounds = bounds
        self.outline = (
            [polygon.dup() for polygon in bounds.each()] if outline is None else outline
        )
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
        self.areas = [_twice(a) for a in areas_in(kdb, self.outline, self.windows)]

    def covered(self, polygons: Iterable[Any]) -> list[Area]:
        """The area of the union of ``polygons``, as drawn, inside each window
        and the boundary.

        A row of windows is served from the polygons that touch the row's
        band, whole, so a large level is not evaluated once per window."""
        out: list[Area] = [0] * len(self.windows)
        index = self.kdb.Shapes()
        for polygon in polygons:
            index.insert(polygon)
        for row in range(self.rows):
            first, end = row * self.columns, (row + 1) * self.columns
            band = self.windows[first:end]
            frame = self.kdb.Box(
                band[0].left, band[0].bottom, band[-1].right, band[0].top
            )
            near = [
                shape.polygon
                for shape in index.each_touching(self.kdb.Shapes.SAll, frame)
            ]
            if near:
                areas = covered_areas(self.kdb, near, self.outline, band)
                out[first:end] = [_twice(a) for a in areas]
        return out

    def added(self, before: Sequence[Area], boxes: Iterable[Any]) -> list[Area]:
        """``before`` plus the clipped area of each tile of ``boxes``, none of
        which overlaps what ``before`` holds or another of them."""
        have = list(before)
        for box in boxes:
            for index, area in self.overlapped(box):
                have[index] += area
        return have

    def overlapped(self, tile: Any) -> list[tuple[int, int]]:
        """(window index, the tile's doubled area inside it) for every window the tile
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
        out: list[tuple[int, int]] = []
        for row in range(first_row, last_row + 1):
            bottom = origin_y + row * step
            overlap_y = min(tile.top, bottom + window) - max(tile.bottom, bottom)
            for col in range(first_col, last_col + 1):
                index = row * self.columns + col
                if self.areas[index] > 0 and overlap_y > 0:
                    left = origin_x + col * step
                    overlap_x = min(tile.right, left + window) - max(tile.left, left)
                    if overlap_x > 0:
                        out.append((index, 2 * overlap_x * overlap_y))
        return out

    def exempted(self, markers: Sequence[Any]) -> list[bool]:
        """Whether each window shares any point of the boundary with a marker."""
        return touching_windows(self.kdb, markers, self.outline, self.windows)


class Tilings:
    """The window tilings of a run, built once per (window, step) in database
    units. ``measuring`` is the ``--window`` one, over which the densities are
    reported; each limit uses the tiling :meth:`of` its kind."""

    def __init__(
        self,
        kdb: Any,
        bounds: Any,
        outline: list[Any],
        window_um: float,
        dbu: float,
        rules: Sequence[FillRule],
    ) -> None:
        self.kdb = kdb
        self.bounds = bounds
        self.outline = outline
        self.window_um = window_um
        self.dbu = dbu
        self.window_dbu = round(window_um / dbu)
        if self.window_dbu <= 0:
            raise FillError("--window too small to represent at this dbu")
        # Resolve every selected rule before even the measuring lattice is allocated.
        self._sizes = {
            (rule.layer, kind): self._size(rule, kind)
            for rule in rules
            for kind in ("min", "max")
        }
        self._built: dict[tuple[int, int], Tiling] = {}

    @property
    def measuring(self) -> Tiling:
        return self._build(self.window_dbu, self.window_dbu)

    @property
    def whole(self) -> Tiling:
        """One window covering the entire fill boundary."""
        box = self.bounds.bbox()
        side = max(box.right - box.left, box.top - box.bottom)
        return self._build(side, side)

    def window_of(self, rule: FillRule, kind: str) -> tuple[float, float]:
        """The ``min`` or ``max`` window of ``rule`` in um, and its step: the
        entry's own, else ``--window`` stepping by its own size."""
        window = getattr(rule, f"{kind}_window_um")
        step = getattr(rule, f"{kind}_step_um")
        window = self.window_um if window is None else window
        return window, window if step is None else step

    def of(self, rule: FillRule, kind: str) -> Tiling:
        return self._build(*self._sizes[rule.layer, kind])

    def _size(self, rule: FillRule, kind: str) -> tuple[int, int]:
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
        return window_dbu, step_dbu

    def _build(self, window_dbu: int, step_dbu: int) -> Tiling:
        key = (window_dbu, step_dbu)
        if key not in self._built:
            self._built[key] = Tiling(
                self.kdb, self.bounds, window_dbu, step_dbu, self.outline
            )
        return self._built[key]


class Limit:
    """One density limit over the non-exempt windows of a tiling.

    ``have`` starts at ``before`` and counts accepted fill. ``others`` is the part of
    it on other layers (a summed minimum's), which the entry's tiles do not
    change."""

    def __init__(
        self,
        tiling: Tiling,
        before: Sequence[Area],
        density: float,
        exempt: Sequence[bool],
        missed: str,
        others: Sequence[Area] | None = None,
        *,
        min_tolerance: Fraction | int = DENSITY_EPS,
    ) -> None:
        self.tiling = tiling
        self.missed = missed
        self.is_max = missed == "max"
        self.have = list(before)
        self.others = [0] * len(before) if others is None else others
        target = Fraction(str(density))
        if not self.is_max:
            target -= min_tolerance
        # Compare coverage * denominator with window area * numerator. This
        # keeps the integer fast path and the same exact threshold when later
        # fill changes a summed layer's coverage to a fractional area.
        self._denominator = target.denominator
        self._scaled_level: list[Area | None] = [
            None if skip else area * target.numerator
            for skip, area in zip(exempt, tiling.areas, strict=True)
        ]

    def _held(self, overlaps: list[tuple[int, int]]) -> list[tuple[int, int, Area]]:
        """(window index, tile area, scaled level) for each non-exempt overlap."""
        return [
            (i, a, level)
            for i, a in overlaps
            if (level := self._scaled_level[i]) is not None
        ]

    def blocks(self, overlaps: list[tuple[int, int]]) -> bool:
        """A maximum: a held window the tile would push past its level."""
        return any(
            (self.have[i] + a) * self._denominator > level
            for i, a, level in self._held(overlaps)
        )

    def needs(self, overlaps: list[tuple[int, int]]) -> bool:
        """A minimum: a held window the tile lies in that still lacks it."""
        return any(
            self.have[i] * self._denominator < level
            for i, _, level in self._held(overlaps)
        )

    def add(self, overlaps: list[tuple[int, int]]) -> None:
        """Count a tile taken."""
        for index, area in overlaps:
            self.have[index] += area

    def reached(self) -> bool:
        """A minimum: a held window that has it."""
        return any(
            level is not None and area * self._denominator >= level
            for area, level in zip(self.have, self._scaled_level, strict=True)
        )

    def unmet(self) -> bool:
        """A minimum: a held window that still lacks it."""
        return any(
            level is not None and area * self._denominator < level
            for area, level in zip(self.have, self._scaled_level, strict=True)
        )

    def misses(
        self, dbu: float, covered: Sequence[Area]
    ) -> list[tuple[int, dict[str, Any]]]:
        """The held windows still past the limit, as ``(window index, report
        ``misses`` entry)`` in tiling order."""
        # The window and step checked: the requested um rounded to the dbu.
        window_um = round(self.tiling.window_dbu * dbu, 9)
        step_um = round(self.tiling.step_dbu * dbu, 9)
        out: list[tuple[int, dict[str, Any]]] = []
        for index, (area, window_area) in enumerate(
            zip(covered, self.tiling.areas, strict=True)
        ):
            level = self._scaled_level[index]
            if level is None or window_area <= 0:
                continue
            scaled = area * self._denominator
            if (scaled > level) if self.is_max else (scaled < level):
                out.append(
                    (
                        index,
                        {
                            "window_um": bbox_um_dict(self.tiling.windows[index], dbu),
                            "applied_window_um": window_um,
                            "applied_step_um": step_um,
                            "missed": self.missed,
                            "density_after": round(float(area / window_area), 6),
                        },
                    )
                )
        return out


def select(cands: list[Any], limits: Sequence[Limit]) -> list[Any]:
    """Candidates to add, in order. A tile goes in only if no held window it
    lies in would pass a maximum, and at least one held window it lies in
    still lacks one of the minimums; without any limit, every tile goes in.
    The tiles taken are counted in each limit's ``have``."""
    if not limits:
        return cands
    caps = [limit for limit in limits if limit.is_max]
    floors = [limit for limit in limits if not limit.is_max]
    tilings = dict.fromkeys(limit.tiling for limit in limits)
    chosen: list[Any] = []
    for tile in cands:
        over = {tiling: tiling.overlapped(tile) for tiling in tilings}
        if any(cap.blocks(over[cap.tiling]) for cap in caps):
            continue
        if floors and not any(floor.needs(over[floor.tiling]) for floor in floors):
            continue
        chosen.append(tile)
        for limit in limits:
            limit.add(over[limit.tiling])
    return chosen
