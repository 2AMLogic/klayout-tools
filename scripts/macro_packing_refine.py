"""Top-down refinement of one variant assignment across flexible boundaries (#9985).

The Phase 1 free-space placer and its slide compaction, over the rectangles
each placed footprint occupies. A fixed footprint is one rectangle, so a case
without a flexible group refines exactly as before. A flexible group is a
rigid pattern, the oriented leaves of the rectangle it takes: the placer
anchors one leaf in a corner of a free rectangle and accepts the site only
when every leaf lies inside the frame and clear of everything already held.
A pattern may therefore settle into the notch a neighbour leaves open -- the
two interlock -- while the free-space bookkeeping still reserves each leaf.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from functools import partial

from macro_packing_case import Case, Footprint
from verify_macro_packing import Placement, Rect, gap


def _contains(outer: Rect, inner: Rect) -> bool:
    return (
        outer.x0 <= inner.x0
        and outer.y0 <= inner.y0
        and outer.x1 >= inner.x1
        and outer.y1 >= inner.y1
    )


def _split(free: Rect, used: Rect) -> Iterable[Rect]:
    if gap(free, used) >= 0:
        yield free
        return
    if free.x0 < used.x0:
        yield Rect(free.x0, free.y0, used.x0, free.y1)
    if used.x1 < free.x1:
        yield Rect(used.x1, free.y0, free.x1, free.y1)
    if free.y0 < used.y0:
        yield Rect(free.x0, free.y0, free.x1, used.y0)
    if used.y1 < free.y1:
        yield Rect(free.x0, used.y1, free.x1, free.y1)


def _reserve(spaces: list[Rect], used: Rect) -> list[Rect]:
    pieces = dict.fromkeys(piece for space in spaces for piece in _split(space, used))
    return [
        r
        for r in pieces
        if not any(r is not other and _contains(other, r) for other in pieces)
    ]


def _padded(rect: Rect, gap: int) -> Rect:
    # Each object owns its right/top gap. Padding the bin on those sides
    # allows a footprint to touch the outline while preserving inter-object
    # gaps, and lets a legal pair be one whose padded rectangles do not
    # overlap.
    return Rect(rect.x0, rect.y0, rect.x1 + gap, rect.y1 + gap)


def _rank(space: Rect, width: int, height: int, rule: int) -> tuple[int, ...]:
    dx, dy = space.x1 - space.x0 - width, space.y1 - space.y0 - height
    if rule == 0:
        return space.y0, space.x0
    if rule == 1:
        return space.x0, space.y0
    return min(dx, dy), max(dx, dy), space.y0, space.x0


def _choose(spaces: list[Rect], width: int, height: int, rule: int) -> Rect | None:
    fits = (r for r in spaces if r.x1 - r.x0 >= width and r.y1 - r.y0 >= height)
    return min(
        fits, key=partial(_rank, width=width, height=height, rule=rule), default=None
    )


def _cells(fp: Footprint) -> list[Rect]:
    """The rectangles a footprint covers, relative to its own lower left."""
    return [
        rect for _, rect in fp.occupied(Placement(fp.id, 0, 0, fp.width, fp.height))
    ]


def _overlaps(a: Rect, b: Rect) -> bool:
    """Whether two padded rectangles share area; touching edges are clear."""
    return a.x0 < b.x1 and b.x0 < a.x1 and a.y0 < b.y1 and b.y0 < a.y1


def _sites(
    spaces: list[Rect], padded: list[Rect], rule: int
) -> Iterable[tuple[int, int]]:
    """Translations putting one leaf of a pattern into a corner of a free
    rectangle; free rectangles come best-ranked first."""
    box = (
        max(r.x1 for r in padded) - min(r.x0 for r in padded),
        max(r.y1 for r in padded) - min(r.y0 for r in padded),
    )
    seen: set[tuple[int, int]] = set()
    key = partial(_rank, width=box[0], height=box[1], rule=rule)
    for space in sorted(spaces, key=key):
        for cell in padded:
            if (
                space.x1 - space.x0 < cell.x1 - cell.x0
                or space.y1 - space.y0 < cell.y1 - cell.y0
            ):
                continue
            for corner in (
                (space.x0 - cell.x0, space.y0 - cell.y0),
                (space.x1 - cell.x1, space.y0 - cell.y0),
                (space.x0 - cell.x0, space.y1 - cell.y1),
                (space.x1 - cell.x1, space.y1 - cell.y1),
            ):
                if corner not in seen:
                    seen.add(corner)
                    yield corner


def _clear(
    padded: list[Rect], at: tuple[int, int], used: list[Rect], bin: Rect
) -> bool:
    """Whether a pattern at ``at`` lies inside the padded frame ``bin`` and
    off every padded rectangle already held."""
    x, y = at
    return all(
        bin.x0 <= r.x0
        and bin.y0 <= r.y0
        and r.x1 <= bin.x1
        and r.y1 <= bin.y1
        and not any(_overlaps(r, b) for b in used)
        for r in (c.moved(x, y) for c in padded)
    )


def nest(
    case: Case, name: str, spaces: list[Rect], used: list[Rect], bin: Rect, rule: int
) -> Placement | None:
    """A legal site for ``name``: the best-ranked free rectangle admitting its
    rectangles; ``None`` when none does.

    One rectangle takes the lower-left corner of the best free rectangle that
    holds it, as in Phase 1. A pattern anchors one leaf in a corner of a free
    rectangle and is accepted only when every leaf is inside the frame and
    clear of everything held, so it may interlock with a neighbour.
    """
    fp = case.footprints[name]
    cells = _cells(fp)
    gap = case.clearance
    if len(cells) == 1:
        cell = cells[0]
        fit = _choose(spaces, cell.x1 - cell.x0 + gap, cell.y1 - cell.y0 + gap, rule)
        if fit is None:
            return None
        return Placement(name, fit.x0 - cell.x0, fit.y0 - cell.y0, fp.width, fp.height)
    padded = [_padded(cell, gap) for cell in cells]
    site = next(
        (at for at in _sites(spaces, padded, rule) if _clear(padded, at, used, bin)),
        None,
    )
    return None if site is None else Placement(name, *site, fp.width, fp.height)


def hold(
    spaces: list[Rect], used: list[Rect], fp: Footprint, row: Placement, gap: int
) -> list[Rect]:
    """Reserve what a placed footprint covers: every leaf keeps its own gap."""
    for _, rect in fp.occupied(row):
        taken = _padded(rect, gap)
        used.append(taken)
        spaces = _reserve(spaces, taken)
    return spaces


def maxrects(
    case: Case, frame: Rect, anchors: list[Placement], order: list[str], rule: int
) -> list[Placement] | None:
    """Place ``order`` into the free space that ``frame``, the keepouts and
    ``anchors`` leave; ``None`` when a footprint does not fit."""
    gap = case.clearance
    bin = Rect(frame.x0, frame.y0, frame.x1 + gap, frame.y1 + gap)
    spaces = [bin]
    used: list[Rect] = []
    for region in case.regions.values():
        taken = _padded(region, gap)
        used.append(taken)
        spaces = _reserve(spaces, taken)
    rows = anchors.copy()
    for row in anchors:
        spaces = hold(spaces, used, case.footprints[row.id], row, gap)
    for name in order:
        row = nest(case, name, spaces, used, bin, rule)
        if row is None:
            return None
        rows.append(row)
        spaces = hold(spaces, used, case.footprints[name], row, gap)
    return rows


def enclosure(case: Case, rows: list[Placement]) -> Rect:
    """The tight box of what ``rows`` cover: a flexible group by its leaves."""
    rects = [rect for row in rows for _, rect in case.footprints[row.id].occupied(row)]
    return Rect(
        min(r.x0 for r in rects),
        min(r.y0 for r in rects),
        max(r.x1 for r in rects),
        max(r.y1 for r in rects),
    )


def slide(case: Case, rows: list[Placement], vertical: bool) -> list[Placement]:
    """Slide along one axis up to the nearest blocking edge, preserving clearance.

    Only rectangles on the approach side with overlapping clearance bands can
    stop a block. Fixed obstacles may lie on either side. A flexible group
    slides as one pattern: the first of its leaves to meet an edge stops them
    all, so an interlocked neighbour keeps its clearance.
    """

    def axes(r: Rect) -> Rect:
        return Rect(r.y0, r.x0, r.y1, r.x1) if vertical else r

    gap = case.clearance
    boxes = {
        p.id: [axes(rect) for _, rect in case.footprints[p.id].occupied(p)]
        for p in rows
    }
    origin = (
        axes(case.core).x0
        if case.core
        else min(r.x0 for cells in boxes.values() for r in cells)
    )
    regions = [axes(r) for r in case.regions.values()]
    shifts: dict[str, int] = {}
    for name in sorted(boxes, key=lambda i: (min(r.x0 for r in boxes[i]), i)):
        if name in case.fixed:
            continue
        cells = boxes[name]
        # A protruding leaf can also be blocked by a group still to slide.
        obstacles = [
            *regions,
            *(r for other in boxes if other != name for r in boxes[other]),
        ]
        stops = (
            b.x1 + gap - r.x0
            for r in cells
            for b in obstacles
            if b.x1 + gap <= r.x0 and max(r.y0 - b.y1, b.y0 - r.y1) < gap
        )
        boundary = origin - min(r.x0 for r in cells)
        shifts[name] = max(boundary, max(stops, default=boundary))
        boxes[name] = [r.moved(shifts[name], 0) for r in cells]
    return [
        replace(
            p,
            x=p.x if vertical else p.x + shifts.get(p.id, 0),
            y=p.y + shifts.get(p.id, 0) if vertical else p.y,
        )
        for p in rows
    ]
