"""The paired ASAP7 V1 landing and wire-tip case (issue #9335).

Split out of ``test_place_and_route_via_tip_repair.py`` so that module stays
under the per-file size ratchet; the shared landing helpers come from it.
"""

import shutil

import klayout.db as kdb
import pytest

from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_via_enclosure import repair_m1_v1_enclosures
from klayout_tools.place_and_route_via_index import TipMetal
from klayout_tools.place_and_route_via_pad import trim_via_pads
from klayout_tools.place_and_route_via_tip_repair import repair_m1_landing_pairs
from test_place_and_route_via_tip_repair import _pair, _region, _repair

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

    The landing is the sibling module's ``_mixed_pair`` ``VIA_VIA12`` pad with
    its route leaving to the left and M2 over the cut, so the packaged deck
    grades it. Both neighbouring M1 tracks are occupied at the facing wire's
    end, so that end cannot grow and neither add-only repair can clear the tip
    pair. ``side`` faces the landing with a long wire's side instead and
    blocks the landing's own growth with V0s; ``obstruction`` puts a pin
    label, a V0 or a V1 on the wire's tip; ``library`` moves the facing wire
    into a placed cell.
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


def _overhead(rotation=0, mirror=False):
    """Issue #11085's regression fixture: the same landing with a free wire
    end 22 nm above it instead of a wire facing its right edge. The landing's
    2 nm right end is clear of the ``M1.S.4`` pair, so an enclosure guard
    relaxed in place would take that end and never retract the tip."""
    layout = kdb.Layout()
    layout.dbu = _PAIRED_DBU
    top, via = layout.create_cell("top"), layout.create_cell("VIA_VIA12")
    m1, v1, m2 = layout.layer(19, 0), layout.layer(21, 0), layout.layer(20, 0)
    turn = kdb.Trans(rotation, mirror, 0, 0)
    via.shapes(m1).insert(_nm_box(-9, -11, 9, 11))
    via.shapes(v1).insert(_nm_box(-9, -9, 9, 9))
    top.insert(kdb.CellInstArray(via.cell_index(), turn))
    top.shapes(m2).insert(_nm_box(-14, -14, 14, 14).transformed(turn))
    for shape in ((-200, -9, -9, 9), (-9, 33, 9, 200)):
        top.shapes(m1).insert(_nm_box(*shape).transformed(turn))
    return layout, top, via


@pytest.mark.parametrize(
    ("rotation", "mirror"), [(0, False), (1, False), (2, True), (3, True)]
)
def test_the_wire_tip_is_retracted_before_the_enclosure_guard_relaxes(rotation, mirror):
    """The relaxed enclosure guard is a fallback, never a replacement
    (issue #11085): run first, it repairs this landing and keeps ``M1.S.4``."""
    layout, top, via = _overhead(rotation, mirror)
    before, cuts = _region(layout, top, 19), _region(layout, top, 21)
    master = _region(layout, via, 19)
    report = _repair(layout, top)
    after = _region(layout, top, 19)
    assert report["m1_landing_wire_tips_retracted"] == 1
    assert report["m1_v1_enclosures_repaired"] == 1
    assert report["m1_v1_enclosures_remaining"] == 0
    assert report["tip_check"]["violations"] == 0
    turn = kdb.Trans(rotation, mirror, 0, 0)
    # The wire gives up the 9 nm that take the gap to the 31 nm minimum; the
    # strict enclosure pass then draws the first admissible enclosure box's
    # missing part: the 2 nm right end, or the 5 nm end in the mirrored
    # placements, which put the route on that box's 2 nm side.
    removed = kdb.Region(_nm_box(-9, 33, 9, 42).transformed(turn))
    added = kdb.Region(_nm_box(9, -9, 14 if mirror else 11, 9).transformed(turn))
    assert ((before - after) ^ removed).is_empty()
    assert ((after - before) ^ added).is_empty()
    assert (_region(layout, top, 21) ^ cuts).is_empty()
    assert (_region(layout, via, 19) ^ master).is_empty()
    assert _repair(layout, top)["m1_v1_enclosures_repaired"] == 0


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

    def dangling(facing, nearby):
        metal = TipMetal(kdb, layout, top, m1)
        return _dangling(kdb, metal, facing, strip, nearby, protected)

    facing, nearby = conductor()
    assert dangling(facing, nearby)
    assert _whole_tip(kdb, facing, strip, layout.dbu)
    # A second wire attached only inside the strip would be cut loose.
    top.shapes(m1).insert(_nm_box(31, 9, 38, 100))
    facing, nearby = conductor()
    assert dangling(facing, nearby)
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
