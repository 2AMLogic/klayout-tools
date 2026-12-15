"""Which poly ohms of a net are a dead-end gate branch (issue #9918).

`klayout_tools.extract_poly_dead_end` decides, per poly fragment that touches
a gate channel, how much of the fragment's own square count is poly that lies
on no path between two non-gate ports. These tests draw that geometry by
hand -- a 10 um strap with gate fingers across it, a contact at one end and a
resistor body abutting the other, and a 0.4 um inverted U between a contact
and a body -- and call the pure functions on `Region`s, so the rule is pinned
without an extraction run; `tests/test_extract_star_gate_poly_report.py` and
`tests/test_extract_star_gate_poly_routes.py` run the same shapes through
`klt extract`. The graph half of the rule is in
`tests/test_extract_poly_current_path.py`.

Coordinates are dbu with ``DBU = 0.001`` um: the strap is 10 x 0.4 um.
"""

from __future__ import annotations

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools import extract_poly_dead_end
from klayout_tools.extract_fragment_resistance import _region_n_squares
from klayout_tools.extract_graph_ports import PinSite
from klayout_tools.extract_poly_dead_end import (
    _leading_contacts,
    _non_gate_ports,
    poly_dead_end_ohm,
)
from test_extract_star_gate_poly import _mixed_circuit

DBU = 0.001
SHEET_OHM = 100.0
STRAP = kdb.Box(0, 0, 10000, 400)
BODY = kdb.Box(10000, 0, 16000, 400)  # a resistor body: drawn, cut out of the net
CONTACT = kdb.Box(100, 100, 300, 300)
# Two gate fingers cross the strap; the channel is the part of each over the
# active, below the strap, and it is subtracted from the net's poly.
FINGERS = (kdb.Box(2000, -1000, 2500, 1400), kdb.Box(6000, -1000, 6500, 1400))
CHANNELS = (kdb.Box(2000, -700, 2500, -300), kdb.Box(6000, -700, 6500, -300))


def _geometry(*, extra_poly=(), contact=True):
    """``(fragment, channel, contacts, drawn)``: the net's poly (strap and
    fingers minus the channels, plus ``extra_poly``), the channel region, the
    net's contact landings and the layout-wide drawn poly (which also holds
    the resistor body)."""
    net_poly = kdb.Region([STRAP, *FINGERS, *extra_poly])
    channel = kdb.Region(list(CHANNELS))
    fragment = (net_poly - channel).merged()
    # Read the shapes back: `drawn` must be one merged region whose interior
    # holds the cut faces, as `_drawn_region` builds it.
    drawn = (net_poly + kdb.Region(BODY)).merged()
    contacts = kdb.Region(CONTACT) if contact else kdb.Region()
    return fragment, channel, contacts, drawn


def _main(fragment):
    """The strap's own fragment. Each finger's channel also cuts its bottom
    endcap off as a fragment of its own: gate-touching, no ports, so all of
    it is dead-end."""
    return kdb.Region(max(fragment.each(), key=lambda polygon: polygon.area()))


def _through_squares(geometry):
    """How much measured poly stays on the mixed net's backbone, in squares."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    dead, (sheet, total, _) = _dead_end(built, geometry)
    assert dead is not None
    return total - dead / sheet


def test_ports_are_the_contact_and_the_resistor_cut_not_the_gate_faces():
    fragment, channel, contacts, drawn = _geometry()
    landings, faces = _non_gate_ports((fragment + channel).merged(), contacts, drawn)
    assert [(b.left, b.right) for b in landings] == [(100, 300)]
    assert [(b.left, b.right) for b in faces] == [(10000, 10000)]
    # The gate channels were cut out of the fingers, so the fragment has four
    # more cut faces inside the drawn poly: all of them are gate faces.
    all_cuts = fragment.edges().inside_part(drawn)
    assert all_cuts.count() > 1
    assert (all_cuts - channel.edges()).merged().count() == 1


def test_a_lone_port_has_no_through_path():
    """Without the contact the strap has one non-gate port (the resistor
    body): nothing joins it to anything, so every square is dead-end."""
    fragment, channel, contacts, drawn = _geometry(contact=False)
    component = (fragment + channel).merged()
    assert sum(map(len, _non_gate_ports(component, contacts, drawn))) == 1
    assert _through_squares((fragment, channel, contacts, drawn)) == pytest.approx(0.0)


def test_the_through_path_is_the_strap_between_the_ports():
    fragment, channel, contacts, drawn = _geometry()
    main = _main(fragment)
    through = _through_squares((fragment, channel, contacts, drawn))
    # The 10 x 0.4 um strap between the contact and the body: the fingers
    # across it are dead-end and are not in it.
    assert through == pytest.approx(10.0 / 0.4, rel=0.05)
    assert through < _region_n_squares(main, DBU, contacts, drawn)


def test_a_gate_stub_does_not_move_the_through_path():
    """Lengthening a finger past the strap grows the whole fragment and none
    of the through path: the stub is a branch off one cell of the strap."""
    short = _geometry()
    long = _geometry(extra_poly=[kdb.Box(6000, 1400, 6500, 9400)])
    main_short, main_long = _main(short[0]), _main(long[0])
    assert _through_squares(long) == pytest.approx(_through_squares(short))
    assert _region_n_squares(main_long, DBU, long[2], long[3]) > _region_n_squares(
        main_short, DBU, short[2], short[3]
    )


def _u_geometry(depth, *, stub=None, contact_y=100):
    """``(fragment, channel, contacts, drawn)`` of an inverted U of 0.4 um
    poly -- legs ``depth`` dbu tall joined by a bar -- with a contact on the
    left leg and a resistor body (drawn, not in the net's poly) under the
    right foot. By default the right leg crosses a gate. With ``stub`` the
    gate finger hangs into the U with its channel ``stub`` dbu below the bar.
    When the contact's bottom edge (``contact_y``) is at the top of the left
    leg, the ports' bounding box spans both the U and the finger."""
    legs = [kdb.Box(0, 0, 400, depth), kdb.Box(9600, 0, 10000, depth)]
    parts = [*legs, kdb.Box(0, depth - 400, 10000, depth)]
    if stub is None:
        channel = kdb.Region(kdb.Box(9600, 1000, 10000, 1400))
    else:
        tip = depth - 400 - stub
        parts.append(kdb.Box(4000, tip - 1000, 4500, depth - 400))
        channel = kdb.Region(kdb.Box(4000, tip - 700, 4500, tip - 300))
    net_poly = kdb.Region(parts)
    drawn = (net_poly + kdb.Region(kdb.Box(9600, -6000, 10000, 0))).merged()
    contact = kdb.Region(kdb.Box(100, contact_y, 300, contact_y + 200))
    return (net_poly - channel).merged(), channel, contact, drawn


def test_a_detour_between_the_ports_is_all_through_path():
    """The U goes up and comes back: the ports' bounding box is a sliver at
    its feet, but the only way between them is the whole U. Making it 20 um
    taller adds 40 um of 0.4 um poly, 100 squares, to the through path."""
    shallow, deep = _u_geometry(4000), _u_geometry(24000)
    through_shallow = _through_squares(shallow)
    through_deep = _through_squares(deep)
    assert through_deep - through_shallow == pytest.approx(100.0, rel=0.1)
    # Both measured pieces of the U lie on the path across the channel.
    whole = _region_n_squares(deep[0], DBU, deep[2], deep[3])
    assert through_deep == pytest.approx(whole, rel=0.05)


def test_a_gate_stub_inside_the_ports_span_is_dead_end():
    """With the contact at the top of the left leg the ports' bounding box
    spans the whole U, and the finger hanging from the bar sits inside it.
    It is still a branch off one cell of the path: growing it adds to the
    fragment and to none of the through path."""
    short = _u_geometry(24000, stub=1000, contact_y=23600)
    long = _u_geometry(24000, stub=9000, contact_y=23600)
    main_short, main_long = _main(short[0]), _main(long[0])
    through_short = _through_squares(short)
    assert _through_squares(long) == pytest.approx(through_short)
    assert _region_n_squares(main_long, DBU, long[2], long[3]) > _region_n_squares(
        main_short, DBU, short[2], short[3]
    )
    # The leg below the contact is a tail off the junction, dead-end too: the
    # path is the bar and the right leg, 10 + 24 um of 0.4 um poly.
    assert through_short == pytest.approx(34.0 / 0.4, rel=0.05)


def test_poly_beyond_the_ports_is_dead_end_and_between_them_is_through():
    """Strap added on the far side of the contact is a tail beyond the ports
    and leaves the through path alone -- though it shares the contact's mesh
    cell; moving the contact to the strap's new end puts the same strap
    between the ports, and it all becomes through."""
    short = _geometry()
    stretched = _geometry(extra_poly=[kdb.Box(-20000, 0, 0, 400)])
    assert _through_squares(stretched) == pytest.approx(_through_squares(short))
    fragment, channel, _, drawn = stretched
    far_contact = kdb.Region(kdb.Box(-19900, 100, -19700, 300))
    moved = _through_squares((fragment, channel, far_contact, drawn))
    assert moved == pytest.approx(29.9 / 0.4, rel=0.05)


def test_a_gate_lead_is_dead_end_however_long_it_grows():
    """The lead from a head back to the gate comb shares the head's mesh
    cell. It is a gate lead all the same: lengthening it leaves the through
    path, and so the head's leg, alone."""
    base, long = _geometry(), _geometry(extra_poly=[kdb.Box(-30000, 0, 0, 400)])
    through = _through_squares(base)
    assert _through_squares(long) == pytest.approx(through)


def test_a_branch_is_dead_end_until_a_port_is_moved_to_its_far_end():
    """A 9 um branch off the top of the strap leaves the through path alone
    while the ports are the contact and the body. Move the contact to the
    branch's far end and the branch is on the path -- and the strap left of
    it, now a tail off the junction, is not."""
    short = _geometry()
    branched = _geometry(extra_poly=[kdb.Box(5000, 400, 5400, 9400)])
    assert _through_squares(branched) == pytest.approx(_through_squares(short))
    fragment, channel, _, drawn = branched
    far_contact = kdb.Region(kdb.Box(5100, 9100, 5300, 9300))
    moved = _through_squares((fragment, channel, far_contact, drawn))
    assert moved == pytest.approx((9.0 + 5.0) / 0.4, rel=0.1)


def _l2n(channel, pin_labels=(), layers=None):
    """A stand-in ``LayoutToNetlist``: ``channel`` on layer 0, the poly label
    layer, and any ``layers`` ({name: net region}) the net also has."""
    texts = kdb.Texts()
    for label in pin_labels:
        texts.insert(label)
    named = layers or {}
    names = ["poly_label", *named]
    index = {name: i + 1 for i, name in enumerate(names)}
    regions = {index[name]: region for name, region in named.items()}
    return SimpleNamespace(
        polygons_of_net=lambda net, i: regions.get(i, channel),
        layer_names=lambda: names,
        layer_index=index.__getitem__,
        texts_of_net=lambda net, i, recursive: texts,
    )


def _dead_end(
    built,
    geometry,
    *,
    sheet=SHEET_OHM,
    indices=(0,),
    squares=None,
    pin_labels=(),
    layers=None,
):
    fragment, channel, contacts, drawn = geometry
    measured: list[float] = []
    total = _region_n_squares(fragment, DBU, contacts, drawn, measured)
    return poly_dead_end_ohm(
        _l2n(channel, pin_labels, layers),
        built.net,
        DBU,
        sheet,
        fragment,
        sheet * total,
        measured if squares is None else squares,
        indices,
        contacts,
        drawn,
    ), (sheet, total, measured)


def test_dead_end_ohm_is_the_fragment_outside_the_through_path():
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    geometry = _geometry()
    ohm, (sheet, total, measured) = _dead_end(built, geometry)
    # The retained strap runs from the contact at x=100 to the body at x=10000.
    through = (10000 - 100) / 400
    assert len(measured) == 3  # the strap and the two cut-off finger endcaps
    # Everything but the through path: both endcaps, the fingers and the
    # strap's own ends. The poly that joins the contact to the body is kept.
    assert ohm == pytest.approx(sheet * (total - through))
    assert through > 0.0 and sheet * through < sheet * total - ohm + 1e-6


@pytest.mark.parametrize(
    "pin_labels",
    [(), (kdb.Text("N", kdb.Trans(-1000, 200)),)],
    ids=["no matching label", "label off poly"],
)
def test_unresolved_exposed_pin_keeps_the_measured_poly(pin_labels):
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    built.net.cluster_id = 1
    geometry = _geometry(contact=False)
    assert _dead_end(built, geometry)[0] > 0.0

    pin = built.circuit.create_pin("N")
    built.circuit.connect_pin(pin, built.net)
    assert _dead_end(built, geometry, pin_labels=pin_labels)[0] == 0.0


def test_dead_end_ohm_of_a_through_only_fragment_is_zero():
    """A fragment that touches a gate but whose ports' span covers all of it:
    nothing hangs outside, so the star keeps the plain split."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    fragment = kdb.Region(kdb.Box(0, 0, 10000, 400))
    channel = kdb.Region(kdb.Box(-300, 0, 0, 400))  # abutting: touches the gate
    drawn = (fragment + channel + kdb.Region(BODY)).merged()
    contacts = kdb.Region(kdb.Box(0, 100, 200, 300))  # flush with the strap's end
    ohm, _ = _dead_end(built, (fragment, channel, contacts, drawn))
    assert ohm == pytest.approx(0.0, abs=1.0)
    # Pulled in from the end, the 0.1 um left of the contact is a tail beyond
    # the ports, in the same mesh cell: a quarter of a square of dead-end strap.
    contacts = kdb.Region(kdb.Box(100, 100, 300, 300))
    ohm, _ = _dead_end(built, (fragment, channel, contacts, drawn))
    assert ohm == pytest.approx(0.25 * SHEET_OHM, rel=0.02)


@pytest.mark.parametrize("channel_length", [1000, 4000])
def test_crossed_channel_adds_no_squares(channel_length):
    """Two end contacts span a channel in a 10 x 0.4 um strip."""
    drawn = kdb.Region(STRAP)
    channel = kdb.Region(kdb.Box(3000, 0, 3000 + channel_length, 400))
    measured = drawn - channel
    contacts = kdb.Region([kdb.Box(0, 0, 200, 400), kdb.Box(9800, 0, 10000, 400)])
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    dead, (_, total, _) = _dead_end(built, (measured, channel, contacts, drawn))
    assert dead == 0.0
    assert total == pytest.approx((10000 - channel_length) / 400)


def test_dead_end_ohm_of_a_detour_is_zero_and_of_its_stub_is_the_stub():
    """The U is path, the finger inside it is not: the dead-end part is the
    finger's own growth, whatever the U's depth."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    stub = _dead_end(built, _u_geometry(24000, stub=9000))[0]
    deeper = _dead_end(built, _u_geometry(34000, stub=9000))[0]
    shorter = _dead_end(built, _u_geometry(24000, stub=1000))[0]
    assert deeper == pytest.approx(stub, rel=0.01)
    assert stub > shorter > 0.0


def test_a_fragment_that_cannot_be_meshed_stays_on_the_backbone(monkeypatch):
    """Over the mesh-cell cap, or not Manhattan: no decomposition, so nothing
    is dropped -- the fragment's poly is not counted dead-end."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    geometry = _geometry()
    assert _dead_end(built, geometry)[0] > 0.0
    monkeypatch.setattr(extract_poly_dead_end, "_MAX_CELLS", 1)
    assert _dead_end(built, geometry)[0] == 0.0


def test_a_non_manhattan_fragment_stays_on_the_backbone():
    chamfered = kdb.Region(
        kdb.Polygon([(0, 0), (10000, 0), (10000, 400), (200, 400), (0, 200)])
    )
    channel = kdb.Region(kdb.Box(-300, 0, 0, 200))
    drawn = (chamfered + channel + kdb.Region(BODY)).merged()
    contacts = kdb.Region(kdb.Box(300, 100, 500, 300))
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    assert _dead_end(built, (chamfered, channel, contacts, drawn))[0] == 0.0


def test_a_fragment_that_touches_no_gate_is_never_dead_end():
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    fragment, channel, contacts, drawn = _geometry()
    elsewhere = kdb.Box(40000, 0, 60000, 400)  # a long poly lead, no gate near
    fragments = (fragment + kdb.Region(elsewhere)).merged()
    drawn = (drawn + kdb.Region(elsewhere)).merged()
    ohm, (_, _, measured) = _dead_end(built, (fragments, channel, contacts, drawn))
    alone, _ = _dead_end(built, (fragment, channel, contacts, drawn))
    assert len(measured) == 4  # the strap, two endcaps and the lead
    assert ohm == pytest.approx(alone)


@pytest.mark.parametrize(
    "terminals",
    [[("M", "G")], [("R", "A"), ("R", "B")], [("M", "D"), ("R", "A")]],
    ids=["all gates", "no gate", "no gate terminal"],
)
def test_no_answer_unless_the_net_mixes_gates_with_non_gates(terminals):
    built = _mixed_circuit(terminals)
    ohm, _ = _dead_end(built, _geometry())
    assert ohm is None


def test_no_answer_without_a_channel_or_with_misaligned_fragments():
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    fragment, _, contacts, drawn = _geometry()
    assert _dead_end(built, (fragment, kdb.Region(), contacts, drawn))[0] is None
    assert _dead_end(built, _geometry(), squares=[1.0, 2.0])[0] is None


def test_the_answer_never_exceeds_the_measured_poly_term():
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    fragment, channel, contacts, drawn = _geometry(contact=False)
    measured: list[float] = []
    total = _region_n_squares(fragment, DBU, contacts, drawn, measured)
    # A role term smaller than the squares say (a replaced total): capped.
    ohm = poly_dead_end_ohm(
        _l2n(channel),
        built.net,
        DBU,
        SHEET_OHM,
        fragment,
        0.5 * SHEET_OHM * total,
        measured,
        (0,),
        contacts,
        drawn,
    )
    assert ohm == pytest.approx(0.5 * SHEET_OHM * total)


CUT_A, CUT_B = kdb.Box(0, 0, 200, 200), kdb.Box(500, 0, 700, 200)
PAD_A, PAD_B = kdb.Box(-100, -100, 300, 300), kdb.Box(400, -100, 800, 300)
WIDE_PAD = kdb.Box(-100, -100, 800, 300)
VIA_ON_A = kdb.Box(220, 20, 280, 80)
PIN_ON_A = PinSite("N", "metal0", 100, 250)


def _metal_l2n(metal, via=None):
    layers = {"metal0": kdb.Region(metal)}
    if via is not None:
        layers["via0"] = kdb.Region(via)
    return _l2n(kdb.Region(), layers=layers)


@pytest.mark.parametrize(
    ("metal", "cuts", "via", "sites", "kept"),
    [
        ([PAD_A], [CUT_A], [], (), []),
        ([], [CUT_A], [], (), []),
        ([WIDE_PAD], [CUT_A, CUT_B], [], (), [CUT_A, CUT_B]),
        ([PAD_A], [CUT_A], [VIA_ON_A], (), [CUT_A]),
        ([PAD_A], [CUT_A], [], (PIN_ON_A,), [CUT_A]),
        ([PAD_A], [CUT_A], [], (PinSite("N", "metal0", 900, 900),), []),
        ([PAD_A], [CUT_A], [], (PinSite("N", "metal1", 100, 250),), []),
        (
            [PAD_A, PAD_B],
            [CUT_A, CUT_B],
            [],
            (PinSite("N", "metal0", 600, 250),),
            [CUT_B],
        ),
    ],
    ids=[
        "pad that ends there",
        "cut with no metal",
        "two cuts on one pad",
        "via on the pad",
        "pin label on the pad",
        "pin label off the pad",
        "pin on the level above, no via",
        "only the pinned pad of two",
    ],
)
def test_a_contact_is_a_port_only_if_its_metal_leads_on(metal, cuts, via, sites, kept):
    l2n = _metal_l2n(metal, via or None)
    leading = _leading_contacts(l2n, None, kdb.Region(cuts), sites)
    assert sorted(p.bbox().left for p in leading.each()) == [b.left for b in kept]


def test_every_contact_stays_a_port_when_the_metal_cannot_be_followed():
    contacts = kdb.Region(CUT_A)
    no_metal = _l2n(kdb.Region())  # a deck whose first metal level is not registered
    assert _leading_contacts(no_metal, None, contacts, ()) is contacts
    assert _leading_contacts(_metal_l2n(PAD_A), None, None, ()) is None


def _stub_geometry(*, far_via):
    """The strap with an 8 um stub off its second finger, a contact at the
    stub's free end, and pads: the strap's contact leads on through a via; the
    stub's pad carries a via only if ``far_via``."""
    stub = kdb.Box(6000, 1400, 6500, 9400)
    far = kdb.Box(6150, 9100, 6350, 9300)
    geometry = _geometry(extra_poly=[stub])
    contacts = geometry[2] + kdb.Region(far)
    metal = kdb.Region([kdb.Box(50, 50, 350, 350), kdb.Box(6100, 9050, 6400, 9350)])
    vias = [kdb.Box(100, 100, 300, 300)]
    vias += [kdb.Box(6150, 9100, 6350, 9300)] if far_via else []
    layers = {"metal0": metal, "via0": kdb.Region(vias)}
    return (geometry[0], geometry[1], contacts, geometry[3]), layers


def test_a_pad_that_ends_on_a_stub_does_not_make_the_stub_a_path():
    """The stub's contact is a port only if its metal goes on: with an
    isolated pad the stub is dead-end, exactly as with no contact at all; with
    a via on the pad it is the way to the far contact, and its 8 um at 0.5 um
    wide (16 squares) leave the dead-end term."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    bare = _dead_end(built, _geometry(extra_poly=[kdb.Box(6000, 1400, 6500, 9400)]))[0]
    geometry, layers = _stub_geometry(far_via=False)
    isolated = _dead_end(built, geometry, layers=layers)[0]
    geometry, layers = _stub_geometry(far_via=True)
    connected = _dead_end(built, geometry, layers=layers)[0]
    assert isolated == pytest.approx(bare, rel=1e-9)
    assert isolated - connected > 16 * SHEET_OHM


def test_a_net_wired_to_an_abstracted_cells_pin_keeps_the_measured_poly():
    """A subcircuit pin is not in ``net.each_pin()`` and its access point is
    not recorded, so the classifier cannot tell which poly it drives."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    geometry = _geometry()
    assert _dead_end(built, geometry)[0] > 0.0

    driver = kdb.Circuit()
    driver.name = "DRIVER"
    pin = driver.create_pin("OUT")
    driver.connect_pin(pin, driver.create_net("OUT"))
    built.netlist.add(driver)
    built.circuit.create_subcircuit(driver, "X0").connect_pin(pin.id(), built.net)
    built.driver = driver  # KLayout owns the C++ circuit: keep the wrapper alive
    assert built.net.subcircuit_pin_count() == 1
    assert _dead_end(built, geometry)[0] == 0.0
