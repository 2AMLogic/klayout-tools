"""Min-area repair patches hug the polygon's real boundary on a bounding-box
side (issue #9272).

`_candidate_patch` used to intersect the violating polygon with a one-dbu
probe hugging the selected bounding-box side and read the intersection's
*bbox* as the contact. A 45-degree chamfer ending in a corner of that side
puts a single point inside the probe, so the bbox overran the real edge by
one dbu at each end: an all-even chamfered met1 polygon was repaired with
`(200,19;468,181)`, the pass reported `clean`, and `klt gen-compose` then
refused the whole routed block, because `gen_compose_dbu
.reconcile_block_dbu` coarsens onto a twice-as-coarse stream dbu only when
every coordinate halves exactly. The same bbox spanned whatever lay between
two edges of one side -- a C-shaped polygon's recess read as contact, and
the patch closed the recess into a hole -- and a shallow-sloped edge read as
a full-width contact where the polygon touched the side in one corner only.

The contact is now derived from the polygon's own boundary edges lying on
the selected side: edges that meet are joined into one run, the longest run
at least `met1.width.1` long is the patch's span, and a corner touch or a
gap between runs contributes nothing.

The chamfered fixture needs 268 dbu of depth with the old 162-dbu span
and 272 dbu with the actual 160-dbu contact. Both depths are even, so
#9260's depth rounding has no effect on this fixture.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.gen_compose_dbu import reconcile_block_dbu
from klayout_tools.place_and_route_min_area import _candidate_patch, repair_min_area
from test_place_and_route_min_area import _MET1

#: sky130A met1's `met1.area.1` / `met1.width.1` floors in dbu, as
#: `_plain_layer_limits("sky130A")` resolves them on a 0.001 um layout.
_MIN_AREA_DBU2 = 83_000
_MIN_WIDTH_DBU = 140

#: The issue's reproducer: a `200 x 200` dbu met1 square with both right
#: corners chamfered by `20` dbu. Its right boundary on `x = 200` is the
#: edge `y = 20..180`; each chamfer only *touches* that side in one corner.
#: `39_600 dbu^2` against `met1.area.1`'s `83_000`: `43_400` short.
_CHAMFERED = ((0, 0), (180, 0), (200, 20), (200, 180), (180, 200), (0, 200))


def _mirror_x(points):
    return [(200 - x, y) for x, y in points]


def _turn_counter_clockwise(points):
    return [(200 - y, x) for x, y in points]


def _turn_clockwise(points):
    return [(y, 200 - x) for x, y in points]


#: Per growth direction: the fixture turned so its chamfered side faces it,
#: the patch it must get and the contact that patch must hug. Growth is
#: tried right, left, up, down in that order, so each case adds
#: already-compliant boxes that put every *earlier* direction's candidate
#: within `met1.space.1` (`140` dbu) of a neighbour -- otherwise the pass
#: would grow a flat side first and never reach the chamfered one.
_CASES = [
    pytest.param(
        _CHAMFERED,
        (),
        kdb.Box(200, 20, 472, 180),
        kdb.Box(200, 20, 200, 180),
        id="right",
    ),
    pytest.param(
        _mirror_x(_CHAMFERED),
        (kdb.Box(420, 0, 1_000, 200),),
        kdb.Box(-272, 20, 0, 180),
        kdb.Box(0, 20, 0, 180),
        id="left",
    ),
    pytest.param(
        _turn_counter_clockwise(_CHAMFERED),
        (kdb.Box(450, 0, 1_000, 180), kdb.Box(-1_000, 0, -250, 180)),
        kdb.Box(20, 200, 180, 472),
        kdb.Box(20, 200, 180, 200),
        id="up",
    ),
    pytest.param(
        _turn_clockwise(_CHAMFERED),
        (
            kdb.Box(450, 20, 1_000, 200),
            kdb.Box(-1_000, 20, -250, 200),
            kdb.Box(0, 426, 200, 1_000),
        ),
        kdb.Box(20, -272, 180, 0),
        kdb.Box(20, 0, 180, 0),
        id="down",
    ),
]


def _polygon(points):
    return kdb.Polygon([kdb.Point(*point) for point in points])


def _layout(points, boxes=()):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    index = layout.layer(kdb.LayerInfo(*_MET1))
    shapes = top.shapes(index)
    shapes.insert(_polygon(points))
    for box in boxes:
        shapes.insert(box)
    return layout, top, index


def _repair(layout, top, **kwargs):
    return repair_min_area(
        kdb,
        layout=layout,
        top_cell=top,
        variant="sky130A",
        routing_layers={_MET1},
        **kwargs,
    )


def _edges(box):
    return (box.left, box.bottom, box.right, box.top)


def _boxes(top, index):
    """Every box in ``top``, as an ``(left, bottom, right, top)`` tuple."""
    return {_edges(shape.box) for shape in top.shapes(index).each() if shape.is_box()}


def _contact(polygon, patch):
    """The part of ``polygon``'s own boundary that ``patch`` shares."""
    return (kdb.Edges(polygon) & kdb.Edges(patch)).bbox()


def test_chamfered_fixture_repairs_to_an_on_grid_patch_that_composes_at_ratio_2():
    """The issue's reproducer, with its acceptance criterion: one patch whose
    contact is the real `y = 20..180` edge, every coordinate even, and an
    exact ratio-2 coarsening afterwards."""
    layout, top, index = _layout(_CHAMFERED)

    report = _repair(layout, top)

    assert (report["status"], report["patches"], report["remaining"]) == ("clean", 1, 0)
    (patch,) = _boxes(top, index)
    assert patch == (200, 20, 472, 180)
    assert _contact(_polygon(_CHAMFERED), kdb.Box(*patch)) == kdb.Box(200, 20, 200, 180)
    assert reconcile_block_dbu(layout, top, 0.002) == 2


@pytest.mark.parametrize(("points", "blockers", "expected", "contact"), _CASES)
def test_chamfered_contact_is_taken_from_the_real_edge_in_every_direction(
    points, blockers, expected, contact
):
    """The same chamfered contact grown right, left, up and down through the
    pass itself: each patch hugs the turned fixture's real edge, carries no
    coordinate the ratio-2 composer would refuse, and is the only box drawn
    beyond the blockers steering growth into that direction."""
    layout, top, index = _layout(points, blockers)

    report = _repair(layout, top)

    assert (report["status"], report["patches"], report["remaining"]) == ("clean", 1, 0)
    (drawn,) = _boxes(top, index) - {_edges(blocker) for blocker in blockers}
    assert drawn == _edges(expected)
    assert all(coordinate % 2 == 0 for coordinate in drawn)
    assert _contact(_polygon(points), kdb.Box(*drawn)) == contact
    assert reconcile_block_dbu(layout, top, 0.002) == 2


def test_candidate_refuses_a_contact_narrower_than_the_minimum_width():
    """A real edge on the bounding-box side, but `100` dbu long against
    `met1.width.1`'s `140`: too little metal to attach to, and the chamfers
    beside it touch the side in one corner each, so they add nothing."""
    points = ((0, 0), (180, 0), (200, 20), (200, 120), (180, 140), (0, 140))

    patch = _candidate_patch(
        kdb,
        polygon=_polygon(points),
        direction=(1, 0),
        shortfall_dbu2=_MIN_AREA_DBU2 - 27_600,
        min_width_dbu=_MIN_WIDTH_DBU,
    )

    assert patch is None


def test_candidate_hugs_the_longest_run_and_never_spans_a_recess():
    """A C-shaped polygon's right side is two edges with a recess between
    them. Only a run at least the minimum width long is contact, the longest
    one wins, and the recess between runs is never bridged -- the pre-#9272
    probe bbox covered both edges and the gap, closing the recess into a
    hole."""
    wide_and_narrow = (
        (0, 0),
        (300, 0),
        (300, 150),
        (100, 150),
        (100, 350),
        (300, 350),
        (300, 400),
        (0, 400),
    )
    patch = _candidate_patch(
        kdb,
        polygon=_polygon(wide_and_narrow),
        direction=(1, 0),
        shortfall_dbu2=3_000,
        min_width_dbu=_MIN_WIDTH_DBU,
    )
    assert patch == kdb.Box(300, 0, 440, 150)

    layout, top, index = _layout(wide_and_narrow)
    assert (_repair(layout, top)["patches"], _boxes(top, index)) == (
        1,
        {(300, 0, 440, 150)},
    )
    merged = kdb.Region(top.begin_shapes_rec(index)).merged()
    assert [polygon.holes() for polygon in merged.each_merged()] == [0]

    # Both runs below the width floor: the gap between them still adds
    # nothing, so the side offers no contact at all.
    narrow_and_narrow = (
        (0, 0),
        (300, 0),
        (300, 100),
        (100, 100),
        (100, 300),
        (300, 300),
        (300, 400),
        (0, 400),
    )
    assert (
        _candidate_patch(
            kdb,
            polygon=_polygon(narrow_and_narrow),
            direction=(1, 0),
            shortfall_dbu2=3_000,
            min_width_dbu=_MIN_WIDTH_DBU,
        )
        is None
    )


def test_candidate_joins_edges_that_meet_into_one_run():
    """A boundary vertex in the middle of a side splits it into two edges
    that meet end to end. Each half is `100` dbu against `met1.width.1`'s
    `140`, the joined run is `200`: the patch exists only if edges that meet
    are read as one run, and it spans the whole side. KLayout drops such a
    collinear vertex from a polygon unless it is built `raw`, so the split
    is made explicit."""
    points = ((0, 0), (300, 0), (300, 100), (300, 200), (0, 200))
    polygon = kdb.Polygon([kdb.Point(*point) for point in points], True)
    assert sum(1 for edge in polygon.each_edge() if edge.x1 == edge.x2 == 300) == 2

    patch = _candidate_patch(
        kdb,
        polygon=polygon,
        direction=(1, 0),
        shortfall_dbu2=_MIN_AREA_DBU2 - 60_000,
        min_width_dbu=_MIN_WIDTH_DBU,
    )

    assert patch == kdb.Box(300, 0, 440, 200)
    assert (kdb.Region(polygon) + kdb.Region(patch)).merged().count() == 1


def test_candidate_ignores_a_corner_only_touch_of_the_side():
    """The top edge slopes by one dbu over its length, so the polygon touches
    the top of its bounding box in the single corner `(900, 90)`. The
    pre-#9272 probe read that corner as a `900` dbu contact and hung a patch
    off one point; the flat `900` dbu bottom edge is what gets the patch."""
    points = ((0, 0), (900, 0), (900, 90), (0, 89))

    assert (
        _candidate_patch(
            kdb,
            polygon=_polygon(points),
            direction=(0, 1),
            shortfall_dbu2=2_450,
            min_width_dbu=_MIN_WIDTH_DBU,
        )
        is None
    )

    layout, top, index = _layout(points)
    report = _repair(layout, top)
    assert (report["status"], report["patches"], _boxes(top, index)) == (
        "clean",
        1,
        {(0, -140, 900, 0)},
    )


def test_corner_only_contact_on_every_side_leaves_the_violation_reported():
    """A diamond touches each side of its bounding box in one vertex, so no
    direction has a contact to grow from: nothing is drawn and the violation
    stays in the report."""
    layout, top, index = _layout(((200, 0), (400, 200), (200, 400), (0, 200)))

    report = _repair(layout, top)

    assert (report["status"], report["patches"], report["remaining"]) == (
        "violations",
        0,
        1,
    )
    assert _boxes(top, index) == set()
    assert report["unrepaired"][0]["rule"] == "met1.area.1"


def test_die_bound_that_rejects_every_direction_leaves_the_violation_reported():
    """The chamfered fixture hard against all four die edges: every direction
    offers a well-shaped candidate and every one of them leaves the
    `DIEAREA`. No candidate may be drawn, and the violation is still
    reported with its real geometry."""
    layout, top, index = _layout(_CHAMFERED)

    report = _repair(layout, top, die_area_um=(0.0, 0.0, 0.2, 0.2))

    assert (report["status"], report["patches"], report["remaining"]) == (
        "violations",
        0,
        1,
    )
    (unrepaired,) = report["unrepaired"]
    assert unrepaired["rule"] == "met1.area.1"
    assert unrepaired["area_um2"] == pytest.approx(0.0396)
    assert unrepaired["threshold_um2"] == pytest.approx(0.083)
    assert unrepaired["bbox_um"] == [0.0, 0.0, 0.2, 0.2]
    assert _boxes(top, index) == set()
    assert kdb.Region(top.begin_shapes_rec(index)).merged().area() == 39_600
