"""The patches a ``min_area_repair`` layer pass has accepted, on a grid
(issue #10927).

``_repair_one_layer`` used to insert each patch into the top cell as soon as
it was accepted, so the next candidate was judged against it through the
cell's own layer query. On a cell whose shapes came from a stream reader --
what the DEF->GDS merge hands the pass -- the first query after an insert
rebuilds the cell's whole shape index, so judging ``v`` violations among
``n`` shapes cost ``v x n``. The pass now judges every candidate first and
inserts the patches together. Between those two steps :class:`AcceptedPatches`
answers, for the patches already accepted, the question the cell query
answers for the shapes already on the layer: is a candidate less than the
layer's spacing from one of them.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

#: Side, in database units, of one cell of the grid. Any side gives the same
#: answer; this one keeps each cell's list short at the 1 nm database unit of
#: sky130 and ASAP7.
PATCH_GRID_DBU = 1_000


def boxes_overlap(a: Any, b: Any) -> bool:
    """Whether two boxes share area. Boxes that only touch do not: two
    regions that merely touch intersect in zero area, which ``Region#&``
    reports as empty -- the cell query's own predicate."""
    return (
        a.left < b.right and a.right > b.left and a.bottom < b.top and a.top > b.bottom
    )


def _grid(box: Any) -> Iterable[tuple[int, int]]:
    """Every grid cell ``box`` overlaps."""
    for x in range(box.left // PATCH_GRID_DBU, box.right // PATCH_GRID_DBU + 1):
        for y in range(box.bottom // PATCH_GRID_DBU, box.top // PATCH_GRID_DBU + 1):
            yield (x, y)


class AcceptedPatches:
    """The patches one layer's pass has accepted so far, on a uniform grid.

    A patch is the box :func:`~klayout_tools.place_and_route_min_area.
    _candidate_patch` draws; the grid holds each one grown by ``clearance``.
    """

    def __init__(self, clearance: int) -> None:
        self._clearance = clearance
        self._patches: list[Any] = []
        self._cells: dict[tuple[int, int], list[Any]] = {}

    def __len__(self) -> int:
        return len(self._patches)

    def __iter__(self) -> Iterator[Any]:
        """In the order accepted: the order they are inserted in, and so the
        order the GDS writer emits them."""
        return iter(self._patches)

    def conflicts(self, candidate: Any) -> bool:
        """Whether an accepted patch lies less than ``clearance`` from
        ``candidate``: the same as ``candidate`` overlapping that patch grown
        by ``clearance``."""
        return any(
            boxes_overlap(candidate, grown)
            for cell in _grid(candidate)
            for grown in self._cells.get(cell, ())
        )

    def add(self, patch: Any) -> None:
        """Accept ``patch``: indexed, grown by ``clearance``, in every cell
        that grown box covers."""
        self._patches.append(patch)
        grown = patch.enlarged(self._clearance, self._clearance)
        for cell in _grid(grown):
            self._cells.setdefault(cell, []).append(grown)
