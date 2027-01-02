"""The ASAP7 via-pad passes on large blocks (issue #11779): the placement
bound and its override, and repair costs that follow the neighbourhood."""

from __future__ import annotations

import random

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route_via_pad as via_pad
from klayout_tools.place_and_route_base import PlaceAndRouteError
from klayout_tools.place_and_route_request_checks import _validate_merge_options
from klayout_tools.place_and_route_via_index import ShapeGrid, TipMetal

LEF_TO_GDS = {"M1": (19, 0), "V1": (21, 0)}


def _run(layout, top, **kwargs):
    return via_pad.trim_via_pads(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7",
        lef_to_gds=LEF_TO_GDS,
        **kwargs,
    )


def _pads(count):
    """``count`` bare pads in one array, beside two routed tips 20 nm apart."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    metal = layout.layer(19, 0)
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    via.shapes(metal).insert(kdb.Box(-10, -10, 10, 10))
    pitch, none = kdb.Vector(100, 0), kdb.Vector(0, 0)
    top.insert(
        kdb.CellInstArray(via.cell_index(), kdb.Trans(0, 0), pitch, none, count, 1)
    )
    top.shapes(metal).insert(kdb.Box(0, 100, 60, 118))
    top.shapes(metal).insert(kdb.Box(80, 100, 140, 118))
    return layout, top


def test_block_above_the_default_bound_is_measured_and_can_be_opted_in():
    count = via_pad._MAX_VIA_PLACEMENTS + 1
    layout, top = _pads(count)

    skipped = _run(layout, top)
    assert skipped["status"] == "skipped"
    assert skipped["reason"] == (
        f"top-level via placement count {count} exceeds cap 100000; raise "
        "request.via_pad_max_placements to run the trim and M1 repairs"
    )
    assert "m1_landing_pairs_extended" not in skipped
    assert skipped["tip_check"]["status"] == "violations"
    assert skipped["tip_check"]["violations"] == 1

    raised = _run(layout, top, max_placements=count)
    assert raised["status"] == "clean" and raised["pads_left"] == 1
    assert raised["m1_landing_pairs_extended"] == 0
    assert raised["tip_check"] == skipped["tip_check"]


def test_bound_can_be_lowered():
    layout, top = _pads(3)
    assert _run(layout, top, max_placements=2)["status"] == "skipped"
    assert _run(layout, top, max_placements=3)["status"] == "clean"


@pytest.mark.parametrize("value", [None, 1, 1_000_000])
def test_request_bound_is_passed_to_the_merge(value):
    request = {"via_pad_max_placements": value, "output_dbu_um": 0.00025}
    assert _validate_merge_options(request) == {
        "output_dbu_um": 0.00025,
        "via_pad_max_placements": value,
    }


@pytest.mark.parametrize("value", [0, -1, 1.5, 200000.0, "200000", True])
def test_request_bound_must_be_a_positive_integer(value):
    with pytest.raises(PlaceAndRouteError, match="via_pad_max_placements"):
        _validate_merge_options({"via_pad_max_placements": value})


def _repairable_tiles(far_tiles):
    """One pad-pad and one pad-wire repair near the origin, plus ``far_tiles``
    copies of the same pads and cuts well away from them."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    metal, cut = layout.layer(19, 0), layout.layer(21, 0)
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    via.shapes(metal).insert(kdb.Box(-9, -11, 9, 11))
    via.shapes(cut).insert(kdb.Box(-9, -9, 9, 9))
    for tile in range(far_tiles + 1):
        y = tile * 2000
        for x in (0, 36, 400):
            top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(x, y)))
    top.shapes(metal).insert(kdb.Box(431, -9, 520, 9))
    return layout, top


def test_repair_comparisons_do_not_grow_with_the_block(monkeypatch):
    """The pad-side and contact tests once compared each trial with every pad
    side and cut in the block, so the pass cost was quadratic."""
    largest = []
    for far_tiles in (0, 50):
        layout, top = _repairable_tiles(far_tiles)
        sizes = {"sides": 0, "contacts": 0}
        overlap, interacting = kdb.Edges.__and__, kdb.Region.interacting

        def record_overlap(edges, other, sizes=sizes, overlap=overlap):
            sizes["sides"] = max(sizes["sides"], other.count())
            return overlap(edges, other)

        def record_interacting(region, other, *args, sizes=sizes, real=interacting):
            if isinstance(other, kdb.Region):
                sizes["contacts"] = max(sizes["contacts"], other.count())
            return real(region, other, *args)

        with monkeypatch.context() as patch:
            patch.setattr(kdb.Edges, "__and__", record_overlap)
            patch.setattr(kdb.Region, "interacting", record_interacting)
            report = _run(layout, top)
        assert report["m1_landing_pairs_extended"] == far_tiles + 1
        largest.append(sizes)
    assert largest[0] == largest[1]
    assert largest[0]["sides"] and largest[0]["contacts"]


@pytest.mark.parametrize(
    "rule, on_rail", [("M1.S.2", False), ("M1.S.2", True), ("M1.S.4", False)]
)
def test_wire_only_pairs_do_not_fetch_metal_for_notch_fills(monkeypatch, rule, on_rail):
    """A distant landing must not trigger a scan of the whole rail per tip."""
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    metal, cut = layout.layer(19, 0), layout.layer(21, 0)

    def box(*nm):
        return kdb.Box(*(4 * v for v in nm))

    # An eligible landing with its enclosure already complete.
    via.shapes(metal).insert(box(-9, -11, 9, 11))
    via.shapes(cut).insert(box(-9, -9, 9, 9))
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(-1000 * 4, 7 * 4)))
    wires = top.shapes(metal)
    wires.insert(box(-1009, -28, -991, 2))

    # Each tip faces the same long edge (S.2) or another narrow tip (S.4).
    count = 100
    row = box(0, 0, 54 * count, 18)
    if rule == "M1.S.2":
        wires.insert(row)
        if on_rail:
            # The pad shares the rail's top edge, outside every facing span.
            wires.insert(box(-991, 0, 0, 18))
    for i in range(count):
        x = 9 + 54 * i
        wires.insert(box(x, 40, x + 18, 94))
        if rule == "M1.S.4":
            wires.insert(box(x, -36, x + 18, 18))

    fetched = 0
    items = ShapeGrid.items

    def record(grid, search):
        nonlocal fetched
        polygons = items(grid, search)
        if search.touches(row):
            fetched += len(polygons)
        return polygons

    monkeypatch.setattr(ShapeGrid, "items", record)
    before = kdb.Region(top.begin_shapes_rec(metal)).merged()
    report = _run(layout, top)
    (entry,) = report["tip_check"]["rules"]
    assert (entry["rule"], entry["violations"], entry["via_pads"]) == (rule, count, 0)
    assert report["m1_landing_notches_filled"] == 0
    assert (before ^ kdb.Region(top.begin_shapes_rec(metal))).is_empty()
    assert fetched == 0


def test_grid_finds_what_a_full_scan_finds_through_edits():
    rng = random.Random(11779)
    grid, live = ShapeGrid(0.001), {}

    def box():
        x, y = rng.randrange(-40_000, 40_000), rng.randrange(-40_000, 40_000)
        # The long sides reach coarser grid levels, on either axis or both.
        width = rng.choice((0, 18, 250, 500, 60_000, 8_000_000))
        height = rng.choice((0, 18, 250, 3000, 8_000_000))
        return kdb.Box(x, y, x + width, y + height)

    for number in range(600):
        shape = box()
        live[grid.insert(shape, number)] = (shape, number)
        if number % 3 == 0:
            key = rng.choice(sorted(live))
            grid.remove(key)
            del live[key]
        probe = box()
        assert grid.touching(probe) == [
            (key, item) for key, (b, item) in sorted(live.items()) if b.touches(probe)
        ]
    # Edge and corner contact count, as for ``Shapes.each_touching``.
    edge = ShapeGrid(0.001)
    edge.insert(kdb.Box(0, 0, 250, 250), "a")
    assert edge.items(kdb.Box(250, 250, 300, 300)) == ["a"]
    assert edge.items(kdb.Box(251, 251, 300, 300)) == []


def test_tip_metal_cuts_top_shapes_and_leaves_placed_cells():
    layout = kdb.Layout()
    layout.dbu = 0.001
    metal = layout.layer(19, 0)
    top, cell = layout.create_cell("top"), layout.create_cell("STANDARD_CELL")
    cell.shapes(metal).insert(kdb.Box(0, 100, 50, 118))
    top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(1000, 0)))
    net = layout.properties_id([(1, "net")])
    path = top.shapes(metal).insert(kdb.Path([kdb.Point(0, 9), kdb.Point(200, 9)], 18))
    path.prop_id = net
    top.shapes(metal).insert(kdb.Text("note", 180, 9))
    state = TipMetal(kdb, layout, top, metal)

    assert state.placed_touching(kdb.Box(1050, 100, 1060, 118))
    assert not state.placed_touching(kdb.Box(0, 0, 200, 18))
    state.retract(kdb.Box(170, 0, 200, 18))
    assert state.nearby(kdb.Box(0, 0, 200, 18)).bbox() == kdb.Box(0, 0, 170, 18)
    assert state.nearby(kdb.Box(1000, 100, 1050, 118)).count() == 1
    pieces = [s for s in top.shapes(metal).each() if not s.is_text()]
    assert [(s.bbox(), s.prop_id) for s in pieces] == [(kdb.Box(0, 0, 170, 18), net)]
    # The retraction is visible to a second cut of the same piece.
    state.retract(kdb.Box(150, 0, 170, 18))
    assert state.nearby(kdb.Box(0, 0, 200, 18)).bbox() == kdb.Box(0, 0, 150, 18)
    assert [s.text.string for s in top.shapes(metal).each() if s.is_text()] == ["note"]


def test_trim_queries_fetch_pieces_of_a_long_rail(monkeypatch):
    """A row-long rail with cell stubs is one polygon; fetching all of it for
    every pad on it made the trim grow with the row length."""
    largest = []
    for stubs in (10, 400):
        layout = kdb.Layout()
        layout.dbu = 0.001
        metal = layout.layer(19, 0)
        top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
        via.shapes(metal).insert(kdb.Box(-9, -9, 9, 9))
        top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(500, 9)))
        top.shapes(metal).insert(kdb.Box(0, 0, stubs * 100, 18))
        for i in range(stubs):
            top.shapes(metal).insert(kdb.Box(i * 100, 18, i * 100 + 18, 40))
        fetched = []
        nearby = via_pad._nearby_wire

        def record(kdb_, wire, pad, fetched=fetched, nearby=nearby):
            found = nearby(kdb_, wire, pad)
            fetched.append(sum(p.num_points() for p in found.each()))
            return found

        with monkeypatch.context() as patch:
            patch.setattr(via_pad, "_nearby_wire", record)
            assert _run(layout, top)["pads_trimmed"] == 1
        largest.append(max(fetched))
    assert largest[0] == largest[1]


def _filed(grid):
    """How many bins hold an entry, summed over the grid's entries."""
    return sum(len(keys) for bins in grid._bins.values() for keys in bins.values())


@pytest.mark.parametrize("shape", ["sparse", "row", "column"])
def test_grid_files_a_large_box_in_a_bounded_number_of_bins(shape):
    """A thin L-shaped conductor has a box as large as its arms, and every edit
    removes and refiles it, so its bin count must not follow its empty area."""
    for arm in (1_000_000, 8_000_000, 64_000_000):
        width, height = {
            "sparse": (arm, arm),
            "row": (arm, 100),
            "column": (100, arm),
        }[shape]
        grid = ShapeGrid(0.001)
        key = grid.insert(kdb.Box(0, 0, width, height), "wire")
        assert 0 < _filed(grid) <= 64
        grid.remove(key)
        assert _filed(grid) == 0
        grid.insert(kdb.Box(0, 0, width, height), "wire")
        assert 0 < _filed(grid) <= 64
        assert grid.items(kdb.Box(width, height, width, height)) == ["wire"]


def test_grid_keeps_long_rails_apart_across_their_narrow_side():
    grid = ShapeGrid(0.001)
    for row in range(100):
        grid.insert(kdb.Box(0, row * 270, 8_000_000, row * 270 + 18), row)
    probe = kdb.Box(4_000_000, 50 * 270, 4_000_000, 50 * 270)
    sizes, bins = next(iter(grid._bins.items()))
    assert len(grid._bins) == 1
    assert len(bins[probe.left // sizes[0], probe.bottom // sizes[1]]) == 1
    assert grid.items(probe) == [50]


def test_trim_keeps_contact_with_an_oblique_macro_pin():
    """Trapezoid cutting rounds an oblique outline to the grid, which hid the
    pad's contact with this pin and let the shrink open the conductor."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    metal, cut = layout.layer(20, 0), layout.layer(21, 0)
    top, via = layout.create_cell("top"), layout.create_cell("VIA_12")
    outline = [(0, 0), (100, 0), (73, 60), (40, 64), (20, 95)]
    top.shapes(metal).insert(kdb.Polygon([kdb.Point(x, y) for x, y in outline]))
    via.shapes(metal).insert(kdb.Box(-14, -20, 14, 20))
    via.shapes(cut).insert(kdb.Box(-9, -9, 9, 9))
    top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(-11, 34)))

    def conductors():
        return kdb.Region(top.begin_shapes_rec(metal)).merged().count()

    assert conductors() == 1
    report = via_pad.trim_via_pads(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7",
        lef_to_gds={"M2": (20, 0), "V1": (21, 0)},
    )
    assert conductors() == 1
    assert report["pads_left"] == 1 and report["pads_shrunk"] == 0
