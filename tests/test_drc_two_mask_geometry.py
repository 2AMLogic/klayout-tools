"""Which shapes ``mask_split`` joins (issue #10984): the conflict graph's
exact distance, and the search that finds the pairs to measure."""

from __future__ import annotations

import itertools
import random

import klayout.db as kdb
import pytest

from klayout_tools.drc_two_mask import conflict_graph

SAME = 80


def _square(x: int, y: int, size: int = 100) -> kdb.Box:
    return kdb.Box(x, y, x + size, y + size)


# Pairs of triangles well inside the spacing that `Region.separation_check`
# does not report at its default angle limit.
SKEWED_PAIRS = [
    ([(102, 15), (93, 57), (177, 137)], [(306, 130), (195, 142), (290, 153)]),
    ([(195, 121), (6, 126), (92, 132)], [(239, 16), (233, 112), (412, 36)]),
    ([(120, 41), (104, 97), (157, 105)], [(294, 111), (233, 116), (375, 131)]),
]


def _polygon(points) -> kdb.Polygon:
    return kdb.Polygon([kdb.Point(x, y) for x, y in points])


@pytest.mark.parametrize("first, second", SKEWED_PAIRS)
def test_any_angle_neighbours_are_not_missed(first, second):
    shapes = [_polygon(first), _polygon(second)]

    assert conflict_graph(shapes, SAME) == [[1], [0]]


@pytest.mark.parametrize(
    "x, y, expected",
    [
        (80, 0, []),  # facing edges exactly the spacing apart
        (79, 0, [1]),
        (48, 64, []),  # corner to corner, a 48-64-80 triangle
        (48, 63, [1]),
    ],
)
def test_split_distance_is_exact(x, y, expected):
    shapes = [
        kdb.Polygon(_square(0, 0)),
        kdb.Polygon(_square(100 + x, 100 * (y > 0) + y)),
    ]

    assert conflict_graph(shapes, SAME)[0] == expected


def test_conflict_graph_finds_every_pair_on_a_large_field():
    # Long and short tracks across, long ones up: enough edges for the search
    # to split many times. Every pair is checked against its box distance.
    rng = random.Random(10984)
    boxes = []
    for row in range(100):
        x = rng.randrange(0, 400)
        while x < 6000:
            length = rng.choice((60, 2500))
            boxes.append(kdb.Box(x, row * 90, x + length, row * 90 + 40))
            x += length + rng.randrange(50, 300)
    boxes += [kdb.Box(x, 0, x + 40, 9000) for x in range(9000, 12000, 90)]

    graph = conflict_graph([kdb.Polygon(box) for box in boxes], SAME)

    expected = {
        (i, j)
        for (i, a), (j, b) in itertools.combinations(enumerate(boxes), 2)
        if max(a.left - b.right, b.left - a.right, 0) ** 2
        + max(a.bottom - b.top, b.bottom - a.top, 0) ** 2
        < SAME**2
    }
    assert len(expected) > 500
    assert {(i, j) for i, near in enumerate(graph) for j in near if i < j} == expected
