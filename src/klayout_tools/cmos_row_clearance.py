"""Clearance to static row geometry on M1, M2 and their common cut."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import pairwise

from .cmos_row_rules import LayerRules, ResolvedRules

Box = tuple[int, int, int, int]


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
