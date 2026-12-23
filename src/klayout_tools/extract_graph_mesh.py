"""Mesh lines for one conductor polygon of the resistance graph (issue #10682).

:func:`klayout_tools.extract_resistance_graph.build_resistance_graph` needs a
cut line at every port and landing edge. Those lines alone leave the metal
around a small contact in one or two large pieces, which overstates the
resistance where current spreads out of the contact into a wide shape.
:func:`port_mesh_lines` grades the mesh there: the first piece next to a
contact is as wide as the contact (half that for one attached along a single
side), and each further one is twice the last.
A contact therefore costs a number of lines that grows with the logarithm of
the shape's size.

Current only spreads where the metal is wider than the contact, so a port that
crosses its whole conductor adds no line and a strip between full-width ports
keeps its mesh.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from .resistor_mesh import decomposition_grid

if TYPE_CHECKING:
    import klayout.db as kdb

#: Grading may add this many mesh cells to a net, divided by its terminal
#: count: the pair matrix takes one solve per terminal, so the division keeps
#: the added solve time about constant.
SPREAD_CELLS = 8192

#: Piece sizes to try, as multiples of the graded size, until one fits.
_SPREAD_SCALES = (1, 2, 4)


def spread_budget(terminals: int) -> int:
    """The mesh cells grading may add to a net with ``terminals`` terminals.
    Fewer than two have no pair to solve, so they get none."""
    return SPREAD_CELLS // terminals if terminals > 1 else 0


class _Axis:
    """One axis of a polygon's mesh: its required lines, the piece size
    wanted at each contact edge, and the spans (start to end) no added line
    may cut."""

    def __init__(self, lines: list[int]) -> None:
        self.lines = lines
        self.sizes: dict[int, int] = {}
        self.whole: dict[int, int] = {}

    def add_contact(self, lo: int, hi: int, size: int) -> None:
        for edge in (lo, hi):
            self.sizes[edge] = min(size, self.sizes.get(edge, size))

    def add_whole(self, lo: int, hi: int) -> None:
        self.whole[lo] = max(hi, self.whole.get(lo, hi))

    def graded(self, scale: int, reach: int) -> list[int]:
        """The required lines plus the graded ones. The wanted size grows by
        the distance from the contact; past ``reach`` nothing is added."""
        sizes = [self.sizes.get(line, reach + 1) for line in self.lines]
        gaps = [b - a for a, b in zip(self.lines, self.lines[1:], strict=False)]
        for i, gap in enumerate(gaps):
            sizes[i + 1] = min(sizes[i + 1], sizes[i] + gap)
        for i in range(len(gaps) - 1, -1, -1):
            sizes[i] = min(sizes[i], sizes[i + 1] + gaps[i])
        out = set(self.lines)
        whole_to = self.lines[0]
        for i in range(len(gaps)):
            lo, hi = self.lines[i], self.lines[i + 1]
            whole_to = max(whole_to, self.whole.get(lo, lo))
            if hi > whole_to:
                out.update(
                    _graded_gap((lo, hi), (sizes[i], sizes[i + 1]), scale, reach)
                )
        return sorted(out)


def _graded_gap(
    gap: tuple[int, int], sizes: tuple[int, int], scale: int, reach: int
) -> list[int]:
    """Lines between two required lines, working inwards from the end that
    wants the smaller piece (from both when they agree)."""
    (lo, hi), (size_lo, size_hi) = gap, sizes
    out: list[int] = []
    while min(size_lo, size_hi) <= reach:
        step = scale * min(size_lo, size_hi)
        if 2 * (hi - lo) <= 3 * step:
            break
        if hi - lo < 2 * step:
            out.append((lo + hi) // 2)
            break
        from_lo, from_hi = size_lo <= size_hi, size_hi <= size_lo
        if from_lo:
            lo, size_lo = lo + step, size_lo + step
            out.append(lo)
        if from_hi:
            hi, size_hi = hi - step, size_hi + step
            out.append(hi)
    return out


def _add_port(x: _Axis, y: _Axis, box: kdb.Box, metal: kdb.Region) -> None:
    """Record how ``box`` meets ``metal``: as a contact current spreads from,
    or as one that crosses the whole conductor. One with area stays whole
    along every axis current can take, so its own resistance does not depend
    on the lines around it."""
    import klayout.db as kdb

    if box.width() and box.height():
        contact = (kdb.Region(box) & metal).bbox()
        size = min(contact.width(), contact.height())
    else:
        # All the current leaves through this one side, so start finer.
        contact = (kdb.Edges(kdb.Edge(box.p1, box.p2)) & metal).bbox()
        size = (max(contact.width(), contact.height()) + 1) // 2
    if contact.empty() or not size:
        return
    span_x, span_y = (contact.left, contact.right), (contact.bottom, contact.top)
    around = kdb.Region(contact.enlarged(1, 1)) & metal
    near = around.bbox()
    along_x = around.is_box() and (near.bottom, near.top) == span_y
    along_y = around.is_box() and (near.left, near.right) == span_x
    if not (along_x or along_y):
        x.add_contact(*span_x, size)
        y.add_contact(*span_y, size)
    if contact.width() and contact.height():
        if not along_y:
            x.add_whole(*span_x)
        if not along_x:
            y.add_whole(*span_y)


def contact_factor(piece: kdb.Box, patch: kdb.Box) -> float | None:
    """How ``patch`` reaches ``piece``: ``None`` for no contact, ``0.0`` for
    a positive-area overlap (the patch contracts the piece), else the
    half-piece factor ``d / (2 w)`` for a patch that only abuts a side (``d``
    the piece extent normal to that side, ``w`` the contact length)."""
    dx = min(piece.right, patch.right) - max(piece.left, patch.left)
    dy = min(piece.top, patch.top) - max(piece.bottom, patch.bottom)
    if dx < 0 or dy < 0:
        return None
    if dx > 0 and dy > 0:
        return 0.0
    if dx == 0 and dy > 0:
        return piece.width() / (2.0 * dy)
    if dy == 0 and dx > 0:
        return piece.height() / (2.0 * dx)
    return None


def scope_region(box: kdb.Box) -> kdb.Region | kdb.Edges | None:
    """The shape a landing/patch box presents to ``rails_under_via``: a
    region when it has area, an edge when it is a zero-width/height line, and
    ``None`` for a point."""
    import klayout.db as kdb

    if box.width() > 0 and box.height() > 0:
        return kdb.Region(box)
    if box.width() == 0 and box.height() == 0:
        return None
    return kdb.Edges(kdb.Edge(box.p1, box.p2))


def _cells(xs: Sequence[int], ys: Sequence[int]) -> int:
    return (len(xs) - 1) * (len(ys) - 1)


def port_mesh_lines(
    polygon: kdb.Polygon,
    patches: Iterable[kdb.Box],
    extra: tuple[Iterable[int], Iterable[int]],
    max_cells: int,
    spread_cells: int,
) -> tuple[list[int], list[int], int]:
    """``(x lines, y lines, added cells)`` for one merged polygon: the
    caller's ``extra`` lines, every edge of the port and landing ``patches``,
    and the graded lines around each patch current spreads from.

    Grading adds at most ``spread_cells`` cells and never takes the polygon
    over ``max_cells``. When it would, coarser grading is tried, then none."""
    import klayout.db as kdb

    bbox = polygon.bbox()
    near = [box for box in patches if bbox.touches(box)]
    cut_x = sorted({*extra[0], *(x for b in near for x in (b.left, b.right))})
    cut_y = sorted({*extra[1], *(y for b in near for y in (b.bottom, b.top))})
    xs, ys, _reason = decomposition_grid(polygon, max_cells, cut_x, cut_y)
    if spread_cells <= 0 or xs is None or ys is None:
        return cut_x, cut_y, 0
    x, y = _Axis(xs), _Axis(ys)
    metal = kdb.Region(polygon)
    for box in near:
        _add_port(x, y, box, metal)
    if not x.sizes:
        return cut_x, cut_y, 0
    # Two widths into a long wire the current is uniform again.
    reach = 2 * min(bbox.width(), bbox.height())
    required = _cells(xs, ys)
    room = min(spread_cells, max_cells - required)
    for scale in _SPREAD_SCALES:
        fine_x, fine_y = x.graded(scale, reach), y.graded(scale, reach)
        added = _cells(fine_x, fine_y) - required
        if added <= room:
            return fine_x, fine_y, added
    return cut_x, cut_y, 0
