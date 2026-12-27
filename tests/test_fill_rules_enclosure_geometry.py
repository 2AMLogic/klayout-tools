"""``enclosed_by`` against sloped edges, inside corners and holes (#11066).

Each test reads the written GDS back and compares it with sites worked out
here from the shapes' own equations. Coordinates and margins are in database
units (0.001 um).
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.fill_rules_fixture import DBU, FIN, FIN_FILL, entry, fill_in, rules, run

#: The dependent's fill layer.
_DEP_FILL = (40, 4)


def _written_sites(tmp_path, polygons, size, margin, extent, drawn=(), left=0):
    """Lower-left corners of the ``size`` square tiles written inside the
    group's shapes: ``polygons`` on the producer's fill layer and ``drawn`` on
    its drawn layer. ``extent`` is the boundary's upper-right corner. The
    shapes and boundary are moved right by ``left``, and the corners back."""
    src = tmp_path / "in.gds"
    out = tmp_path / "out.gds"
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    for lay, shapes in ((FIN_FILL, polygons), (FIN, drawn)):
        index = layout.layer(*lay)
        for points in shapes:
            moved = [kdb.Point(x + left, y) for x, y in points]
            top.shapes(index).insert(kdb.Polygon(moved))
    layout.write(str(src))
    group = {
        "fill_layer": list(FIN_FILL),
        "drawn_layers": [list(FIN)],
        "margin_um": margin * DBU,
    }
    path = rules(
        tmp_path,
        # A tile larger than the boundary: the producer adds nothing.
        entry(spacing_um=0, fill_size_um=1.0, fill_gap_um=0),
        entry(
            layer=[40, 0],
            fill_layer=list(_DEP_FILL),
            spacing_um=0,
            fill_size_um=size * DBU,
            fill_gap_um=0,
            enclosed_by=[group],
        ),
    )

    bounds = (left, 0, left + extent[0], extent[1])
    run(src, path, out, extent_um=tuple(v * DBU for v in bounds))

    fill, _ = fill_in(out, _DEP_FILL)
    boxes = [polygon.bbox() for polygon in fill.each()]
    assert all(b.width() == size and b.height() == size for b in boxes)
    return sorted((b.left - left, b.bottom) for b in boxes)


def _sites(size, extent, keep):
    """Every lattice site of the boundary for which ``keep(x, y)`` holds."""
    return [
        (x, y)
        for x in range(0, extent[0] - size + 1, size)
        for y in range(0, extent[1] - size + 1, size)
        if keep(x, y)
    ]


def test_a_margin_holds_against_a_45_degree_edge(tmp_path):
    """The tile at (2, 14) is only 1.41 from the hypotenuse of this triangle:
    a margin of 2 refuses it."""
    triangle = [(0, 0), (20, 0), (0, 20)]

    def keep(x, y):
        # The upper-right corner is the nearest to x + y = 20.
        slack = 20 - (x + 1) - (y + 1)
        return x >= 2 and y >= 2 and slack >= 0 and slack**2 >= 2 * 2**2

    expected = _sites(1, (20, 20), keep)
    assert len(expected) == 78
    assert (2, 14) not in expected

    assert _written_sites(tmp_path, [triangle], 1, 2, (20, 20)) == expected


def test_a_zero_margin_tile_may_not_cross_a_shallow_sloped_edge(tmp_path):
    """The tile at (130, 30) sticks out past 131 x + 200 y = 26200."""
    triangle = [(0, 0), (200, 0), (0, 131)]
    expected = _sites(
        10, (200, 131), lambda x, y: 131 * (x + 10) + 200 * (y + 10) <= 26200
    )
    assert len(expected) == 114
    assert (130, 30) not in expected

    assert _written_sites(tmp_path, [triangle], 10, 0, (200, 131)) == expected


@pytest.mark.parametrize(
    ("margin", "on_the_margin"),
    [
        pytest.param(10, True, id="exact"),
        pytest.param(10.0004, False, id="just-above"),
    ],
)
def test_a_tile_exactly_at_the_margin_from_a_sloped_edge_is_kept(
    tmp_path, margin, on_the_margin
):
    """On a 3-4-5 triangle the distance from a corner to the hypotenuse is
    (1200 - 3 X - 4 Y) / 5, so a tile can sit exactly 10 from it."""
    triangle = [(0, 0), (400, 0), (0, 300)]

    def keep(x, y):
        clearance = (1200 - 3 * (x + 10) - 4 * (y + 10)) / 5
        return x >= margin and y >= margin and clearance >= margin

    expected = _sites(10, (400, 300), keep)
    # Its upper-right corner (50, 250) is exactly 10 from the hypotenuse.
    assert ((40, 240) in expected) is on_the_margin

    assert _written_sites(tmp_path, [triangle], 10, margin, (400, 300)) == expected


def test_clearance_from_an_inside_corner_is_the_euclidean_distance(tmp_path):
    """An L of two shapes, one drawn and one fill, with its inside corner at
    (50, 50). A tile diagonal from that corner is kept once the straight-line
    distance reaches the margin, though neither axis gap does by itself."""
    lower = [(0, 0), (100, 0), (100, 50), (0, 50)]
    left = [(0, 50), (50, 50), (50, 100), (0, 100)]

    def keep(x, y):
        right, top = x + 2, y + 2
        if x < 14 or y < 14:
            return False
        if right > 86 and top > 0 or top > 86 and right > 0:
            return False
        gap_x, gap_y = max(50 - right, 0), max(50 - top, 0)
        return gap_x**2 + gap_y**2 >= 14**2

    expected = _sites(2, (100, 100), keep)
    # Gaps of 10 and 10 give 14.14; gaps of 8 and 8 only 11.3.
    assert (38, 38) in expected
    assert (40, 40) not in expected

    written = _written_sites(tmp_path, [lower], 2, 14, (100, 100), drawn=[left])

    assert written == expected


@pytest.mark.parametrize("margin", [0, 3])
def test_a_tile_keeps_its_margin_from_a_hole(tmp_path, margin):
    """A square ring with a hole from 40 to 60: tiles in the hole are outside
    the group, and tiles round it keep the margin from its edge."""
    ring = [
        [(0, 0), (100, 0), (100, 40), (0, 40)],
        [(0, 60), (100, 60), (100, 100), (0, 100)],
        [(0, 40), (40, 40), (40, 60), (0, 60)],
        [(60, 40), (100, 40), (100, 60), (60, 60)],
    ]

    def keep(x, y):
        right, top = x + 5, y + 5
        if x < margin or y < margin or right > 100 - margin or top > 100 - margin:
            return False
        overlaps = right > 40 and x < 60 and top > 40 and y < 60
        gap_x = max(40 - right, x - 60, 0)
        gap_y = max(40 - top, y - 60, 0)
        return not overlaps and gap_x**2 + gap_y**2 >= margin**2

    expected = _sites(5, (100, 100), keep)

    assert _written_sites(tmp_path, ring, 5, margin, (100, 100)) == expected


def test_a_tile_may_not_cover_a_hole_smaller_than_itself(tmp_path):
    """The hole from 12 to 14 lies wholly inside the tile at (10, 10), whose
    centre at (15, 15) is in the group."""
    around = [
        [(0, 0), (30, 0), (30, 12), (0, 12)],
        [(0, 14), (30, 14), (30, 30), (0, 30)],
        [(0, 12), (12, 12), (12, 14), (0, 14)],
        [(14, 12), (30, 12), (30, 14), (14, 14)],
    ]
    expected = _sites(10, (30, 30), lambda x, y: (x, y) != (10, 10))

    assert _written_sites(tmp_path, around, 10, 0, (30, 30)) == expected


@pytest.mark.parametrize("same_layer", [True, False])
def test_overlapping_shapes_keep_their_outline_where_edges_cross_between_units(
    tmp_path, same_layer
):
    """The rectangle's side x = 1 crosses the hypotenuse 7 x + 20 y = 140 at
    y = 6.65. Snapping that point to 7 would add tiles at (2, 5), (5, 4) and
    (8, 3)."""
    triangle = [(0, 0), (20, 0), (0, 7)]
    rectangle = [(0, 0), (1, 0), (1, 7), (0, 7)]
    expected = _sites(
        1, (20, 7), lambda x, y: x == 0 or 7 * (x + 1) + 20 * (y + 1) <= 140
    )
    assert len(expected) == 58

    shapes = [triangle, rectangle] if same_layer else [triangle]
    drawn = [] if same_layer else [rectangle]
    written = _written_sites(tmp_path, shapes, 1, 0, (20, 7), drawn=drawn)

    assert written == expected


@pytest.mark.parametrize(
    "left",
    [
        pytest.param(2**30, id="doubling-overflows"),
        # Room below 2**31 for the producer's 1000-unit lattice tile, which
        # is built before enclosure is applied.
        pytest.param(2**31 - 1022, id="near-highest"),
        pytest.param(-(2**31) + 1, id="lowest"),
    ],
)
@pytest.mark.parametrize(
    ("shape", "count"),
    [
        pytest.param([(0, 0), (20, 0), (20, 20), (0, 20)], 256, id="square"),
        pytest.param([(0, 0), (20, 0), (0, 20)], 78, id="triangle"),
    ],
)
def test_a_layout_far_from_the_origin_fills_like_one_at_it(
    tmp_path, left, shape, count
):
    expected = _written_sites(tmp_path, [shape], 1, 2, (20, 20))
    assert len(expected) == count

    assert _written_sites(tmp_path, [shape], 1, 2, (20, 20), left=left) == expected


def test_a_square_apart_from_a_triangle_keeps_its_own_outline(tmp_path):
    """One group holding both: each is filled as it would be alone."""
    triangle = [(0, 0), (20, 0), (0, 20)]
    square = [(30, 0), (50, 0), (50, 20), (30, 20)]
    alone = _written_sites(tmp_path, [triangle], 1, 2, (50, 20))
    beside = [(x, y) for x in range(32, 48) for y in range(2, 18)]

    written = _written_sites(tmp_path, [triangle, square], 1, 2, (50, 20))

    assert written == sorted(alone + beside)


def test_a_group_with_no_shapes_keeps_nothing(tmp_path):
    assert _written_sites(tmp_path, [], 1, 0, (20, 20)) == []
