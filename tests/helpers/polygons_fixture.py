"""Programmatic GDSII/OASIS fixtures for the ``klt polygons`` tests
(issue #11108).

Built with ``klayout.db`` at a 1 nm database unit -- no external corpus, no
PDK deck. Every expected figure in those tests is hand-derived from the numbers
in this module.

``TOP`` draws, in database units:

- ``METAL``: ``Box(0, 0, 2000, 2000)`` overlapping ``Box(1000, 1000, 3000,
  3000)`` -- two drawn records that merge into one 8-vertex polygon of
  7,000,000 dbu^2 -- and places ``LEAF`` (a 1500 x 1500 box) as a 3 x 1 array
  from (0, 4000) at a 1000 pitch, whose copies overlap into one 3500 x 1500
  box of 5,250,000 dbu^2.
- ``VIA``: four 1000-wide bars framing a hole -- one polygon with one hole,
  8,000,000 dbu^2 outside 1,000,000 dbu^2 inside.
- ``POLY``: a triangle of 2,000,000 dbu^2; two boxes that touch only at the
  corner (11000, 1000), which merge into one polygon of 2,000,000 dbu^2 whose
  hull visits that corner twice; and ``SLANT`` (the same triangle) placed
  mirrored about x, rotated 90 degrees, at (14000, 2000) -- 2,000,000 dbu^2.
- ``LABEL``: one text and no area geometry, so the stream carries the layer
  but it has no polygons.
"""

from __future__ import annotations

import klayout.db as kdb

#: The database unit of every fixture, in micrometres.
DBU = 0.001
METAL = (68, 20)
VIA = (68, 44)
POLY = (66, 20)
LABEL = (67, 20)
SHARED = (10, 0)
OTHER = (11, 0)

#: ``(left, bottom, right, top)`` in dbu of the hole in the ``VIA`` ring.
RING_HOLE = (1000, 1000, 2000, 2000)


def _frame(layer: int) -> list[kdb.Box]:
    """Four bars around :data:`RING_HOLE` inside the 3000 x 3000 square."""
    left, bottom, right, top = RING_HOLE
    return [
        kdb.Box(0, top, 3000, 3000),
        kdb.Box(0, 0, 3000, bottom),
        kdb.Box(0, bottom, left, top),
        kdb.Box(right, bottom, 3000, top),
    ]


def build_fixture(path, *, reverse: bool = False, dbu: float = DBU) -> None:
    """Write the fixture to ``path``; the stream format follows the extension.

    ``reverse`` stores ``TOP``'s own shapes and instances in the opposite
    order. The geometry is identical, only the stream's storage order differs.
    """
    layout = kdb.Layout()
    layout.dbu = dbu
    top = layout.create_cell("TOP")
    metal = layout.layer(*METAL)
    via = layout.layer(*VIA)
    poly = layout.layer(*POLY)
    label = layout.layer(*LABEL)

    leaf = layout.create_cell("LEAF")
    leaf.shapes(metal).insert(kdb.Box(0, 0, 1500, 1500))
    slant = layout.create_cell("SLANT")
    slant.shapes(poly).insert(
        kdb.Polygon([kdb.Point(0, 0), kdb.Point(2000, 0), kdb.Point(2000, 2000)])
    )

    own_shapes = [
        (metal, kdb.Box(0, 0, 2000, 2000)),
        (metal, kdb.Box(1000, 1000, 3000, 3000)),
        *((via, bar) for bar in _frame(VIA[0])),
        (
            poly,
            kdb.Polygon(
                [kdb.Point(6000, 0), kdb.Point(8000, 0), kdb.Point(8000, 2000)]
            ),
        ),
        (poly, kdb.Box(10_000, 0, 11_000, 1000)),
        (poly, kdb.Box(11_000, 1000, 12_000, 2000)),
        (label, kdb.Text("VDD", kdb.Trans(kdb.Vector(100, 100)))),
    ]
    own_instances = [
        kdb.CellInstArray(
            leaf.cell_index(),
            kdb.Trans(kdb.Vector(0, 4000)),
            kdb.Vector(1000, 0),
            kdb.Vector(0, 0),
            3,
            1,
        ),
        kdb.CellInstArray(
            slant.cell_index(), kdb.Trans(1, True, kdb.Vector(14_000, 2000))
        ),
    ]
    for layer, shape in reversed(own_shapes) if reverse else own_shapes:
        top.shapes(layer).insert(shape)
    for instance in reversed(own_instances) if reverse else own_instances:
        top.insert(instance)
    layout.write(str(path))


def build_ring_fixture(path) -> None:
    """``TOP`` with only the ``VIA`` ring: one polygon with one hole."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    via = layout.layer(*VIA)
    for bar in _frame(VIA[0]):
        top.shapes(via).insert(bar)
    layout.write(str(path))


def build_overlap_fixture(path) -> None:
    """``TOP`` with two overlapping 1 x 1 um boxes on ``METAL``, one at the
    origin and one at (0.5, 0.5) um: one merged polygon of 1.75 um^2."""
    layout = kdb.Layout()
    layout.dbu = DBU
    metal = layout.layer(*METAL)
    top = layout.create_cell("TOP")
    top.shapes(metal).insert(kdb.Box(0, 0, 1000, 1000))
    top.shapes(metal).insert(kdb.Box(500, 500, 1500, 1500))
    layout.write(str(path))


def build_two_top_fixture(path) -> None:
    """Two top cells: ``TOP1`` draws on ``SHARED`` only and ``TOP2`` on
    ``OTHER`` only, one 1 x 1 um box each."""
    layout = kdb.Layout()
    layout.dbu = DBU
    shared = layout.layer(*SHARED)
    other = layout.layer(*OTHER)
    layout.create_cell("TOP1").shapes(shared).insert(kdb.Box(0, 0, 1000, 1000))
    layout.create_cell("TOP2").shapes(other).insert(kdb.Box(0, 0, 1000, 1000))
    layout.write(str(path))


def build_many_boxes_fixture(path, count: int) -> None:
    """``TOP`` with ``count`` disjoint 1 x 1 um boxes on ``METAL`` in a row
    along x at a 2 um pitch, from the origin."""
    layout = kdb.Layout()
    layout.dbu = DBU
    metal = layout.layer(*METAL)
    top = layout.create_cell("TOP")
    for i in reversed(range(count)):
        top.shapes(metal).insert(kdb.Box(2000 * i, 0, 2000 * i + 1000, 1000))
    layout.write(str(path))


# --- Expected figures and the area rule, shared by the ``klt polygons`` tests
#
# Every hull below is hand-derived from the numbers in the module docstring,
# in the documented loop form: clockwise from the lexicographically smallest
# vertex, holes counter-clockwise from theirs.

#: The 8-vertex polygon the fixture's two overlapping 2000 x 2000 boxes make,
#: one at the origin and one at (1000, 1000) dbu.
OVERLAP_HULL = [
    [0.0, 0.0],
    [0.0, 2.0],
    [1.0, 2.0],
    [1.0, 3.0],
    [3.0, 3.0],
    [3.0, 1.0],
    [2.0, 1.0],
    [2.0, 0.0],
]
#: The same shape for the two 1000 x 1000 boxes of ``build_overlap_fixture``.
SMALL_OVERLAP_HULL = [
    [0.0, 0.0],
    [0.0, 1.0],
    [0.5, 1.0],
    [0.5, 1.5],
    [1.5, 1.5],
    [1.5, 0.5],
    [1.0, 0.5],
    [1.0, 0.0],
]
RING_HULL_UM = [[0.0, 0.0], [0.0, 3.0], [3.0, 3.0], [3.0, 0.0]]
RING_HOLE_UM = [[1.0, 1.0], [2.0, 1.0], [2.0, 2.0], [1.0, 2.0]]
#: ``SLANT``'s triangle -- (0, 0), (2000, 0), (2000, 2000) dbu -- mirrored about
#: x, turned 90 degrees and moved to (14000, 2000).
SLANT_HULL = [[14.0, 2.0], [14.0, 4.0], [16.0, 4.0]]
#: The 3 x 1 ``LEAF`` array, its overlapping copies unioned.
ARRAY_HULL = [[0.0, 4.0], [0.0, 5.5], [3.5, 5.5], [3.5, 4.0]]


def signed_area2(loop: list) -> float:
    """Twice a loop's signed area; negative when clockwise (y up)."""
    return sum(
        x0 * y1 - x1 * y0
        for (x0, y0), (x1, y1) in zip(loop, loop[1:] + loop[:1], strict=True)
    )


def area_um2(polygon: dict) -> float:
    """A polygon's area by the documented rule: hull minus holes."""
    return (
        -(
            signed_area2(polygon["hull_um"])
            + sum(signed_area2(hole) for hole in polygon["holes_um"])
        )
        / 2
    )


def area_dbu2(polygon: dict) -> int:
    """The same rule on the coordinates rounded back to database units, so
    the comparison with ``klt stats`` is exact integer arithmetic."""

    def dbu(loop):
        return [(round(x / DBU), round(y / DBU)) for x, y in loop]

    return (
        -(
            signed_area2(dbu(polygon["hull_um"]))
            + sum(signed_area2(dbu(hole)) for hole in polygon["holes_um"])
        )
        // 2
    )


def layer_entry(report: dict, pair: tuple[int, int]) -> dict:
    """The ``layers[]`` entry for ``(layer, datatype)``."""
    return next(
        entry
        for entry in report["layers"]
        if (entry["layer"], entry["datatype"]) == pair
    )


def merged_region_of(path: str, cell: str, pair: tuple[int, int]) -> kdb.Region:
    """A second, independent read of a stream layer's merged geometry."""
    layout = kdb.Layout()
    layout.read(path)
    top = layout.cell(cell)
    return kdb.Region(top.begin_shapes_rec(layout.find_layer(*pair))).merged()


def stats_merged_area(path: str) -> dict[tuple[int, int], float]:
    """``klt stats``' per-layer ``merged_area_um2``, keyed by pair."""
    from klayout_tools.stats import stats_report

    return {
        (entry["layer"], entry["datatype"]): entry["merged_area_um2"]
        for entry in stats_report(path, per_layer=True, include_provenance=False)[
            "layers"
        ]
    }
