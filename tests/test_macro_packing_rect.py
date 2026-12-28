"""The rectangle predicates every macro-packing rule shares (issue #10047).

``Rect.contains`` and ``overlaps`` are each defined once and used alike by
the placer's free-space pruning and padded-frame check, by corridor
validation and by a pin's access window. Both are inclusive at a shared
edge: rectangles that touch are clear of each other, and a rectangle flush
with its frame lies inside it. The verifier keeps its own signed
arithmetic, which reports a measured distance; it must agree with the
shared predicates on every pair, which this pins over a grid that includes
shared edges, shared corners, identical bounds and negative coordinates.
"""

from itertools import product
from types import SimpleNamespace

import pytest

from helpers import macro_packing_variants as fixtures

#: The edges of every rectangle under test: six spans per axis, so 36
#: rectangles and 1296 ordered pairs.
GRID = (-2, 0, 1, 3)


@pytest.fixture
def predicates(monkeypatch):
    """The shared predicates, with the verifier's own signed rules."""
    monkeypatch.syspath_prepend(str(fixtures.SCRIPTS))
    import macro_packing_routing as routing
    import verify_macro_packing as oracle

    return SimpleNamespace(
        Rect=oracle.Rect,
        overlaps=routing.overlaps,
        gap=oracle.gap,
        escapes=oracle._check_core,
    )


def test_rectangles_that_touch_share_no_area(predicates):
    Rect, overlaps = predicates.Rect, predicates.overlaps
    a = Rect(-3, -2, 1, 4)
    touching = (
        Rect(1, -2, 5, 4),  # its left edge on a's right edge
        Rect(-3, 4, 1, 8),  # its bottom edge on a's top edge
        Rect(-7, -6, -3, -2),  # its upper right corner on a's lower left one
        Rect(1, 4, 5, 8),  # its lower left corner on a's upper right one
    )
    for b in touching:
        assert not overlaps(a, b)
        assert not overlaps(b, a)
    for b in (a, Rect(-2, 0, 1, 4), Rect(-4, -3, 0, 1)):
        assert overlaps(a, b)
        assert overlaps(b, a)


def test_a_rectangle_flush_with_its_frame_lies_inside(predicates):
    Rect = predicates.Rect
    frame = Rect(-3, -2, 5, 4)
    for inside in (
        frame,
        Rect(-3, 0, 5, 2),  # flush left and right
        Rect(-1, -2, 3, 4),  # flush bottom and top
        Rect(-3, -2, 1, 4),  # flush on three sides
        Rect(-1, -1, 1, 3),  # strictly inside
    ):
        assert frame.contains(inside)
    for outside in (
        Rect(-4, -1, 4, 3),  # 1 nm beyond the left edge
        Rect(-2, -1, 6, 3),  # 1 nm beyond the right edge
        Rect(-2, -3, 4, 1),  # 1 nm below the bottom edge
        Rect(-2, 1, 4, 5),  # 1 nm above the top edge
    ):
        assert not frame.contains(outside)
    assert not Rect(-1, -1, 1, 3).contains(frame)


def test_shared_predicates_agree_with_the_verifier_on_every_pair(predicates):
    Rect, overlaps, gap, escapes = (
        predicates.Rect,
        predicates.overlaps,
        predicates.gap,
        predicates.escapes,
    )
    spans = [(low, high) for low in GRID for high in GRID if low < high]
    rects = [Rect(x0, y0, x1, y1) for x0, x1 in spans for y0, y1 in spans]
    assert len(rects) == 36
    seen = set()
    for outer, inner in product(rects, repeat=2):
        shared, inside = overlaps(outer, inner), outer.contains(inner)
        seen.add((shared, inside))
        assert shared == (gap(outer, inner) < 0)
        assert inside == (escapes(outer, [("id", None, inner)]) == [])
    # A rectangle inside another always shares its area with it.
    assert seen == {(False, False), (True, False), (True, True)}
