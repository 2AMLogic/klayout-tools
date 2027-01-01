"""Follow conductor contacts from seed geometry, one ``Region`` interaction per
step, without losing a contact net extraction makes (issue #12398).

``LayoutToNetlist`` tests the shapes as drawn. ``Region`` operations snap to the
database grid, so they can lose a tip thinner than one unit, or a corner that
meets a diagonal edge at one point, and with it a short. Between rectilinear
shapes they are exact. The walk therefore only ever sees rectilinear geometry:
each other shape is replaced by its bounding box (:func:`cover`). That can keep
a conductor that nothing reaches, never drop one that something does.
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


def as_drawn(region: kdb.Region) -> kdb.Region:
    """``region``, read shape by shape. Merging first would already snap."""
    drawn = region.dup()
    drawn.merged_semantics = False
    return drawn


def cover(region: kdb.Region) -> kdb.Region:
    """Merged rectilinear polygons containing every drawn shape of ``region``.

    Two shapes in contact have covers in contact, so they end up in one polygon
    (same layer) or in two that interact.
    """
    drawn = as_drawn(region)
    slanted = as_drawn(drawn.non_rectilinear())
    if slanted.is_empty():
        return drawn.merged()
    return (drawn.rectilinear() + slanted.extents()).merged()


def split_kept(region: kdb.Region, kept: kdb.Region) -> tuple[kdb.Region, kdb.Region]:
    """The drawn shapes of ``region`` on the ``kept`` polygons of its cover,
    and the rest."""
    hit, rest = as_drawn(region).split_interacting(kept)
    return as_drawn(hit), as_drawn(rest)


def trace(
    drawn: dict[Any, kdb.Region],
    seeds: dict[Any, kdb.Region],
    links: Sequence[tuple[Any, Any]],
) -> dict[Any, kdb.Region] | None:
    """Per layer key of ``drawn``, the :func:`cover` polygons connected to any
    seed through ``links``, or ``None`` if the walk does not settle."""
    import klayout.db as kdb

    remaining = {key: cover(region) for key, region in drawn.items()}
    kept = {key: kdb.Region() for key in drawn}
    frontier: dict[Any, kdb.Region] = {}
    for key, seed in seeds.items():
        if key in remaining:
            hit, remaining[key] = remaining[key].split_interacting(cover(seed))
            frontier[key] = hit
            kept[key] += hit
    both = [(a, b) for a, b in links if a in drawn and b in drawn]
    both += [(b, a) for a, b in both]
    for _round in range(MAX_TRACE_ROUNDS):
        if all(region.is_empty() for region in frontier.values()):
            return kept
        reached: dict[Any, kdb.Region] = defaultdict(kdb.Region)
        for source, target in both:
            front = frontier.get(source)
            if front is None or front.is_empty() or remaining[target].is_empty():
                continue
            hit, remaining[target] = remaining[target].split_interacting(front)
            kept[target] += hit
            reached[target] += hit
        frontier = reached
    return None
