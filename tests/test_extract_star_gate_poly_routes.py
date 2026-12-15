"""The current path between two resistor heads, end to end (issue #9918).

Second review of the dead-end rule. The first version clipped each poly
fragment to the bounding box of its non-gate ports and called everything
outside the box dead-end, which is wrong both ways on a route that is not a
straight strip: a U-shaped route leaves the box, so its growth was charged to
the gate legs and the heads' legs did not move; a head raised above the comb
puts a gate stub inside the box, so the stub's growth landed on the heads.
The rule is topological -- poly is dead-end when removing it disconnects no
two non-gate ports -- and these tests read the ``RGATE_t*`` cards the netlist
actually carries, which is what a simulator reads between the heads.

The fixture is `tests/test_extract_star_gate_poly_report.py`'s four-finger
sky130 comb with a second `res_generic_po` head on its left (8 um away).
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from test_extract_star_gate_poly_report import (
    LI,
    LI_LABEL,
    LICON,
    POLY,
    POLY_RES,
    _draw_left_route,
    _extract,
    _make_gate_lead_mos_layout,
    _net,
    _role_ohm,
    _two_head_report,
)

GAP = 8000  # dbu: the left head's distance from the comb, as reviewed
U_SHALLOW, U_DEEP = 4000, 24000  # dbu: how far the U goes up before it returns
RISE, STUB = 24000, 20000  # dbu: the raised head's lift and the stub's growth
LEAD = 20000  # dbu: how much longer the comb-to-head lead is made


def _emitted_head_ohm(report, heads: int = 2) -> float:
    """The sum of the ``RGATE_t*`` cards written for the GATE net's non-gate
    legs: the resistance the SPICE netlist puts between the two heads (or, with
    ``heads=1``, between the lone head and the star's hub)."""
    legs = {
        t["leg_net"] for t in _net(report, "GATE")["terminals"] if t["terminal"] != "G"
    }
    cards = [
        line.split()
        for line in Path(report["netlist_path"]).read_text().splitlines()
        if line.startswith("RGATE_t")
    ]
    found = [float(card[3]) for card in cards if card[1] in legs and card[2] == "GATE"]
    assert len(found) == heads
    return sum(found)


def _dead_end_ohm(report) -> float:
    return _net(report, "GATE")["integrity"]["poly_dominance"]["poly_dead_end_ohm"]


def test_u_shaped_route_between_the_heads_stays_in_series(tmp_path):
    """The only conductor between the heads is a 0.4 um poly U. Deepening it
    from 4 to 24 um adds ~100 squares of DC path between them, so the
    emitted head resistors must grow with it -- not stay put with the whole
    4.8 kohm charged to the gate legs."""
    shallow = _two_head_report(tmp_path, "u4", GAP, left_route_depth=U_SHALLOW)
    deep = _two_head_report(tmp_path, "u24", GAP, left_route_depth=U_DEEP)
    growth = _role_ohm(_net(deep, "GATE"), "poly") - _role_ohm(
        _net(shallow, "GATE"), "poly"
    )
    assert growth > 4000.0
    # The star weights the path over every leg, so the heads carry a share of
    # it, not all of it; the first version gave them none.
    assert _emitted_head_ohm(deep) - _emitted_head_ohm(shallow) > 0.5 * growth
    # None of the U is gate stub: the dead-end part of the term is the comb's.
    assert _dead_end_ohm(deep) == pytest.approx(_dead_end_ohm(shallow), rel=0.01)


def test_gate_stub_inside_a_raised_heads_span_leaves_the_path_alone(tmp_path):
    """The left head is raised 24 um and tied back to the strip by a vertical
    run, so the box of the heads' ports now spans the rightmost finger's top
    end. Growing that finger past the strap by 20 um is still a gate-only
    stub: the emitted head resistors must not move."""
    base = _two_head_report(tmp_path, "raised", GAP, left_head_rise=RISE)
    stub = _two_head_report(tmp_path, "raised_stub", GAP, STUB, left_head_rise=RISE)
    growth = _role_ohm(_net(stub, "GATE"), "poly") - _role_ohm(
        _net(base, "GATE"), "poly"
    )
    assert growth > 1000.0
    assert _emitted_head_ohm(stub) == pytest.approx(_emitted_head_ohm(base), rel=1e-9)
    assert _dead_end_ohm(stub) - _dead_end_ohm(base) == pytest.approx(growth, rel=1e-6)


def test_raised_head_run_is_path_not_stub(tmp_path):
    """The vertical run that raises the head is on the heads' path: lifting
    the head 24 um adds ~60 squares between them, and it must show in the
    emitted resistors rather than in the gate legs' dead-end."""
    flat = _two_head_report(tmp_path, "flat", GAP)
    raised = _two_head_report(tmp_path, "lifted", GAP, left_head_rise=RISE)
    growth = _role_ohm(_net(raised, "GATE"), "poly") - _role_ohm(
        _net(flat, "GATE"), "poly"
    )
    assert growth > 2000.0
    assert _emitted_head_ohm(raised) - _emitted_head_ohm(flat) > 0.5 * growth
    assert _dead_end_ohm(raised) == pytest.approx(_dead_end_ohm(flat), rel=0.01)


def test_gate_lead_from_the_comb_to_the_head_is_dead_end(tmp_path):
    """The poly lead that ties the comb to the resistor head carries no DC
    current, and it shares the head's mesh cell. Lengthening it by 20 um
    adds ~50 squares to the poly term and nothing to the backbone the head's
    leg is cut from. (The leg itself moves a little, 24.1 -> 25.4 ohm: the
    head really is 20 um farther from the gates, and the star weights legs by
    position. That is the star's own weighting, not poly leaking onto it.)"""
    base = _extract(tmp_path, _make_gate_lead_mos_layout(), "lead")
    long = _extract(
        tmp_path, _make_gate_lead_mos_layout(lead_extension=LEAD), "long_lead"
    )
    growth = _role_ohm(_net(long, "GATE"), "poly") - _role_ohm(
        _net(base, "GATE"), "poly"
    )
    assert growth > 2000.0
    assert _dead_end_ohm(long) - _dead_end_ohm(base) == pytest.approx(growth, rel=1e-6)

    def backbone(report):
        return _net(report, "GATE")["resistance_ohm"] - _dead_end_ohm(report)

    assert backbone(long) == pytest.approx(backbone(base), rel=1e-6)
    assert _emitted_head_ohm(long, 1) <= backbone(long)
    assert _emitted_head_ohm(long, 1) < 0.05 * growth


def _across_gate_layout(depth):
    """Join a second resistor head to the first gate finger below the active.

    Reaching the original head above the active requires crossing the channel.
    Only the depth of the U changes between extractions.
    """
    layout = _make_gate_lead_mos_layout()
    top = layout.top_cell()

    def box(layer, *coordinates):
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*coordinates))

    box(POLY, 450, -depth, 850, -100)
    box(POLY, -8000, -depth, 850, -depth + 400)
    box(POLY, -8000, -depth, -7600, -1000)
    box(POLY, -13000, -1400, -7600, -1000)
    box(POLY_RES, -12580, -1400, -8420, -1000)
    box(LICON, -8295, -1300, -8125, -1100)
    box(LICON, -12875, -1300, -12705, -1100)
    box(LI, -8420, -1450, -8000, -950)
    box(LI, -13040, -1450, -12580, -950)
    top.shapes(layout.layer(*LI_LABEL)).insert(
        kdb.Text("RBODY2", kdb.Trans(-12780, -1200))
    )
    return layout


def test_route_crossing_a_gate_channel_stays_in_series(tmp_path):
    shallow = _extract(tmp_path, _across_gate_layout(U_SHALLOW), "across_shallow")
    deep = _extract(tmp_path, _across_gate_layout(U_DEEP), "across_deep")
    growth = _role_ohm(_net(deep, "GATE"), "poly") - _role_ohm(
        _net(shallow, "GATE"), "poly"
    )
    assert growth > 4000.0
    assert _emitted_head_ohm(deep) - _emitted_head_ohm(shallow) > 0.5 * growth
    assert _dead_end_ohm(deep) == pytest.approx(_dead_end_ohm(shallow), rel=0.01)


def _poly_pin_layout(depth, *, stub_extension=0):
    layout = _make_gate_lead_mos_layout(stub_extension=stub_extension)
    top = layout.top_cell()
    for layer in (LICON, LI, LI_LABEL):
        shapes = top.shapes(layout.layer(*layer))
        for shape in list(shapes.each()):
            if 5200 < shape.bbox().center().x < 5620:
                shape.delete()

    def draw(layer, shape):
        top.shapes(layout.layer(*layer)).insert(shape)

    _draw_left_route(draw, -8000, 0, depth)
    draw((66, 5), kdb.Text("GATE", kdb.Trans(-7800, 1800)))  # sky130 poly.pin
    return layout


def test_poly_pin_to_resistor_head_stays_in_series(tmp_path):
    shallow = _extract(tmp_path, _poly_pin_layout(U_SHALLOW), "pin_shallow")
    deep = _extract(tmp_path, _poly_pin_layout(U_DEEP), "pin_deep")
    for report in (shallow, deep):
        subckt = next(
            line.split()
            for line in Path(report["netlist_path"]).read_text().splitlines()
            if line.startswith(".SUBCKT TOP ")
        )
        assert "GATE" in subckt[2:]

    growth = _role_ohm(_net(deep, "GATE"), "poly") - _role_ohm(
        _net(shallow, "GATE"), "poly"
    )
    assert growth > 4000.0
    assert _emitted_head_ohm(deep, 1) - _emitted_head_ohm(shallow, 1) > 0.4 * growth
    assert _dead_end_ohm(deep) == pytest.approx(_dead_end_ohm(shallow), rel=0.01)

    stub = _extract(tmp_path, _poly_pin_layout(U_DEEP, stub_extension=STUB), "pin_stub")
    assert _dead_end_ohm(stub) - _dead_end_ohm(deep) > 1000.0
    assert _emitted_head_ohm(stub, 1) == pytest.approx(_emitted_head_ohm(deep, 1))
