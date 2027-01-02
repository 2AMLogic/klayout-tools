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

from ._region_limits import BOOLEAN_COORD_MAX, BOOLEAN_COORD_MIN, BOOLEAN_SPAN_MAX

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    import klayout.db as kdb

#: Give up (and keep everything) when a walk is still growing after this many
#: layer-to-layer steps.
MAX_TRACE_ROUNDS = 128

#: The search extends beyond the routing by two DBU. This also covers the
#: one-DBU boxes around labels and pin probes.
SEARCH_PAD = 2


def fits_search(bounds: kdb.Box, transforms: Iterable[kdb.ICplxTrans] = ()) -> bool:
    """Check both frames before any integer transform or enlargement.

    CplxTrans maps integer boxes to doubles, so a coordinate beyond the
    signed DBU range is still visible. An ICplxTrans would already wrap it.
    """
    import klayout.db as kdb

    def fits(box: kdb.Box | kdb.DBox) -> bool:
        span = max(box.right - box.left, box.top - box.bottom)
        return (
            min(box.left, box.bottom) - SEARCH_PAD >= BOOLEAN_COORD_MIN
            and max(box.right, box.top) + SEARCH_PAD <= BOOLEAN_COORD_MAX
            and span + 2 * SEARCH_PAD <= BOOLEAN_SPAN_MAX
        )

    return fits(bounds) and all(fits(kdb.CplxTrans(t) * bounds) for t in transforms)


def place_probes(
    target: kdb.Shapes,
    cell: kdb.Cell,
    points: Sequence[kdb.Point],
    transforms: Sequence[kdb.ICplxTrans],
) -> bool:
    """Check the whole cell, including LEF points beyond its drawn bounds."""
    bounds = cell.bbox()
    for point in points:
        bounds += point
    if not fits_search(bounds, transforms):
        return False
    # Scaling a local box can round it to nothing. Box the placed point.
    for trans in transforms:
        target.insert(at_points(trans.trans(point) for point in points))
    return True


def at_points(points: Iterable[kdb.Point]) -> kdb.Region:
    """A tiny box around each point."""
    import klayout.db as kdb

    region = kdb.Region()
    for point in points:
        region.insert(kdb.Box(point.x - 1, point.y - 1, point.x + 1, point.y + 1))
    return region


def at_texts(texts: kdb.Texts) -> kdb.Region:
    """A tiny box around each text's anchor."""
    import klayout.db as kdb

    return at_points(kdb.Point(text.x, text.y) for text in texts.each())


def touching(boxes: list[kdb.Box]) -> list[list[int]]:
    """For each box, the indexes of the others that touch it."""
    found: list[list[int]] = [[] for _ in boxes]
    order = sorted(range(len(boxes)), key=lambda i: boxes[i].left)
    for position, i in enumerate(order):
        for j in order[position + 1 :]:
            if boxes[j].left > boxes[i].right:
                break
            if boxes[i].touches(boxes[j]):
                found[i].append(j)
                found[j].append(i)
    return found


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
