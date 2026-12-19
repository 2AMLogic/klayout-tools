"""First-fit column placement on the composed GDS database grid (#8880)."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from math import ceil, floor, inf, nextafter


@dataclass(frozen=True)
class _Span:
    """One axis of an oriented footprint, in decimal micrometres."""

    lower: Fraction
    upper: Fraction

    @classmethod
    def from_bbox(cls, bbox: dict[str, float], axis: str) -> _Span:
        return cls(Fraction(str(bbox[axis + "0"])), Fraction(str(bbox[axis + "1"])))

    def place(self, start: int, dbu: Fraction) -> tuple[float, int]:
        """Return the replayable offset in µm and the enclosing end in grid units."""
        translation = (start - floor(self.lower / dbu)) * dbu
        offset = float(translation)
        # An unusual DBU (e.g. 1/3000 µm) can require more decimal digits
        # than a JSON float carries. Round toward the free side so replay
        # stays inside the reserved start. The writer rounds to the same DBU.
        if Fraction(str(offset)) < translation:
            offset = nextafter(offset, inf)
        return offset, ceil((self.upper + Fraction(str(offset))) / dbu)


def compute_compact_placement(
    order: list[str],
    bboxes_um: dict[str, dict[str, float]],
    spacing_um: float,
    dbu_um: float,
) -> tuple[dict[str, dict[str, float]], float]:
    """Return block offsets and the grid-rounded gap between footprints in µm.

    Each block takes the first column with vertical room up to the tallest
    footprint. Column widths follow their widest block. Place translations
    on the output grid and reserve space through the emitted decimal edge.
    """
    dbu = Fraction(str(dbu_um))
    gap = ceil(Fraction(str(spacing_um)) / dbu)
    y_spans = {k: _Span.from_bbox(bboxes_um[k], "y") for k in order}
    at_bottom = {k: span.place(0, dbu) for k, span in y_spans.items()}
    column_height = max(top for _, top in at_bottom.values())
    columns: list[list[str]] = []
    cursors: list[int] = []
    offsets = {}
    for name in order:
        span = y_spans[name]
        last_start = column_height - ceil((span.upper - span.lower) / dbu)
        for index in range(len(columns)):
            if cursors[index] > last_start:
                continue
            dy, top = span.place(cursors[index], dbu)
            if top <= column_height:
                break
        else:
            index = len(columns)
            columns.append([])
            cursors.append(0)
            dy, top = at_bottom[name]
        columns[index].append(name)
        cursors[index] = top + gap
        offsets[name] = {"x": 0.0, "y": dy}

    column_x = 0
    for column in columns:
        right = column_x
        for name in column:
            dx, end = _Span.from_bbox(bboxes_um[name], "x").place(column_x, dbu)
            offsets[name]["x"] = dx
            right = max(right, end)
        column_x = right + gap
    return offsets, float(gap * dbu)
