"""Tests for the one flatten-and-merge rule behind ``klt stats``
``merged_area_um2`` and ``klt polygons`` (issues #3107, #11108).

Both verbs read :func:`klayout_tools._merged_region.merged_region`; these
tests pin what it keeps and the merge coherence it chooses, so neither verb's
own tests have to.
"""

from __future__ import annotations

import klayout.db as kdb

from klayout_tools._merged_region import merged_region


def _points(polygon) -> list[tuple[int, int]]:
    return [(point.x, point.y) for point in polygon.each_point_hull()]


def _layout():
    layout = kdb.Layout()
    layout.dbu = 0.001
    return layout


def test_merges_overlaps_hierarchy_and_arrays_and_ignores_texts():
    layout = _layout()
    metal = layout.layer(68, 20)
    label = layout.layer(67, 20)
    top = layout.create_cell("TOP")
    leaf = layout.create_cell("LEAF")
    leaf.shapes(metal).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(metal).insert(kdb.Box(0, 0, 1500, 1000))
    top.shapes(label).insert(kdb.Text("VDD", kdb.Trans(kdb.Vector(0, 0))))
    top.insert(
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(kdb.Vector(1000, 2000)),
            kdb.Vector(1000, 0),
            kdb.Vector(0, 0),
            2,
            1,
        )
    )

    region = merged_region(top, metal)

    # The two overlapping boxes at the origin union; the 2 x 1 array's copies
    # touch along an edge and union into one 2000 x 1000 box.
    assert region.count() == 2
    assert region.area() == 1500 * 1000 + 2000 * 1000
    assert sorted(min(_points(p)) for p in region.each()) == [(0, 0), (1000, 2000)]
    assert merged_region(top, label).is_empty()


def test_corner_touching_shapes_merge_into_one_polygon():
    """KLayout's default coherence: shapes sharing only a corner are one
    self-touching polygon, the rule both verbs document."""
    layout = _layout()
    metal = layout.layer(68, 20)
    top = layout.create_cell("TOP")
    top.shapes(metal).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(metal).insert(kdb.Box(1000, 1000, 2000, 2000))

    region = merged_region(top, metal)

    assert region.count() == 1
    hull = _points(next(region.each()))
    assert hull.count((1000, 1000)) == 2
    assert region.area() == 2_000_000


def test_no_top_cell_gives_an_empty_region():
    region = merged_region(None, 0)

    assert region.is_empty()
    assert region.count() == 0
    assert region.area() == 0
