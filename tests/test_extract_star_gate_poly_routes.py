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

from klayout_tools.extract import run_extract
from test_extract import _draw_gf180mcu_nmos, _write_gds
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
STUB_SHORT, STUB_LONG = 4000, 24000  # dbu: the landing stub's two lengths
POLY_PIN = (66, 5)  # sky130 poly.pin


def _emitted_head_ohm(report, heads: int = 2, net: str = "GATE") -> float:
    """The sum of the cards written for ``net``'s non-gate legs: the
    resistance the SPICE netlist puts between the two heads (or, with
    ``heads=1``, between the lone head and the star's hub)."""
    legs = {
        t["leg_net"] for t in _net(report, net)["terminals"] if t["terminal"] != "G"
    }
    cards = [
        line.split()
        for line in Path(report["netlist_path"]).read_text().splitlines()
        if line.startswith("R")
    ]
    found = [float(card[3]) for card in cards if card[1] in legs and card[2] == net]
    assert len(found) == heads
    return sum(found)


def _dead_end_ohm(report, net: str = "GATE") -> float:
    return _net(report, net)["integrity"]["poly_dominance"]["poly_dead_end_ohm"]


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


def _jumpered_gate_lead_layout(height, *, heads=1, pin_on_comb=False):
    layout = _make_gate_lead_mos_layout(left_head_gap=GAP if heads == 2 else None)
    top = layout.top_cell()
    poly = top.shapes(layout.layer(*POLY))
    remaining = kdb.Region(poly) - kdb.Region(kdb.Box(4000, 1550, 5000, 2050))
    left_head = 400 - GAP
    if heads == 2:
        remaining -= kdb.Region(kdb.Box(left_head, 1550, 400, 2050))
    poly.clear()
    poly.insert(remaining)

    def box(layer, *coordinates):
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*coordinates))

    box(POLY, 4200, 1600, 4600, height)
    box(POLY, 4200, height - 400, 5400, height)
    box(POLY, 5000, 1600, 5400, height)
    box(LICON, 3730, 1715, 3900, 1885)
    box(LICON, 4315, 1715, 4485, 1885)
    box(LI, 3680, 1650, 4535, 1950)
    if heads == 2:
        # A fixed li1 path links the heads above the gate lead's jumper.
        box(LI, left_head - 310, 1800, left_head - 110, 2600)
        box(LI, left_head - 310, 2400, 5510, 2600)
        box(LI, 5310, 1800, 5510, 2600)
    if pin_on_comb:
        for shape in list(top.shapes(layout.layer(*LI_LABEL)).each()):
            if shape.text.string == "GATE":
                shape.delete()
        top.shapes(layout.layer(*POLY_PIN)).insert(
            kdb.Text("GATE", kdb.Trans(1500, 1800))
        )
    return layout


@pytest.mark.parametrize(("heads", "pin_on_comb"), [(1, False), (2, False), (1, True)])
def test_gate_lead_crossing_a_metal_jumper(tmp_path, heads, pin_on_comb):
    """The shared lead carries current only when the pin is on the comb."""
    shallow, deep = [
        _extract(
            tmp_path,
            _jumpered_gate_lead_layout(height, heads=heads, pin_on_comb=pin_on_comb),
            f"jumper_{height}",
        )
        for height in (U_SHALLOW, U_DEEP)
    ]
    growth = _role_ohm(_net(deep, "GATE"), "poly") - _role_ohm(
        _net(shallow, "GATE"), "poly"
    )
    assert growth > 4000.0
    near = _emitted_head_ohm(shallow, heads)
    far = _emitted_head_ohm(deep, heads)
    if pin_on_comb:
        assert far - near > 0.4 * growth
        assert _dead_end_ohm(deep) == pytest.approx(_dead_end_ohm(shallow), rel=0.01)
    else:
        assert far == pytest.approx(near, rel=1e-9)
        assert _dead_end_ohm(deep) - _dead_end_ohm(shallow) == pytest.approx(growth)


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
    draw(POLY_PIN, kdb.Text("GATE", kdb.Trans(-7800, 1800)))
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


def _driver_cell_layout(depth):
    """``_poly_pin_layout`` with its poly pin moved into a one-pin child cell,
    placed on the same poly. Extracted with ``--abstract-cells DRIVER`` the
    child's ``OUT`` is a subcircuit pin on the star's hub, not a top-level
    pin: the net's drive is a pin ``net.each_pin()`` does not list."""
    layout = _poly_pin_layout(depth)
    top = layout.top_cell()
    top.shapes(layout.layer(*POLY_PIN)).clear()
    child = layout.create_cell("DRIVER")
    child.shapes(layout.layer(*POLY)).insert(kdb.Box(-100, -100, 100, 100))
    child.shapes(layout.layer(*POLY_PIN)).insert(kdb.Text("OUT", kdb.Trans(0, 0)))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(-7800, 1800)))
    return layout


def _star(report):
    """The net that mixes gates with the resistor head (auto-named here)."""
    return next(
        n
        for n in report["parasitics"]["nets"]
        if any(t["terminal"] == "A" for t in n["terminals"])
    )


def test_abstract_cell_poly_pin_to_resistor_head_stays_in_series(tmp_path):
    """The path from an abstracted cell's poly pin to the resistor head is
    the only route the drive has. The cell's pin is a subcircuit pin, which
    ``net.each_pin()`` does not list and whose access point is not kept, so
    the classifier cannot say where the net is driven and keeps the measured
    poly in the star's shared budget: deepening the U must still raise the
    emitted resistor between the hub and the head."""
    options = {"abstract_cell_patterns": ("DRIVER",)}
    shallow = _extract(
        tmp_path, _driver_cell_layout(U_SHALLOW), "cell_shallow", **options
    )
    deep = _extract(tmp_path, _driver_cell_layout(U_DEEP), "cell_deep", **options)
    for report in (shallow, deep):
        netlist = Path(report["netlist_path"]).read_text().splitlines()
        assert any(line.startswith("XDRIVER_0 ") for line in netlist)
    near, far = _star(shallow), _star(deep)
    growth = _role_ohm(far, "poly") - _role_ohm(near, "poly")
    assert growth > 4000.0
    rise = _emitted_head_ohm(deep, 1, far["net"]) - _emitted_head_ohm(
        shallow, 1, near["net"]
    )
    assert rise > 0.4 * growth
    assert _dead_end_ohm(shallow, near["net"]) is None
    assert _dead_end_ohm(deep, far["net"]) is None


def _metal_resistor_layout(height):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    _draw_gf180mcu_nmos(top, layout, 0, "SRC", "DRN")
    shapes = {
        (30, 0): [
            kdb.Box(1300, 1100, 1700, height),
            kdb.Box(1300, height - 400, 8100, height),
            kdb.Box(7700, 1200, 8100, height),
        ],
        (33, 0): [kdb.Box(7790, 1300, 8010, 1520)],
        (34, 0): [kdb.Box(7600, 1000, 19600, 2000)],
        (110, 11): [kdb.Box(10600, 1000, 16600, 2000)],
        (30, 10): [kdb.Text("DRIVE", kdb.Trans(1500, 1200))],
        (34, 10): [kdb.Text("RB", kdb.Trans(18200, 1500))],
    }
    for layer, items in shapes.items():
        for item in items:
            top.shapes(layout.layer(*layer)).insert(item)
    return layout


def test_poly_contact_feeding_a_metal_resistor_stays_in_series(tmp_path):
    reports = []
    for height in (U_SHALLOW, U_DEEP):
        path = _write_gds(_metal_resistor_layout(height), tmp_path / f"{height}.gds")
        reports.append(
            run_extract(
                path,
                "gf180mcu",
                output=str(tmp_path / f"{height}.spice"),
                parasitics=True,
            )
        )
    shallow, deep = reports
    assert shallow["device_counts"]["rm1"] == deep["device_counts"]["rm1"] == 1
    near = _emitted_head_ohm(shallow, 1, "DRIVE")
    far = _emitted_head_ohm(deep, 1, "DRIVE")
    growth = _role_ohm(_net(deep, "DRIVE"), "poly") - _role_ohm(
        _net(shallow, "DRIVE"), "poly"
    )
    assert near > 100.0
    assert growth > 700.0
    assert far - near > 0.45 * growth


def _stub_landing_layout(extension, *, landing, label=None):
    """The default fixture with its rightmost finger's free end grown by
    ``extension`` and a li1 pad over its contact. The landing can add a
    second cut or a via to Metal1. ``label`` names the highest pad as a pin."""
    layout = _make_gate_lead_mos_layout(stub_extension=extension)
    top = layout.top_cell()
    x, y = 3350, 2000 + extension - 250
    cuts = top.shapes(layout.layer(*LICON))
    cuts.insert(kdb.Box(x - 85, y - 85, x + 85, y + 85))
    second_cut_offset = 340 if landing == "array" else 0
    if second_cut_offset:
        cuts.insert(kdb.Box(x - 85, y - 425, x + 85, y - 255))
    top.shapes(layout.layer(*LI)).insert(
        kdb.Box(x - 180, y - 180 - second_cut_offset, x + 180, y + 180)
    )
    label_layer = LI_LABEL
    if landing == "via":
        top.shapes(layout.layer(67, 44)).insert(kdb.Box(x - 85, y - 85, x + 85, y + 85))
        top.shapes(layout.layer(68, 20)).insert(
            kdb.Box(x - 180, y - 180, x + 180, y + 180)
        )
        label_layer = (68, 5)
    if label:
        top.shapes(layout.layer(*label_layer)).insert(kdb.Text(label, kdb.Trans(x, y)))
    return layout


@pytest.mark.parametrize("landing", ["single", "array", "via"])
def test_isolated_metal_landing_on_a_gate_stub_is_not_a_port(tmp_path, landing):
    """A contact and a pad that touch nothing else take no current, so the
    stub they sit on is gate-only however long it grows: the emitted resistor
    from the hub to the head must not move, and all of the stub's growth is
    dead-end -- the same dead-end term as the stub without the landing."""
    short = _extract(
        tmp_path, _stub_landing_layout(STUB_SHORT, landing=landing), "landing_short"
    )
    long = _extract(
        tmp_path, _stub_landing_layout(STUB_LONG, landing=landing), "landing_long"
    )
    bare = _extract(
        tmp_path, _make_gate_lead_mos_layout(stub_extension=STUB_LONG), "landing_bare"
    )
    growth = _role_ohm(_net(long, "GATE"), "poly") - _role_ohm(
        _net(short, "GATE"), "poly"
    )
    assert growth > 1000.0
    assert _emitted_head_ohm(long, 1) == pytest.approx(
        _emitted_head_ohm(short, 1), rel=1e-9
    )
    assert _dead_end_ohm(long) - _dead_end_ohm(short) == pytest.approx(growth, rel=1e-6)
    assert _dead_end_ohm(long) == pytest.approx(_dead_end_ohm(bare), rel=1e-9)


@pytest.mark.parametrize("landing", ["single", "array", "via"])
def test_pinned_metal_landing_on_a_gate_stub_stays_in_series(tmp_path, landing):
    """The same landing named as a pin is a drive: the stub now carries
    current between it and the head, so its growth must show in the head's
    emitted resistor rather than in the gate legs."""
    short = _extract(
        tmp_path,
        _stub_landing_layout(STUB_SHORT, landing=landing, label="GATE"),
        "pinned_short",
    )
    long = _extract(
        tmp_path,
        _stub_landing_layout(STUB_LONG, landing=landing, label="GATE"),
        "pinned_long",
    )
    growth = _role_ohm(_net(long, "GATE"), "poly") - _role_ohm(
        _net(short, "GATE"), "poly"
    )
    assert growth > 1000.0
    assert _emitted_head_ohm(long, 1) - _emitted_head_ohm(short, 1) > 0.4 * growth
    assert _dead_end_ohm(long) == pytest.approx(_dead_end_ohm(short), rel=0.01)
