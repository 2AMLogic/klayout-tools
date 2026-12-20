"""The bounded set of legal placements a search keeps for routed verification (#10004).

Beside its best placement, the search reports the next best distinct legal
ones it met: a small set a router can try in turn (Epic #8890, Phase 4).
:class:`Candidate` is one of them with the geometry oracle's verdict, and
nothing here is routed. :func:`offer` keeps a pool of them best first under
one bound, so the set never grows with the work limit.
``macro_packing_hierarchy.py`` owns the pool across variant assignments.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from macro_packing_case import Placement

if TYPE_CHECKING:
    from macro_packing_hierarchy import VariantPlan

#: Legal placements kept for routed verification: the reported one and the
#: next best distinct ones.
MAX_CANDIDATES = 8
NM_PER_UM = 1000


def coordinate_um(nm: int) -> float:
    """Convert a placement coordinate to µm only if compose can replay it exactly."""
    um = nm / NM_PER_UM
    if Fraction(str(um)) * NM_PER_UM != nm:
        raise ValueError(f"{nm} nm cannot be replayed exactly as a compose coordinate")
    return um


@dataclass
class Candidate:
    """A legal placement kept for routed verification.

    ``attempts`` counts the budgeted attempts through its occurrence within
    its assignment. Its verdict is the geometry oracle's: nothing is routed.
    """

    rows: list[Placement]
    verification: dict
    attempts: int
    plan: VariantPlan | None = None

    def same_placement(self, other: Candidate) -> bool:
        selection = self.plan.selection if self.plan else None
        other_selection = other.plan.selection if other.plan else None
        return self.rows == other.rows and selection == other_selection

    def replayable(self) -> bool:
        try:
            for row in self.rows:
                coordinate_um(row.x)
                coordinate_um(row.y)
        except (ValueError, OverflowError):
            return False
        return True


def offer(
    pool: list[tuple[tuple, Candidate]],
    rank: tuple,
    candidate: Candidate,
    limit: int,
) -> None:
    """Keep a legal placement among the best ``limit`` by ``rank``, best first.

    A placement with the same variant selection is kept once. Of two with
    one rank the earlier occurrence stays.
    """
    if limit <= 0 or any(kept.same_placement(candidate) for _, kept in pool):
        return
    index = len(pool)
    while index > 0 and rank < pool[index - 1][0]:
        index -= 1
    if index < limit and candidate.replayable():
        pool.insert(index, (rank, candidate))
        del pool[limit:]
