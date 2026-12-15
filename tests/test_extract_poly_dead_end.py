"""Which poly ohms of a net are a dead-end gate branch (issue #9918).

`klayout_tools.extract_poly_dead_end` decides, per poly fragment that touches
a gate channel, how much of the fragment's own square count lies outside the
box its non-gate ports span. These tests draw that geometry by hand -- a
10 um strap with gate fingers across it, a contact at one end and a resistor
body abutting the other -- and call the pure functions on `Region`s, so the
rule is pinned without an extraction run; `tests/test_extract_star_gate_poly_
report.py` runs the same shapes through `klt extract`.

Coordinates are dbu with ``DBU = 0.001`` um: the strap is 10 x 0.4 um.
"""

from __future__ import annotations

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools.extract_fragment_resistance import _region_n_squares
from klayout_tools.extract_poly_dead_end import (
    _non_gate_port_boxes,
    _through_squares,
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


def test_ports_are_the_contact_and_the_resistor_cut_not_the_gate_faces():
    fragment, channel, contacts, drawn = _geometry()
    boxes = _non_gate_port_boxes(fragment, channel, contacts, drawn)
    assert sorted((b.left, b.right) for b in boxes) == [(100, 300), (10000, 10000)]
    # The gate channels were cut out of the fingers, so the fragment has four
    # more cut faces inside the drawn poly: all of them are gate faces.
    all_cuts = fragment.edges().inside_part(drawn)
    assert all_cuts.count() > 1
    assert (all_cuts - channel.edges()).merged().count() == 1


def test_a_lone_port_has_no_through_path():
    """Without the contact the strap has one non-gate port (the resistor
    body): nothing joins it to anything, so every square is dead-end."""
    fragment, channel, contacts, drawn = _geometry(contact=False)
    main = _main(fragment)
    assert len(_non_gate_port_boxes(main, channel, contacts, drawn)) == 1
    assert _through_squares(main, DBU, channel, contacts, drawn) == 0.0


def test_the_through_path_is_the_strap_between_the_ports():
    fragment, channel, contacts, drawn = _geometry()
    main = _main(fragment)
    through = _through_squares(main, DBU, channel, contacts, drawn)
    # 9.9 um of 0.4 um strap between the contact's left edge and the body.
    assert through == pytest.approx(9.9 / 0.4, rel=0.05)
    assert through < _region_n_squares(main, DBU, contacts, drawn)


def test_a_gate_stub_does_not_move_the_through_path():
    """Lengthening a finger past the strap grows the whole fragment and none
    of the through path: the clip keeps the stub out of the measurement."""
    short = _geometry()
    long = _geometry(extra_poly=[kdb.Box(6000, 1400, 6500, 9400)])
    main_short, main_long = _main(short[0]), _main(long[0])
    assert _through_squares(main_long, DBU, *long[1:]) == _through_squares(
        main_short, DBU, *short[1:]
    )
    assert _region_n_squares(main_long, DBU, long[2], long[3]) > _region_n_squares(
        main_short, DBU, short[2], short[3]
    )


def test_poly_beyond_the_ports_is_dead_end_and_between_them_is_through():
    """Strap added on the far side of the contact is outside the ports' box
    and leaves the through path alone; moving the contact to the strap's new
    end puts the same strap between the ports, and it all becomes through."""
    short = _geometry()
    stretched = _geometry(extra_poly=[kdb.Box(-20000, 0, 0, 400)])
    main_short, main = _main(short[0]), _main(stretched[0])
    assert _through_squares(main, DBU, *stretched[1:]) == pytest.approx(
        _through_squares(main_short, DBU, *short[1:])
    )
    _, channel, _, drawn = stretched
    far_contact = kdb.Region(kdb.Box(-19900, 100, -19700, 300))
    moved = _through_squares(main, DBU, channel, far_contact, drawn)
    assert moved == pytest.approx(29.9 / 0.4, rel=0.05)


def _l2n(channel):
    """The one `LayoutToNetlist` call `poly_dead_end_ohm` makes."""
    return SimpleNamespace(polygons_of_net=lambda net, index: channel)


def _dead_end(built, geometry, *, sheet=SHEET_OHM, indices=(0,), squares=None):
    fragment, channel, contacts, drawn = geometry
    measured: list[float] = []
    total = _region_n_squares(fragment, DBU, contacts, drawn, measured)
    return poly_dead_end_ohm(
        _l2n(channel),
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
    through = _through_squares(_main(geometry[0]), DBU, *geometry[1:])
    assert len(measured) == 3  # the strap and the two cut-off finger endcaps
    # Everything but the through path: both endcaps, the fingers and the
    # strap's own ends. The poly that joins the contact to the body is kept.
    assert ohm == pytest.approx(sheet * (total - through))
    assert through > 0.0 and sheet * through < sheet * total - ohm + 1e-6


def test_dead_end_ohm_of_a_through_only_fragment_is_zero():
    """A fragment that touches a gate but whose ports' box covers all of it:
    nothing hangs outside, so the star keeps the plain split."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    fragment = kdb.Region(kdb.Box(0, 0, 10000, 400))
    channel = kdb.Region(kdb.Box(-300, 0, 0, 400))  # abutting: touches the gate
    drawn = (fragment + channel + kdb.Region(BODY)).merged()
    contacts = kdb.Region(kdb.Box(0, 100, 200, 300))  # flush with the strap's end
    ohm, _ = _dead_end(built, (fragment, channel, contacts, drawn))
    assert ohm == pytest.approx(0.0, abs=1.0)
    # Pulled in from the end, the 0.1 um left of the contact is outside the
    # ports' box: a quarter of a square of dead-end strap.
    contacts = kdb.Region(kdb.Box(100, 100, 300, 300))
    ohm, _ = _dead_end(built, (fragment, channel, contacts, drawn))
    assert ohm == pytest.approx(0.25 * SHEET_OHM, rel=0.02)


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
