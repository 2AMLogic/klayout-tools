"""Follow conductor contacts from seed geometry, one ``Region`` interaction per
step, by the rule net extraction uses (issue #12398).

``Region.split_interacting`` is a boolean-scanner overlap test. It can miss a
corner that meets a diagonal edge at one point, or overlaps it by a fraction of
a database unit. ``LayoutToNetlist`` connects both, so a walk relying on that
test alone drops a polygon the full trace keeps, and can hide a short.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

    import klayout.db as kdb

#: Give up (and keep everything) when a walk is still growing after this many
#: layer-to-layer steps.
MAX_TRACE_ROUNDS = 128


def _slanted(region: kdb.Region) -> bool:
    return not region.non_rectilinear().is_empty()


def split_touching(
    region: kdb.Region, probe: kdb.Region, slanted: bool
) -> tuple[kdb.Region, kdb.Region]:
    """``region`` split into the polygons in contact with ``probe`` and the rest.

    Between rectilinear shapes the overlap test is exact. With ``slanted``
    geometry on either side, also test against the probe grown by 1 DBU (slack
    for the rounding of merged diagonals) and against its edges, an exact
    geometric test that finds the shallow tips the scanner collapses. Both can
    only keep more.
    """
    if not slanted:
        hit, rest = region.split_interacting(probe)
        return hit, rest
    hit, rest = region.split_interacting(probe.sized(1))
    touched, rest = rest.split_interacting(probe.edges())
    return hit + touched, rest


def trace(
    merged: dict[Any, kdb.Region],
    seeds: dict[Any, kdb.Region],
    links: Sequence[tuple[Any, Any]],
) -> dict[Any, kdb.Region] | None:
    """The polygons of ``merged`` (one merged region per layer key) connected
    to any seed through ``links``, or ``None`` if the walk does not settle."""
    import klayout.db as kdb

    remaining = dict(merged)
    kept = {key: kdb.Region() for key in merged}
    slanted = {key for key, region in merged.items() if _slanted(region)}
    frontier: dict[Any, kdb.Region] = {}
    for key, seed in seeds.items():
        if key in remaining:
            frontier[key], remaining[key] = split_touching(
                remaining[key], seed, key in slanted or _slanted(seed)
            )
            kept[key] += frontier[key]
    both = [(a, b) for a, b in links if a in merged and b in merged]
    both += [(b, a) for a, b in both]
    # Merging joins every contact within a rectilinear layer, but can leave two
    # polygons apart that touch on a diagonal.
    both += [(key, key) for key in slanted]
    for _round in range(MAX_TRACE_ROUNDS):
        if all(region.is_empty() for region in frontier.values()):
            return kept
        reached: dict[Any, kdb.Region] = defaultdict(kdb.Region)
        for source, target in both:
            front = frontier.get(source)
            if front is None or front.is_empty() or remaining[target].is_empty():
                continue
            hit, remaining[target] = split_touching(
                remaining[target], front, source in slanted or target in slanted
            )
            kept[target] += hit
            reached[target] += hit
        frontier = reached
    return None
