"""Placed V1 landings and control geometries for the ASAP7 M1 repair."""

import shutil

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_enclosure import repair_m1_v1_enclosures
from klayout_tools.place_and_route_via_pad import trim_via_pads
from klayout_tools.place_and_route_via_tip import check_via_pad_tips
from klayout_tools.place_and_route_via_tip_repair import repair_m1_landing_pairs


def _pair(cell_name="VIA_VIA12", rotation=0):
    layout = kdb.Layout()
    layout.dbu = 0.001
    m1, v1 = layout.layer(19, 0), layout.layer(21, 0)
    top, via = layout.create_cell("top"), layout.create_cell(cell_name)
    via.shapes(m1).insert(kdb.Box(-9, -11, 9, 11))
    via.shapes(v1).insert(kdb.Box(-9, -9, 9, 9))
    transform = kdb.Trans(rotation, False, 0, 0)
    for x in (0, 36, 400):
        top.insert(kdb.CellInstArray(via.cell_index(), transform * kdb.Trans(x, 0)))
    return layout, top, via


def _region(layout, cell, layer):
    return kdb.Region(cell.begin_shapes_rec(layout.layer(layer, 0))).merged()


def _repair(layout, top):
    return trim_via_pads(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )


@pytest.mark.parametrize("rotation", [0, 1])
def test_repair_extends_only_the_two_placed_landings(rotation):
    layout, top, master = _pair(rotation=rotation)
    before, cuts = _region(layout, top, 19), _region(layout, top, 21)
    original = _region(layout, master, 19)
    assert (
        check_via_pad_tips(
            kdb,
            layout=layout,
            top_cell=top,
            variant="asap7A",
            lef_to_gds={"M1": (19, 0)},
        )["rules"][0]["rule"]
        == "M1.S.4"
    )
    report = _repair(layout, top)
    assert report["tip_check"]["violations"] == 0
    assert report["m1_landing_pairs_extended"] == 1
    after = _region(layout, top, 19)
    assert after.count() == before.count() == 3
    assert (before - after).is_empty()
    assert (after - before).area() == 2 * (37 - 22) * 18
    assert (_region(layout, master, 19) ^ original).is_empty()
    assert (_region(layout, top, 21) ^ cuts).is_empty()
    assert _repair(layout, top)["m1_landing_pairs_extended"] == 0


@pytest.mark.parametrize("side", [-1, 1])
def test_growth_avoids_contact_on_one_side(side):
    layout, top, _ = _pair()
    # A V0 just outside the original M1 cannot be connected by the edit.
    y = side * 14
    top.shapes(layout.layer(18, 0)).insert(kdb.Box(-4, y - 1, 4, y + 1))
    before = _region(layout, top, 19)
    assert _repair(layout, top)["m1_landing_pairs_extended"] == 1
    added = _region(layout, top, 19) - before
    assert added.interacting(_region(layout, top, 18)).is_empty()
    assert (added.bbox().top if side > 0 else -added.bbox().bottom) == -11


def test_obstructed_landing_keeps_diagnostic():
    layout, top, _ = _pair()
    for y in (-14, 14):
        top.shapes(layout.layer(18, 0)).insert(kdb.Box(-4, y - 1, 4, y + 1))
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["m1_landing_pairs_extended"] == 0
    assert report["tip_check"]["rules"][0]["rule"] == "M1.S.4"
    assert (_region(layout, top, 19) ^ before).is_empty()


def test_pad_free_wire_tips_stay_reported():
    layout, top, _ = _pair(cell_name="WIRE")
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["m1_landing_pairs_extended"] == 0
    assert report["tip_check"]["rules"][0]["via_pads"] == 0
    assert report["tip_check"]["rules"][0]["rule"] == "M1.S.4"
    assert (_region(layout, top, 19) ^ before).is_empty()


def test_growth_respects_spacing_to_neighboring_wire():
    layout, top, _ = _pair()
    top.shapes(layout.layer(19, 0)).insert(kdb.Box(-60, 40, 90, 60))
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    added = _region(layout, top, 19) - before
    assert not added.is_empty()
    # Growing up would trade M1.S.4 for tip-to-side M1.S.2 at the long wire.
    assert added.bbox().top == -11
    assert report["tip_check"]["violations"] == 0


def test_pad_covered_by_longer_wire_edge_keeps_diagnostic():
    layout, top, _ = _pair()
    # The 23 nm limiting edge overlaps the entire 22 nm landing side.
    top.shapes(layout.layer(19, 0)).insert(kdb.Box(-9, 10, 9, 12))
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["tip_check"]["rules"][0]["rule"] == "M1.S.4"
    assert report["tip_check"]["rules"][0]["via_pads"] == 1
    assert (_region(layout, top, 19) ^ before).is_empty()


def _mixed_pair(gap_nm, wire_nm, *, library=False, rotation=0, cut_inset=0):
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1 = layout.layer(19, 0), layout.layer(21, 0)
    via.shapes(m1).insert(kdb.Box(-36, -44, 36, 44))
    via.shapes(v1).insert(kdb.Box(-36 + cut_inset, -36, 36 - cut_inset, 36))
    transform = kdb.Trans(rotation, False, 0, 0)
    top.insert(kdb.CellInstArray(via.cell_index(), transform))
    x = 36 + 4 * gap_nm
    wire = kdb.Box(x, -2 * wire_nm, x + 400, 2 * wire_nm)
    if library:
        cell = layout.create_cell("STANDARD_CELL")
        cell.shapes(m1).insert(wire)
        top.insert(kdb.CellInstArray(cell.cell_index(), transform))
    else:
        top.shapes(m1).insert(wire.transformed(transform))
    return layout, top, via, wire.transformed(transform)


@pytest.mark.parametrize(
    ("gap", "width", "library", "rotation", "rule", "wire_grows"),
    [
        (22, 18, False, 0, "M1.S.4", True),
        (27, 18, False, 1, "M1.S.4", False),
        (22, 30, True, 0, "M1.S.5", True),
        (27, 30, True, 1, "M1.S.5", False),
    ],
)
def test_pad_wire_repair(gap, width, library, rotation, rule, wire_grows):
    layout, top, via, wire = _mixed_pair(gap, width, library=library, rotation=rotation)
    before, cuts = _region(layout, top, 19), _region(layout, top, 21)
    master = _region(layout, via, 19)
    check = check_via_pad_tips(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )
    assert any(row["rule"] == rule for row in check["rules"])
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    assert report["tip_check"]["violations"] == 0
    assert report["m1_landing_pad_wire_pairs_extended"] == 1
    assert report["m1_landing_pairs_extended"] == 0
    assert after.count() == before.count() == 2
    assert (before - after).is_empty()
    assert (after - before).interacting(cuts).is_empty()
    assert (cuts ^ _region(layout, top, 21)).is_empty()
    assert (master ^ _region(layout, via, 19)).is_empty()
    wire_growth = after.interacting(kdb.Region(wire)) - kdb.Region(wire)
    assert (not wire_growth.is_empty()) is wire_grows
    if library:
        local_wire = wire.transformed(kdb.Trans(rotation, False, 0, 0).inverted())
        original = _region(layout, layout.cell("STANDARD_CELL"), 19)
        assert (original ^ kdb.Region(local_wire)).is_empty()
    assert _repair(layout, top)["m1_landing_pad_wire_pairs_extended"] == 0


@pytest.mark.parametrize("obstruction", ["cuts", "conductors", "inset_cut"])
def test_unrepairable_pad_wire_keeps_geometry(obstruction):
    layout, top, _, _ = _mixed_pair(
        22, 18, cut_inset=4 if obstruction == "inset_cut" else 0
    )
    if obstruction != "inset_cut":
        layer = layout.layer(18 if obstruction == "cuts" else 19, 0)
        for y in (-48, 48):
            top.shapes(layer).insert(kdb.Box(-8, y - 2, 8, y + 2))
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["tip_check"]["violations"] > 0
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    # A bare pad is refused for carrying no route, not by the tip pair's
    # spacing: that is not the paired case, so the wire keeps its tip.
    assert report["m1_landing_wire_tips_retracted"] == 0
    assert (before ^ _region(layout, top, 19)).is_empty()


@pytest.mark.parametrize("gap", [22, 27])
@pytest.mark.parametrize("placement", ["nested", "v0", "multi_cut"])
def test_facing_via_pad_is_never_repaired_as_a_wire(gap, placement):
    layout, top, via, _ = _mixed_pair(gap, 18)
    m1 = layout.layer(19, 0)
    top.shapes(m1).clear()
    offset = kdb.Trans(72 + 4 * gap, 0)
    if placement == "nested":
        other = layout.create_cell("BLOCK")
        other.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans()))
    else:
        other = layout.create_cell("VIA_OTHER")
        other.shapes(m1).insert(kdb.Box(-36, -44, 36, 44))
        if placement == "v0":
            other.shapes(layout.layer(18, 0)).insert(kdb.Box(-36, -36, 36, 36))
        else:
            cuts = other.shapes(layout.layer(21, 0))
            cuts.insert(kdb.Box(-28, -36, -4, 36))
            cuts.insert(kdb.Box(4, -36, 28, 36))
    top.insert(kdb.CellInstArray(other.cell_index(), offset))
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    assert report["m1_landing_pairs_extended"] == 0
    assert (_region(layout, top, 19) ^ before).is_empty()
    assert report["tip_check"]["violations"] > 0


def test_pad_and_wire_can_extend_in_opposite_directions():
    layout, top, _, wire = _mixed_pair(22, 18)
    v0 = layout.layer(18, 0)
    for box in (kdb.Box(-36, 40, 36, 112), kdb.Box(124, -104, 196, -32)):
        top.shapes(v0).insert(box)
    before = _region(layout, top, 19)
    cuts = _region(layout, top, 18) + _region(layout, top, 21)
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    assert report["m1_landing_pad_wire_pairs_extended"] == 1
    assert report["tip_check"]["violations"] == 0
    assert after.count() == before.count() == 2
    assert (after - before).interacting(cuts).is_empty()
    assert after.interacting(kdb.Region(wire)).bbox().top > wire.top
    assert (after - after.interacting(kdb.Region(wire))).bbox().bottom < -44


def _side_pair(gap_nm, *, library=False, rotation=0):
    """A cut-flush V1 landing's short face against a long library-style edge.

    The pad is the ``_pair`` fixture's 18 x 22 nm ``VIA_VIA12`` landing; the
    neighbour's facing edge is a 100 nm side, so the pair is ``M1.S.2``
    (short vs long) rather than the ``S.4``/``S.5`` tip pairs.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1 = layout.layer(19, 0), layout.layer(21, 0)
    via.shapes(m1).insert(kdb.Box(-9, -11, 9, 11))
    via.shapes(v1).insert(kdb.Box(-9, -9, 9, 9))
    transform = kdb.Trans(rotation, False, 0, 0)
    top.insert(kdb.CellInstArray(via.cell_index(), transform))
    x = 9 + gap_nm
    side = kdb.Box(x, -50, x + 80, 50)
    if library:
        cell = layout.create_cell("STANDARD_CELL")
        cell.shapes(m1).insert(side)
        top.insert(kdb.CellInstArray(cell.cell_index(), transform))
    else:
        top.shapes(m1).insert(side.transformed(transform))
    return layout, top, via, side.transformed(transform)


@pytest.mark.parametrize(
    ("gap", "library", "rotation"),
    [(18, False, 0), (24, False, 0), (18, True, 0), (18, False, 1)],
)
def test_pad_side_repair(gap, library, rotation):
    layout, top, via, side = _side_pair(gap, library=library, rotation=rotation)
    before, cuts = _region(layout, top, 19), _region(layout, top, 21)
    master = _region(layout, via, 19)
    check = check_via_pad_tips(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )
    assert [(row["rule"], row["violations"]) for row in check["rules"]] == [
        ("M1.S.2", 1)
    ]
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    assert report["tip_check"]["violations"] == 0
    assert report["m1_landing_pad_wire_pairs_extended"] == 1
    assert report["m1_landing_pairs_extended"] == 0
    assert after.count() == before.count() == 2
    assert (before - after).is_empty()
    assert (after - before).interacting(cuts).is_empty()
    assert (cuts ^ _region(layout, top, 21)).is_empty()
    assert (master ^ _region(layout, via, 19)).is_empty()
    if library:
        local_side = side.transformed(kdb.Trans(rotation, False, 0, 0).inverted())
        original = _region(layout, layout.cell("STANDARD_CELL"), 19)
        assert (original ^ kdb.Region(local_side)).is_empty()
    assert _repair(layout, top)["m1_landing_pad_wire_pairs_extended"] == 0


@pytest.mark.parametrize("side", [-1, 1])
def test_side_growth_avoids_contact_on_one_side(side):
    layout, top, _, _ = _side_pair(18)
    # A V0 just outside the original M1 cannot be connected by the edit.
    y = side * 14
    top.shapes(layout.layer(18, 0)).insert(kdb.Box(-4, y - 1, 4, y + 1))
    before = _region(layout, top, 19)
    assert _repair(layout, top)["m1_landing_pad_wire_pairs_extended"] == 1
    added = _region(layout, top, 19) - before
    assert added.interacting(_region(layout, top, 18)).is_empty()
    assert (added.bbox().top if side > 0 else -added.bbox().bottom) == -11


def test_unrepairable_side_keeps_diagnostic():
    layout, top, _, _ = _side_pair(18)
    for y in (-14, 14):
        top.shapes(layout.layer(18, 0)).insert(kdb.Box(-4, y - 1, 4, y + 1))
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    assert report["tip_check"]["rules"][0]["rule"] == "M1.S.2"
    assert (_region(layout, top, 19) ^ before).is_empty()


def test_side_pair_on_a_pad_also_in_an_s4_pair_repairs_once():
    layout = kdb.Layout()
    layout.dbu = 0.001
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1 = layout.layer(19, 0), layout.layer(21, 0)
    via.shapes(m1).insert(kdb.Box(-9, -11, 9, 11))
    via.shapes(v1).insert(kdb.Box(-9, -9, 9, 9))
    for x in (0, 36):
        top.insert(kdb.CellInstArray(via.cell_index(), kdb.Trans(x, 0)))
    # The second pad's right edge is both an S.4 face to the first pad and an
    # S.2 face to the long side; the S.4 repair must resolve both at once.
    top.shapes(m1).insert(kdb.Box(63, -50, 143, 50))
    check = check_via_pad_tips(
        kdb, layout=layout, top_cell=top, variant="asap7A", lef_to_gds={"M1": (19, 0)}
    )
    assert {(row["rule"], row["violations"]) for row in check["rules"]} == {
        ("M1.S.4", 1),
        ("M1.S.2", 1),
    }
    report = _repair(layout, top)
    assert report["m1_landing_pairs_extended"] == 1
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    assert report["tip_check"]["violations"] == 0
    pad2 = _region(layout, top, 19).interacting(kdb.Region(kdb.Box(27, -11, 45, 11)))
    assert pad2.bbox().height() == 37


def test_successive_local_merges_preserve_whole_conductors():
    from klayout_tools.place_and_route_via_tip_repair import _merge_repair

    # Edits at opposite ends of a long wire must see each other's full conductor.
    metal = kdb.Region(kdb.Box(0, 0, 500, 10)) + kdb.Region(kdb.Box(0, 20, 10, 30))
    indexed = kdb.Shapes()
    indexed.insert(metal)
    for edit in (kdb.Box(0, 10, 10, 20), kdb.Box(490, 10, 500, 20)):
        extra = kdb.Region(edit)
        _merge_repair(kdb, indexed, extra)
        metal = (metal + extra).merged()
        actual = kdb.Region(indexed)
        assert actual.count() == metal.count()
        assert (actual ^ metal).is_empty()


@pytest.mark.parametrize(
    ("edit", "merged_count"),
    [
        # Shares only the x=30 edge with the conductor: zero overlap.
        (kdb.Box(10, 0, 30, 10), 2),
        # Shares only the corner point (30, 10) with the conductor.
        (kdb.Box(10, 10, 30, 20), 2),
    ],
    ids=["edge", "corner"],
)
def test_merge_repair_merges_conductor_that_only_touches_the_edit(edit, merged_count):
    from klayout_tools.place_and_route_via_tip_repair import _merge_repair

    # The neighbour lookup must be touch-inclusive: a conductor abutting the
    # edit's bounding box with no overlap still has to be re-merged with it.
    metal = kdb.Region(kdb.Box(30, 0, 40, 10)) + kdb.Region(kdb.Box(100, 0, 110, 10))
    indexed = kdb.Shapes()
    indexed.insert(metal)
    extra = kdb.Region(edit)
    _merge_repair(kdb, indexed, extra)
    reference = (metal + extra).merged()
    actual = kdb.Region(indexed)
    # The edit joins the touching conductor; the far one is left alone.
    assert reference.count() == merged_count
    # Count is the discriminating check: an unmerged abutting box covers the
    # same area, so the XOR below stays empty even if the conductor is skipped.
    assert actual.count() == reference.count()
    assert (actual ^ reference).is_empty()


#: The deck's own nominal dbu, so the paired fixture's 31 nm narrow-tip
#: threshold is an exact 124 dbu.
_PAIRED_DBU = 0.00025
_STACK = {"M1": (19, 0), "V1": (21, 0), "V0": (18, 0), "M2": (20, 0)}


def _nm_box(x1, y1, x2, y2):
    """A box in nm on the paired fixture's dbu."""
    per_nm = round(1 / _PAIRED_DBU / 1000)
    return kdb.Box(
        round(x1 * per_nm), round(y1 * per_nm), round(x2 * per_nm), round(y2 * per_nm)
    )


def _paired(
    *, rotation=0, mirror=False, gap=22, library=False, side=False, obstruction=None
):
    """The measured paired case of issue #9335: an 18 nm cut whose 22 nm
    cut-flush landing face looks at an 18 nm wire end across ``gap`` nm.

    The landing is ``_mixed_pair``'s ``VIA_VIA12`` pad with its route leaving
    to the left and M2 over the cut, so the packaged deck grades it. Both
    neighbouring M1 tracks are occupied at the facing wire's end, so that end
    cannot grow and neither add-only repair can clear the tip pair. ``side``
    faces the landing with a long wire's side instead and blocks the
    landing's own growth with V0s; ``obstruction`` puts a pin label, a V0 or
    a V1 on the wire's tip; ``library`` moves the facing wire into a placed
    cell.
    """
    layout = kdb.Layout()
    layout.dbu = _PAIRED_DBU
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1, m2 = layout.layer(19, 0), layout.layer(21, 0), layout.layer(20, 0)
    turn = kdb.Trans(rotation, mirror, 0, 0)
    via.shapes(m1).insert(_nm_box(-9, -11, 9, 11))
    via.shapes(v1).insert(_nm_box(-9, -9, 9, 9))
    top.insert(kdb.CellInstArray(via.cell_index(), turn))
    top.shapes(m2).insert(_nm_box(-14, -14, 14, 131).transformed(turn))
    for shape in ((-200, -9, -9, 9), (40, 27, 140, 45)):
        top.shapes(m1).insert(_nm_box(*shape).transformed(turn))
    if side:
        facing = _nm_box(9 + gap, -200, 27 + gap, 200)
        for y in (-15, 13):
            top.shapes(layout.layer(18, 0)).insert(
                _nm_box(-4, y, 4, y + 2).transformed(turn)
            )
    else:
        facing = _nm_box(9 + gap, -9, 131, 9)
        top.shapes(m1).insert(_nm_box(40, -45, 140, -27).transformed(turn))
    if library:
        cell = layout.create_cell("STANDARD_CELL")
        cell.shapes(m1).insert(facing)
        top.insert(kdb.CellInstArray(cell.cell_index(), turn))
    else:
        top.shapes(m1).insert(facing.transformed(turn))
    if obstruction == "pin":
        anchor = turn * _nm_box(9 + gap + 4, 0, 9 + gap + 4, 0).center()
        top.shapes(layout.layer(19, 251)).insert(kdb.Text("PIN", anchor.x, anchor.y))
    elif obstruction:
        layer = layout.layer(18 if obstruction == "V0" else 21, 0)
        top.shapes(layer).insert(
            _nm_box(9 + gap + 2, -9, 27 + gap, 9).transformed(turn)
        )
    return layout, top, via


def _nets(layout, top):
    """Every extracted net as the non-M1 objects it connects -- V0/V1 cuts and
    M2 by bbox, M1 labels by text -- plus its M1 conductor count, so a net
    whose M1 is reshaped compares equal while one that lost a connection does
    not."""
    l2n = kdb.LayoutToNetlist(top.name, layout.dbu)
    layers = {}
    for name, (layer, datatype) in _STACK.items():
        region = kdb.Region(
            top.begin_shapes_rec(layout.layer(layer, datatype))
        ).merged()
        layers[name] = (l2n.register(region, name), region)
        l2n.connect(region)
    labels = kdb.Texts(top.begin_shapes_rec(layout.layer(19, 251)))
    layers["pin"] = (l2n.register(labels, "pin"), labels)
    l2n.connect(layers["M1"][1], labels)
    for lower, upper in (("M1", "V1"), ("V1", "M2"), ("M1", "V0")):
        l2n.connect(layers[lower][1], layers[upper][1])
    l2n.extract_netlist()
    nets = []
    for net in l2n.netlist().circuit_by_name(top.name).each_net():
        members = []
        for name, (layer, _) in layers.items():
            shapes = kdb.Shapes()
            l2n.shapes_of_net(net, layer, False, shapes)
            if name == "M1":
                members.append(("M1", shapes.size()))
            else:
                members += [
                    (name, s.text.string if s.is_text() else str(s.bbox()))
                    for s in shapes.each()
                ]
        nets.append(sorted(members))
    return sorted(nets)


def test_both_add_only_repairs_refuse_the_paired_landing():
    layout, top, _ = _paired()
    before = _region(layout, top, 19)
    pairs = []
    # The tip repair leaves the landing-wire pair unresolved: the landing's
    # face alone only trades M1.S.4 for M1.S.2, and the end cannot grow.
    assert (
        repair_m1_landing_pairs(kdb, layout, top, {"M1": (19, 0)}, refused=pairs) == 0
    )
    # Every enclosure addition fails the local spacing check while the tip
    # pair sits in its window, although each meets the other guards.
    repaired, remaining, blocked = repair_m1_v1_enclosures(
        kdb, layout, top, {"M1": (19, 0)}
    )
    assert repaired == 0 and remaining == 1
    assert len(pairs) == len(blocked) == 1
    assert (_region(layout, top, 19) ^ before).is_empty()


@pytest.mark.parametrize(
    ("rotation", "mirror"), [(0, False), (1, False), (2, True), (3, True)]
)
def test_free_wire_tip_is_retracted_and_the_landing_recovers_its_enclosure(
    rotation, mirror
):
    layout, top, via = _paired(rotation=rotation, mirror=mirror)
    before, cuts = _region(layout, top, 19), _region(layout, top, 21)
    master = _region(layout, via, 19)
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    assert report["m1_landing_wire_tips_retracted"] == 1
    assert report["m1_landing_pairs_extended"] == 0
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    assert report["m1_v1_enclosures_repaired"] == 1
    assert report["m1_v1_enclosures_remaining"] == 0
    assert report["tip_check"]["violations"] == 0
    turn = kdb.Trans(rotation, mirror, 0, 0)
    # The wire gives up exactly the 9 nm that take the 22 nm gap to the 31 nm
    # narrow-tip minimum, and the enclosure pass then adds the landing's
    # missing 5 nm side: one 3 x 18 nm strip on the pad, clear of the wire.
    removed = _nm_box(31, -9, 40, 9).transformed(turn)
    assert ((before - after) ^ kdb.Region(removed)).is_empty()
    added = after - before
    assert added.area() == 3 * 18 * 16
    assert added.interacting(kdb.Region(removed)).is_empty()
    assert (_region(layout, top, 21) ^ cuts).is_empty()
    assert (_region(layout, via, 19) ^ master).is_empty()
    assert _repair(layout, top)["m1_landing_wire_tips_retracted"] == 0


def test_retraction_keeps_every_extracted_net():
    layout, top, _ = _paired()
    labels = layout.layer(19, 251)
    for name, x in (("NET", -100), ("OTHER", 80)):
        anchor = _nm_box(x, 0, x, 0).center()
        top.shapes(labels).insert(kdb.Text(name, anchor.x, anchor.y))
    before = _nets(layout, top)
    # The two neighbours, the facing wire's net and the landing's.
    assert [len(net) for net in before] == [1, 1, 4, 2]
    assert _repair(layout, top)["m1_landing_wire_tips_retracted"] == 1
    assert _nets(layout, top) == before
    # Control: cutting the landing's route separates its label from its cut.
    route = next(
        shape
        for shape in top.shapes(layout.layer(19, 0)).each()
        if shape.bbox() == _nm_box(-200, -9, -9, 9)
    )
    route.box = _nm_box(-200, -9, -150, 9)
    assert _nets(layout, top) != before


@pytest.mark.parametrize(
    ("rotation", "mirror"), [(0, False), (1, False), (2, True), (3, True)]
)
@pytest.mark.skipif(
    shutil.which("klayout") is None, reason="requires the KLayout binary"
)
def test_paired_landing_is_deck_clean_once_the_tip_is_retracted(
    tmp_path, rotation, mirror
):
    layout, top, _ = _paired(rotation=rotation, mirror=mirror)
    path = tmp_path / "paired.gds"

    def markers():
        layout.write(str(path))
        report = run_drc_klayout_engine(str(path), str(DECK_PATH))
        return sorted(
            (v["rule"], v["bbox"]["left"], v["bbox"]["bottom"])
            for v in report["violations"]
        )

    assert [rule for rule, *_ in markers()] == ["M1.S.4", "V1.M1.EN.1"]
    assert _repair(layout, top)["m1_landing_wire_tips_retracted"] == 1
    assert markers() == []


@pytest.mark.parametrize("obstruction", ["pin", "V0", "V1", "library"])
@pytest.mark.parametrize("rotation", [0, 1])
def test_wire_tip_that_carries_a_connection_is_never_retracted(obstruction, rotation):
    layout, top, via = _paired(
        rotation=rotation, library=obstruction == "library", obstruction=obstruction
    )
    before, master = _region(layout, top, 19), _region(layout, via, 19)
    report = _repair(layout, top)
    assert report["m1_landing_wire_tips_retracted"] == 0
    assert report["m1_v1_enclosures_repaired"] == 0
    assert report["m1_v1_enclosures_remaining"] == 1
    assert [
        (row["rule"], row["violations"]) for row in report["tip_check"]["rules"]
    ] == [("M1.S.4", 1)]
    assert (_region(layout, top, 19) ^ before).is_empty()
    assert (_region(layout, via, 19) ^ master).is_empty()


@pytest.mark.parametrize("rotation", [0, 1])
def test_wire_side_facing_a_blocked_landing_is_never_retracted(rotation):
    layout, top, _ = _paired(rotation=rotation, side=True)
    before = _region(layout, top, 19)
    report = _repair(layout, top)
    assert report["m1_landing_wire_tips_retracted"] == 0
    assert report["m1_landing_pad_wire_pairs_extended"] == 0
    assert report["m1_v1_enclosures_remaining"] == 1
    assert [
        (row["rule"], row["violations"]) for row in report["tip_check"]["rules"]
    ] == [("M1.S.2", 1)]
    assert (_region(layout, top, 19) ^ before).is_empty()


def test_strip_whose_removal_splits_a_conductor_is_not_a_free_tip():
    from klayout_tools.place_and_route_via_tip_repair import (
        _dangling,
        _protected_contacts,
        _whole_tip,
    )

    layout, top, _ = _paired()
    m1 = layout.layer(19, 0)
    protected = _protected_contacts(kdb, layout, top, layout.layer(21, 0))
    strip = _nm_box(31, -9, 40, 9)

    def conductor():
        nearby = kdb.Region(top.begin_shapes_rec(m1)).merged()
        facing = nearby.interacting(kdb.Region(strip))
        assert facing.count() == 1
        return facing, nearby

    facing, nearby = conductor()
    assert _dangling(kdb, top, m1, facing, strip, nearby, protected)
    assert _whole_tip(kdb, facing, strip, layout.dbu)
    # A second wire attached only inside the strip would be cut loose.
    top.shapes(m1).insert(_nm_box(31, 9, 38, 100))
    facing, nearby = conductor()
    assert _dangling(kdb, top, m1, facing, strip, nearby, protected)
    assert not _whole_tip(kdb, facing, strip, layout.dbu)


def test_retracted_wire_keeps_its_net_property():
    layout, top, _ = _paired()
    m1 = layout.layer(19, 0)
    wire = _nm_box(31, -9, 131, 9)
    shape = next(s for s in top.shapes(m1).each() if s.bbox() == wire)
    shape.set_property("net", "OTHER")
    assert _repair(layout, top)["m1_landing_wire_tips_retracted"] == 1
    shapes = {s.bbox(): s for s in top.shapes(m1).each()}
    assert shapes[_nm_box(40, -9, 131, 9)].property("net") == "OTHER"
    assert shapes[_nm_box(40, 27, 140, 45)].prop_id == 0


def test_retraction_counter_is_present_on_an_ordinary_asap7_repair():
    layout, top, _ = _pair()
    assert _repair(layout, top)["m1_landing_wire_tips_retracted"] == 0
    assert (
        trim_via_pads(
            kdb,
            layout=layout,
            top_cell=top,
            variant="sky130A",
            lef_to_gds={"M1": (19, 0)},
        ).get("m1_landing_wire_tips_retracted")
        is None
    )
