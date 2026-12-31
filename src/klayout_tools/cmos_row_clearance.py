"""Clearance to static row geometry on M1, M2 and their common cut."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

from .cmos_row_rules import LayerRules, ResolvedRules

Box = tuple[int, int, int, int]


def inside_box(rect: Box, bounds: Box) -> bool:
    """Whether ``rect`` lies within ``bounds``, edges included."""
    return (
        bounds[0] <= rect[0]
        and bounds[1] <= rect[1]
        and rect[2] <= bounds[2]
        and rect[3] <= bounds[3]
    )


def square_box(x: int, y: int, side: int) -> Box:
    """The square of ``side`` centred on a point."""
    half = side // 2
    return (x - half, y - half, x - half + side, y - half + side)


def strip_box(a: int, b: int, fixed: int, side: int, horizontal: bool) -> Box:
    """The wire rectangle between coordinates ``a`` and ``b`` at ``fixed``."""
    half = side // 2
    if horizontal:
        return (a - half, fixed - half, b + side - half, fixed + side - half)
    return (fixed - half, a - half, fixed + side - half, b + side - half)


@dataclass(frozen=True)
class Obstacle:
    role: str
    box: Box
    net: str | None


def _horizontal_spans(boxes: Sequence[Box]) -> Iterator[Box]:
    """Slice the union at its Y boundaries and yield maximal X spans per slice."""
    boundaries = sorted({y for _, bottom, _, top in boxes for y in (bottom, top)})
    for bottom, top in pairwise(boundaries):
        spans = sorted(
            (x0, x1) for x0, y0, x1, y1 in boxes if y0 <= bottom and top <= y1
        )
        if not spans:
            continue
        left, right = spans[0]
        for start, end in spans[1:]:
            if start > right:
                yield left, bottom, right, top
                left, right = start, end
            else:
                right = max(right, end)
        yield left, bottom, right, top


def _wide_metal(boxes: Sequence[Box], threshold: int) -> list[Box]:
    """Parts of the union covered by a rectangle wider and taller than threshold.

    Erode each horizontal span at its right edge, then sweep the surviving
    spans vertically (swap axes). A vertical span that survives the height
    test supports a wide rectangle: restore its original right edge. On
    integer box boundaries the strict tests need only the floor of the
    physical threshold. Seams, overlaps and holes need no special handling.
    """
    eroded = [
        (bottom, left, top, right - threshold)
        for left, bottom, right, top in _horizontal_spans(boxes)
        if right - left > threshold
    ]
    return [
        (left, bottom, right + threshold, top)
        for bottom, left, top, right in _horizontal_spans(eroded)
        if top - bottom > threshold
    ]


def _separated(rect: Box, obstacle: Box, gap: int) -> bool:
    """Required edge-to-edge clearance on at least one axis (square corners)."""
    x0, y0, x1, y1 = rect
    left, bottom, right, top = obstacle
    return (
        x1 + gap <= left or right + gap <= x0 or y1 + gap <= bottom or top + gap <= y0
    )


def union_area(boxes: Sequence[Box]) -> int:
    """Area of the union of boxes, in square DBU."""
    return sum(
        (right - left) * (top - bottom)
        for left, bottom, right, top in _horizontal_spans(boxes)
    )


def _crosses(rect: Box, lo: tuple[int, int], hi: tuple[int, int]) -> bool:
    """Whether the open rectangle between two points meets ``rect`` inside."""
    return lo[0] < rect[2] and rect[0] < hi[0] and lo[1] < rect[3] and rect[1] < hi[1]


def _transposed(box: Box) -> Box:
    """``box`` with its X and Y axes exchanged."""
    return (box[1], box[0], box[3], box[2])


def facing_gaps(boxes: Sequence[Box], gap: int) -> list[tuple[Box, Box]]:
    """Pairs of the union's slices that face each other closer than ``gap``.

    Two slices face when a space check reports them: nearer than ``gap`` in
    the Euclidean measure, with nothing of the union between the edges that
    look at each other. Each sweep takes the pairs side by side across its
    X axis, corner to corner included; the other sweep covers the stacked
    ones, so a notch inside one shape and a gap between two shapes both
    appear.
    """
    found: list[tuple[Box, Box]] = []
    for swap in (False, True):
        shaped = [_transposed(b) for b in boxes] if swap else list(boxes)
        slices = list(_horizontal_spans(shaped))
        for i, a in enumerate(slices):
            for b in slices[i + 1 :]:
                left, right = (a, b) if a[2] <= b[2] else (b, a)
                across = right[0] - left[2]
                overlap = min(left[3], right[3]) - max(left[1], right[1])
                if across < 0 or across == 0 and overlap != 0:
                    continue
                if across**2 + max(-overlap, 0) ** 2 >= gap**2:
                    continue
                low, high = (
                    (min(left[3], right[3]), max(left[1], right[1]))
                    if overlap < 0
                    else (max(left[1], right[1]), min(left[3], right[3]))
                )
                if any(_crosses(s, (left[2], low), (right[0], high)) for s in slices):
                    continue
                found.append(
                    (_transposed(left), _transposed(right)) if swap else (left, right)
                )
    return found


def merged_defect(boxes: Sequence[Box], width: int, hole_area: int) -> str | None:
    """A neck narrower than ``width`` or a void under ``hole_area`` in the
    union of ``boxes``, measured as DRC does; None where there is neither.

    Boxes that are each wide enough can overlap at a corner in a narrow neck,
    or close a small hole between them.
    """
    import klayout.db as kdb

    region = kdb.Region()
    for box in boxes:
        region.insert(kdb.Box(*box))
    region.merge()
    for pair in region.width_check(width).each():
        at = pair.bbox()
        where = [at.left, at.bottom, at.right, at.top]
        return f"a neck under the {width} DBU minimum width at {where}"
    for hole in region.holes().each():
        if hole.area() < hole_area:
            at = hole.bbox()
            where = [at.left, at.bottom, at.right, at.top]
            return (
                f"a hole of {hole.area()} square DBU at {where}, under the "
                f"{hole_area} minimum area"
            )
    return None


@dataclass
class _Metal:
    rules: LayerRules
    boxes: list[Box]
    wide: list[Box]

    def clears(self, rect: Box, width: int) -> bool:
        gap = self.rules.gap(width)
        return all(_separated(rect, b, gap) for b in self.boxes) and all(
            _separated(rect, b, self.rules.wide_space) for b in self.wide
        )


class RowClearance:
    """Blocking metal is a physical union; cut identity matters for exact reuse."""

    def __init__(
        self, rules: ResolvedRules, obstacles: Sequence[Obstacle], net: str | None
    ) -> None:
        self.metals: dict[str, _Metal] = {}
        for role, layer in rules.layers.items():
            boxes = [
                o.box
                for o in obstacles
                if o.role == role and (net is None or o.net != net)
            ]
            self.metals[role] = _Metal(
                layer, boxes, _wide_metal(boxes, int(layer.wide_threshold))
            )
        self._cuts = [o for o in obstacles if o.role == "via"]
        self._net = net
        self._cut_space = rules.via_space

    def cut_clear(self, rect: Box) -> bool:
        return all(
            (self._net is not None and cut.net == self._net and cut.box == rect)
            or _separated(rect, cut.box, self._cut_space)
            for cut in self._cuts
        )
