"""Top-down refinement of one variant assignment across flexible boundaries (#9985).

The Phase 1 free-space placer and its slide compaction, over the rectangles
each placed footprint occupies. A fixed footprint is one rectangle, so a case
without a flexible group refines exactly as before. A flexible group is a
rigid pattern, the oriented leaves of the rectangle it takes: the placer
anchors one leaf in a corner of a free rectangle and accepts the site only
when every leaf lies inside the frame and clear of everything already held.
A pattern may therefore settle into the notch a neighbour leaves open -- the
two interlock -- while the free-space bookkeeping still reserves each leaf.

The declared routing space is kept here too (#10004). A reserved corridor
is off limits, though a footprint may touch it. A channel between two
footprints widens the space each keeps from the other. A pin whose port
declares access sides makes its rectangle a pattern with the window that
pin needs open: inside the core and covered by no other rectangle, while no
later footprint may cover a window already placed.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, product

from macro_packing_case import Case, Footprint
from macro_packing_refine_access import (
    PinWindows,
    edge_sites,
    open_groups,
    pin_windows,
    preserve,
    slide_stops,
)
from macro_packing_refine_access import (
    stops as _stops,
)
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


@dataclass
class Held:
    """What is placed so far, for the routing-space rules (#10004): every
    footprint's rectangles, and its pins' alternative windows, in top
    coordinates."""

    cells: dict[str, list[Rect]] = field(default_factory=dict)
    windows: dict[str, PinWindows] = field(default_factory=dict)

    def add(self, case: Case, row: Placement) -> None:
        fp = case.footprints[row.id]
        self.cells[row.id] = [rect for _, rect in fp.occupied(row)]
        self.windows[row.id] = pin_windows(fp, row, case.routing.access)

    def reachable(self, case: Case) -> PinWindows:
        return [
            group
            for owner, groups in self.windows.items()
            for group in open_groups(
                groups, owner, self.cells, case.core, case.regions.values()
            )
        ]


def _widened(rect: Rect, clearance: int, gap: int) -> Rect:
    """A placed rectangle as a channel's partner must see it: a footprint
    keeping ``clearance`` from it on any side while still owning its own
    right and top ``gap`` stays clear of exactly this."""
    reach = max(clearance, gap)
    return Rect(
        rect.x0 - (reach - gap),
        rect.y0 - (reach - gap),
        rect.x1 + reach,
        rect.y1 + reach,
    )


def _joins(case: Case, name: str, held: Held) -> list[tuple[str, int]]:
    """``(footprint, clearance)`` for each placed footprint a channel joins
    to ``name``."""
    out = []
    for channel in case.routing.channels:
        if name in channel.between:
            other = next(b for b in channel.between if b != name)
            if other in held.cells:
                out.append((other, channel.clearance))
    return out


def _lawful(
    case: Case,
    name: str,
    joins: list[tuple[str, int]],
    cells: list[Rect],
    windows: PinWindows,
    held: Held,
    reachable: PinWindows,
) -> bool:
    """Check the actual cells and the alternative windows independently."""
    if any(
        gap(a, b) < clearance
        for other, clearance in joins
        for a in cells
        for b in held.cells[other]
    ):
        return False
    if any(_overlaps(a, r) for a in cells for r in case.routing.corridors.values()):
        return False
    mine = open_groups(windows, name, held.cells, case.core, case.regions.values())
    return all(mine) and preserve(reachable, cells)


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


def _snug(
    name: str, fp: Footprint, cell: Rect, spaces: list[Rect], gap: int, rule: int
) -> Placement | None:
    """Phase 1's site for one rectangle: the lower-left corner of the
    best-ranked free rectangle that holds it; ``None`` when none does."""
    fit = _choose(spaces, cell.x1 - cell.x0 + gap, cell.y1 - cell.y0 + gap, rule)
    if fit is None:
        return None
    return Placement(name, fit.x0 - cell.x0, fit.y0 - cell.y0, fp.width, fp.height)


def _anchored(
    spaces: list[Rect],
    cells: list[Rect],
    windows: list[Rect],
    rule: int,
) -> Iterable[tuple[int, int]]:
    """Translations putting an edge of a rectangle, or of one of its windows,
    on an edge of a free rectangle; free rectangles come best-ranked first.

    Each coordinate is chosen for itself, so a rectangle may sit in a corner
    of the free space while its window sets the other coordinate.
    """
    box = (
        max(r.x1 for r in [*cells, *windows]) - min(r.x0 for r in [*cells, *windows]),
        max(r.y1 for r in [*cells, *windows]) - min(r.y0 for r in [*cells, *windows]),
    )
    key = partial(_rank, width=box[0], height=box[1], rule=rule)
    for space in sorted(spaces, key=key):
        xs = [space.x0 - r.x0 for r in cells] + [space.x1 - r.x1 for r in cells]
        ys = [space.y0 - r.y0 for r in cells] + [space.y1 - r.y1 for r in cells]
        xs += [space.x0 - w.x0 for w in windows] + [space.x1 - w.x1 for w in windows]
        ys += [space.y0 - w.y0 for w in windows] + [space.y1 - w.y1 for w in windows]
        yield from ((x, y) for y in ys for x in xs)


def _routing_sites(
    case: Case,
    pattern: list[Rect],
    cells: list[Rect],
    windows: list[Rect],
    obstacles: list[Rect],
    reachable: PinWindows,
    held: Held,
    bin: Rect,
) -> Iterable[tuple[int, int]]:
    """Fallback site hints at the boundaries of the actual routing rules."""
    occupied = [r for rects in held.cells.values() for r in rects]
    pairs = chain(
        product(pattern, obstacles),
        product(cells, case.routing.corridors.values()),
        product(cells, (w for group in reachable for w in group)),
        product(windows, [*occupied, *case.regions.values()]),
    )
    bounds = ((p, bin) for p in pattern)
    if case.core is not None:
        bounds = chain(bounds, ((w, case.core) for w in windows))
    return edge_sites(pairs, bounds)


def nest(
    case: Case,
    name: str,
    spaces: list[Rect],
    used: list[Rect],
    bin: Rect,
    rule: int,
    held: Held,
) -> Placement | None:
    """A legal site for ``name``: the best-ranked free rectangle admitting its
    rectangles; ``None`` when none does.

    One rectangle takes the lower-left corner of the best free rectangle that
    holds it, as in Phase 1. A pattern anchors one leaf in a corner of a free
    rectangle and is accepted only when every leaf is inside the frame and
    clear of everything held, so it may interlock with a neighbour. A
    channel's partner is held at the channel's clearance, and each pin must
    have at least one reachable access window.
    """
    fp = case.footprints[name]
    cells = _cells(fp)
    gap = case.clearance
    if len(cells) == 1 and not case.routing:
        return _snug(name, fp, cells[0], spaces, gap, rule)
    joins = _joins(case, name, held)
    home = Placement(name, 0, 0, fp.width, fp.height)
    groups = pin_windows(fp, home, case.routing.access)
    windows = [w for group in groups for w in group]
    reachable = held.reachable(case)
    offered, widened = spaces, []
    for other, clearance in joins:
        for rect in held.cells[other]:
            taken = _widened(rect, clearance, gap)
            widened.append(taken)
            offered = _reserve(offered, taken)
    pattern = [_padded(cell, gap) for cell in cells]
    obstacles = [*used, *widened]

    def stands(at: tuple[int, int]) -> bool:
        if not _clear(pattern, at, obstacles, bin):
            return False
        x, y = at
        return _lawful(
            case,
            name,
            joins,
            [cell.moved(x, y) for cell in cells],
            [tuple(w.moved(x, y) for w in group) for group in groups],
            held,
            reachable,
        )

    # Window edges supply candidate sites, but only actual occupied
    # cells and keepouts reserve free space. Try more sites if hints fail.
    hinted = offered
    for group in reachable:
        for window in group:
            hinted = _reserve(hinted, window)
    sites = chain(
        _sites(hinted, [*pattern, *windows], rule),
        _anchored(hinted, pattern, windows, rule) if windows else (),
        _sites(offered, [*pattern, *windows], rule) if hinted is not offered else (),
        _anchored(offered, pattern, windows, rule)
        if windows and hinted is not offered
        else (),
    )
    if case.routing:
        sites = chain(
            sites,
            _routing_sites(
                case, pattern, cells, windows, obstacles, reachable, held, bin
            ),
        )
    site = next((at for at in sites if stands(at)), None)
    return None if site is None else Placement(name, *site, fp.width, fp.height)


def hold(
    spaces: list[Rect],
    used: list[Rect],
    fp: Footprint,
    row: Placement,
    gap: int,
) -> list[Rect]:
    """Reserve what a placed footprint covers, each leaf with its own gap."""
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
    kept_out = [_padded(region, gap) for region in case.regions.values()]
    for taken in kept_out:
        used.append(taken)
        spaces = _reserve(spaces, taken)
    for corridor in case.routing.corridors.values():
        spaces = _reserve(spaces, corridor)
    held = Held()
    rows = anchors.copy()
    for row in anchors:
        spaces = hold(spaces, used, case.footprints[row.id], row, gap)
        if case.routing:
            held.add(case, row)
    for name in order:
        row = nest(case, name, spaces, used, bin, rule, held)
        if row is None:
            return None
        rows.append(row)
        spaces = hold(spaces, used, case.footprints[name], row, gap)
        if case.routing:
            held.add(case, row)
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


def _need_of(case: Case, name: str):
    """The clearance ``name`` owes another footprint: the case's, or the
    wider channel between them when one is declared."""
    if not case.routing.channels:
        return lambda other: case.clearance
    return lambda other: max(case.clearance, case.routing.clearance(name, other) or 0)


def _windows_of(case: Case, rows: list[Placement], axes) -> dict[str, PinWindows]:
    return {
        p.id: [
            tuple(axes(w) for w in group)
            for group in pin_windows(case.footprints[p.id], p, case.routing.access)
        ]
        for p in rows
    }


def slide(case: Case, rows: list[Placement], vertical: bool) -> list[Placement]:
    """Slide along one axis up to the nearest blocking edge, preserving clearance.

    Only rectangles on the approach side with overlapping clearance bands can
    stop a block. Fixed obstacles may lie on either side. A flexible group
    slides as one pattern: the first of its leaves to meet an edge stops them
    all, so an interlocked neighbour keeps its clearance. A channel's partner
    stops a block at the channel's clearance, a corridor at its edge, and the
    open alternatives for each pin determine how far a footprint can go
    while preserving access.
    """

    def axes(r: Rect) -> Rect:
        return Rect(r.y0, r.x0, r.y1, r.x1) if vertical else r

    gap = case.clearance
    boxes = {
        p.id: [axes(rect) for _, rect in case.footprints[p.id].occupied(p)]
        for p in rows
    }
    windows = _windows_of(case, rows, axes)
    origin = (
        axes(case.core).x0
        if case.core
        else min(r.x0 for cells in boxes.values() for r in cells)
    )
    regions = [axes(r) for r in case.regions.values()]
    corridors = [axes(r) for r in case.routing.corridors.values()]
    shifts: dict[str, int] = {}
    for name in sorted(boxes, key=lambda i: (min(r.x0 for r in boxes[i]), i)):
        if name in case.fixed:
            continue
        cells = boxes[name]
        # A protruding leaf can also be blocked by a group still to slide.
        others = [(other, r) for other in boxes if other != name for r in boxes[other]]
        need = _need_of(case, name)
        stops = _stops(cells, [(gap, r) for r in regions])
        stops = chain(stops, _stops(cells, [(need(other), r) for other, r in others]))
        boundary = origin - min(r.x0 for r in cells)
        if case.routing:
            core = axes(case.core) if case.core else None
            stops = chain(
                stops,
                _stops(cells, [(0, r) for r in corridors]),
                slide_stops(name, boxes, windows, core, regions, boundary),
            )
        shifts[name] = max([boundary, *stops])
        boxes[name] = [r.moved(shifts[name], 0) for r in cells]
        windows[name] = [
            tuple(w.moved(shifts[name], 0) for w in group) for group in windows[name]
        ]
    return [
        replace(
            p,
            x=p.x if vertical else p.x + shifts.get(p.id, 0),
            y=p.y + shifts.get(p.id, 0) if vertical else p.y,
        )
        for p in rows
    ]
