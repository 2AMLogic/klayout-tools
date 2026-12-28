"""Pin access alternatives for placement and compaction.

Each pin has a group of windows, any one of which may provide access.
Only occupied rectangles, reserved regions and an actual core can close
an access window. Corridors, clearance bands and other windows are open.
"""

from __future__ import annotations

from collections.abc import Iterable
from itertools import product

from macro_packing_case import Footprint
from macro_packing_routing import overlaps, window_open
from verify_macro_packing import Placement, Rect

PinWindows = list[tuple[Rect, ...]]


def pin_windows(fp: Footprint, row: Placement, depth: int | None) -> PinWindows:
    if depth is None:
        return []
    return [windows for _, _, windows in fp.pin_access(row, depth)]


def open_groups(
    groups: PinWindows,
    owner: str,
    boxes: dict[str, list[Rect]],
    core: Rect | None,
    regions: Iterable[Rect],
) -> PinWindows:
    """The currently reachable alternatives, retaining one group per pin."""
    if not groups:
        return []
    occupied = [(name, None, rect) for name, cells in boxes.items() for rect in cells]
    return [
        tuple(w for w in windows if window_open(w, owner, occupied, core, regions))
        for windows in groups
    ]


def preserve(groups: PinWindows, cells: list[Rect]) -> bool:
    """Adding the cells must leave at least one reachable side of every pin."""
    return all(
        any(not any(overlaps(w, r) for r in cells) for w in windows)
        for windows in groups
    )


def stops(cells: list[Rect], obstacles: list[tuple[int, Rect]]) -> Iterable[int]:
    """Shifts at which a rectangle meets an obstacle to its left, each
    obstacle keeping its own clearance; a window meets at clearance 0."""
    return (
        b.x1 + need - r.x0
        for r in cells
        for need, b in obstacles
        if b.x1 + need <= r.x0 and max(r.y0 - b.y1, b.y0 - r.y1) < need
    )


def slide_stops(
    name: str,
    boxes: dict[str, list[Rect]],
    windows: dict[str, PinWindows],
    core: Rect | None,
    regions: list[Rect],
    boundary: int,
) -> Iterable[int]:
    """For each pin, use the side allowing the longest legal slide.

    A currently reachable side remains open along the entire shift. A pin
    can keep another side when the moving footprint would cover one of its
    alternatives, and pin windows may cross corridors and each other.
    """
    bare = [(0, r) for other, cells in boxes.items() if other != name for r in cells]
    bare.extend((0, r) for r in regions)
    for owner, groups in windows.items():
        reachable = open_groups(groups, owner, boxes, core, regions)
        for choices in reachable:
            yield min(
                (
                    _own_stop(w, core, boundary, bare)
                    if owner == name
                    else max([boundary, *stops(boxes[name], [(0, w)])])
                    for w in choices
                ),
                default=0,
            )


def _own_stop(
    window: Rect, core: Rect | None, boundary: int, obstacles: list[tuple[int, Rect]]
) -> int:
    edge = core.x0 - window.x0 if core is not None else boundary
    return max([edge, *stops([window], obstacles)])


def edge_sites(
    pairs: Iterable[tuple[Rect, Rect]],
    bounds: Iterable[tuple[Rect, Rect]],
) -> Iterable[tuple[int, int]]:
    """Try translations at actual collision and containment boundaries.

    The rectangular free-space hints can hide sites where a cell touches
    a corridor or one of several windows. Every change in an overlap or
    containment predicate occurs at one of these edge alignments.
    """
    xs, ys = set(), set()
    for moving, obstacle in pairs:
        xs.update((obstacle.x1 - moving.x0, obstacle.x0 - moving.x1))
        ys.update((obstacle.y1 - moving.y0, obstacle.y0 - moving.y1))
    for moving, frame in bounds:
        xs.update((frame.x0 - moving.x0, frame.x1 - moving.x1))
        ys.update((frame.y0 - moving.y0, frame.y1 - moving.y1))
    for y, x in product(sorted(ys), sorted(xs)):
        yield x, y
