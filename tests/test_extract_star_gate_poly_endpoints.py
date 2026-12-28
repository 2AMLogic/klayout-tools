"""Non-gate endpoints reached through continuous poly in the lumped star."""

from collections import Counter
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_extract import _draw_gf180mcu_mos_cap, _draw_gf180mcu_nmos, _write_gds
from test_extract_star_gate_poly_report import (
    DIFF,
    LI,
    LI_LABEL,
    LICON,
    POLY,
    _extract,
    _make_gate_lead_mos_layout,
    _net,
    _role_ohm,
)
from test_extract_star_gate_poly_routes import (
    POLY_PIN,
    STUB,
    U_DEEP,
    U_SHALLOW,
    _dead_end_ohm,
    _emitted_head_ohm,
    _metal_resistor_layout,
    _poly_pin_layout,
)


def _well_pin_layout(depth, label_layer, *, stub_extension=0):
    layout = _poly_pin_layout(depth, stub_extension=stub_extension)
    top = layout.top_cell()
    top.shapes(layout.layer(*POLY_PIN)).clear()
    top.shapes(layout.layer(*LICON)).insert(kdb.Box(-7885, 1715, -7715, 1885))
    top.shapes(layout.layer(*LICON)).insert(kdb.Box(-9785, 1715, -9615, 1885))
    top.shapes(layout.layer(*LI)).insert(kdb.Box(-9900, 1550, -7590, 2050))
    top.shapes(layout.layer(65, 44)).insert(kdb.Box(-9950, 1500, -9450, 2100))
    top.shapes(layout.layer(64, 20)).insert(kdb.Box(-10400, 1100, -9000, 2500))
    # Place the well label away from the tap and li1 pad.
    x = -9700 if label_layer == LI_LABEL else -10200
    top.shapes(layout.layer(*label_layer)).insert(kdb.Text("GATE", kdb.Trans(x, 1800)))
    return layout


@pytest.mark.parametrize("depth", [U_SHALLOW, U_DEEP])
def test_well_pin_traces_through_the_tap_to_the_poly_route(tmp_path, depth):
    well = _extract(tmp_path, _well_pin_layout(depth, (64, 5)), "well")
    metal = _extract(tmp_path, _well_pin_layout(depth, LI_LABEL), "li1")
    assert _emitted_head_ohm(well, 1) == pytest.approx(_emitted_head_ohm(metal, 1))
    assert _emitted_head_ohm(well, 1) > (1000.0 if depth == U_SHALLOW else 3000.0)

    stub = _extract(
        tmp_path, _well_pin_layout(depth, (64, 5), stub_extension=STUB), "stub"
    )
    assert _dead_end_ohm(stub) - _dead_end_ohm(well) > 1000.0
    assert _emitted_head_ohm(stub, 1) == pytest.approx(_emitted_head_ohm(well, 1))


def _mos_cap_layout(height, *, stub_extension=0):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    _draw_gf180mcu_nmos(top, layout, 0, "SRC", "DRN")
    _draw_gf180mcu_mos_cap(top, layout, 10000, implant=(32, 0), nwell=True)
    for shape in list(top.shapes(layout.layer(34, 10)).each()):
        if shape.is_text() and shape.text.string == "G":
            shape.delete()
    top.shapes(layout.layer(30, 10)).insert(kdb.Text("DRIVE", kdb.Trans(1500, 1200)))
    poly = top.shapes(layout.layer(30, 0))
    poly.insert(kdb.Box(1300, 1150, 1700, height))
    poly.insert(kdb.Box(1300, height - 400, 11200, height))
    poly.insert(kdb.Box(10800, 2150, 11200, height))
    if stub_extension:
        poly.insert(kdb.Box(1300, -300 - stub_extension, 1700, -300))
    return layout


def _extract_mos_cap(tmp_path, name, height, *, stub_extension=0):
    layout = _mos_cap_layout(height, stub_extension=stub_extension)
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    return run_extract(
        path, "gf180mcu", output=str(tmp_path / f"{name}.spice"), parasitics=True
    )


def test_poly_route_to_a_mos_capacitor_plate_stays_in_series(tmp_path):
    shallow = _extract_mos_cap(tmp_path, "cap_short", U_SHALLOW)
    deep = _extract_mos_cap(tmp_path, "cap_long", U_DEEP)
    stub = _extract_mos_cap(tmp_path, "cap_stub", U_DEEP, stub_extension=STUB)
    for report in (shallow, deep, stub):
        assert report["device_counts"]["cap_nmos_03v3_b"] == 1
        assert {t["terminal"] for t in _net(report, "DRIVE")["terminals"]} == {"A", "G"}
    growth = _role_ohm(_net(deep, "DRIVE"), "poly") - _role_ohm(
        _net(shallow, "DRIVE"), "poly"
    )
    assert growth > 700.0
    assert (
        _emitted_head_ohm(deep, 1, "DRIVE") - _emitted_head_ohm(shallow, 1, "DRIVE")
        > 0.45 * growth
    )
    assert _dead_end_ohm(stub, "DRIVE") - _dead_end_ohm(deep, "DRIVE") > 300.0
    assert _emitted_head_ohm(stub, 1, "DRIVE") == pytest.approx(
        _emitted_head_ohm(deep, 1, "DRIVE")
    )


def _bridged_pin_layout(depth, bridge):
    layout = _poly_pin_layout(depth)
    top = layout.top_cell()
    top.shapes(layout.layer(*POLY_PIN)).clear()
    for x in (-7800, -9700, -12100):
        top.shapes(layout.layer(*LICON)).insert(kdb.Box(x - 85, 1715, x + 85, 1885))
    top.shapes(layout.layer(*LI)).insert(kdb.Box(-9900, 1550, -7590, 2050))
    top.shapes(layout.layer(*LI)).insert(kdb.Box(-12300, 1550, -11900, 2050))
    span = kdb.Box(-12400, 1400, -9400, 2200)
    if bridge == "diffusion":
        top.shapes(layout.layer(*DIFF)).insert(span)
    else:
        top.shapes(layout.layer(64, 20)).insert(span)
        for x in (-12100, -9700):
            top.shapes(layout.layer(65, 44)).insert(
                kdb.Box(x - 250, 1500, x + 250, 2100)
            )
    top.shapes(layout.layer(*LI_LABEL)).insert(
        kdb.Text("GATE", kdb.Trans(-12100, 1800))
    )
    return layout


def _diode_connected_layout(stub_extension):
    layout = _make_gate_lead_mos_layout(stub_extension=stub_extension)
    top = layout.top_cell()
    for shape in list(top.shapes(layout.layer(*LI_LABEL)).each()):
        if shape.is_text() and shape.text.string == "DRN":
            shape.delete()
    li = top.shapes(layout.layer(*LI))
    pads = kdb.Region(li) - kdb.Region(kdb.Box(1700, 1000, 2300, 1400))
    li.clear()
    li.insert(pads)
    for x in (1100, 2900):
        li.insert(kdb.Box(x - 160, 1100, x + 160, 1950))
        top.shapes(layout.layer(*LICON)).insert(kdb.Box(x - 85, 1715, x + 85, 1885))
    return layout


def _emitted_diode_load_head(report):
    terminals = _net(report, "GATE")["terminals"]
    assert Counter(t["terminal"] for t in terminals) == {"A": 1, "D": 2, "G": 4, "S": 2}
    (leg,) = [t["leg_net"] for t in terminals if t["terminal"] == "A"]
    (card,) = [
        line.split()
        for line in Path(report["netlist_path"]).read_text().splitlines()
        if line.startswith("RGATE_t") and line.split()[1] == leg
    ]
    return float(card[3])


def test_free_gate_finger_stays_off_the_head_with_disjoint_diffusion_pads(tmp_path):
    short = _extract(tmp_path, _diode_connected_layout(0), "diode_short")
    long = _extract(tmp_path, _diode_connected_layout(STUB), "diode_long")

    assert _emitted_diode_load_head(long) == pytest.approx(
        _emitted_diode_load_head(short)
    )
    growth = _role_ohm(_net(long, "GATE"), "poly") - _role_ohm(
        _net(short, "GATE"), "poly"
    )
    assert growth > 1000.0
    assert _dead_end_ohm(long) - _dead_end_ohm(short) == pytest.approx(growth)


def _diode_connected_array(extra_gates):
    layout = _make_gate_lead_mos_layout()
    top = layout.top_cell()

    def draw(layer, *coords):
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*coords))

    xs = [-3000 - 1500 * i for i in range(extra_gates)]
    draw(DIFF, xs[-1] - 500, 0, xs[0] + 1000, 1000)
    draw(LI, xs[-1] - 500, 1640, 5500, 1960)
    draw(LI, xs[-1] - 500, -400, 300, -130)
    draw(LICON, xs[-1] - 350, 150, xs[-1] - 180, 320)
    draw(LI, xs[-1] - 410, 80, xs[-1] - 110, 1850)
    for i, x in enumerate(xs):
        draw(POLY, x, -150, x + 500, 2000)
        draw(LICON, x + 160, 1715, x + 330, 1885)
        draw(LICON, x + 710, 150, x + 880, 320)
        bottom, top_y = (80, 1850) if i % 2 == 0 else (-300, 385)
        draw(LI, x + 650, bottom, x + 940, top_y)
    return layout


@pytest.mark.parametrize("extra_gates", [32, 64])
def test_diode_connected_array_reads_diffusion_once(tmp_path, monkeypatch, extra_gates):
    reads = Counter()
    polygons_of_net = kdb.LayoutToNetlist.polygons_of_net

    def count_diffusion_reads(l2n, net, layer, *args, **kwargs):
        role = l2n.layer_name(layer)
        if net.name == "GATE" and role.startswith(("nfet_sd", "pfet_sd")):
            reads[role] += 1
        return polygons_of_net(l2n, net, layer, *args, **kwargs)

    monkeypatch.setattr(kdb.LayoutToNetlist, "polygons_of_net", count_diffusion_reads)
    report = _extract(tmp_path, _diode_connected_array(extra_gates), "diode_array")
    dominance = _net(report, "GATE")["integrity"]["poly_dominance"]
    assert dominance["gate_terminal_count"] == extra_gates + 4
    assert dominance["non_gate_terminal_count"] == extra_gates + 1
    assert dominance["poly_dead_end_ohm"] > 0
    assert reads == {"nfet_sd": 1}


MET1, MCON = (68, 20), (67, 44)


def _strapped_diode_array(extra_gates):
    """The diode-connected array under a Metal1 strap that lands an mcon on
    every finger's li1 pad (issue #9943's fixture). Both merged straps grow
    with the array, and so does the grouping of the cuts under them."""
    layout = _diode_connected_array(extra_gates)
    top = layout.top_cell()
    xs = [-3000 - 1500 * i for i in range(extra_gates)]
    top.shapes(layout.layer(*MET1)).insert(kdb.Box(xs[-1] - 500, 1640, 5500, 1960))
    for x in xs:
        top.shapes(layout.layer(*MCON)).insert(kdb.Box(x + 160, 1715, x + 330, 1885))
    return layout


def test_metal_strap_over_the_diode_array_keeps_its_poly_classification(tmp_path):
    plain = _extract(tmp_path, _diode_connected_array(64), "array")
    strapped = _extract(tmp_path, _strapped_diode_array(64), "strapped_array")
    # The strap and its 64 mcons run parallel to the li1 they land on, so the
    # same gate poly is dead-end.
    assert _dead_end_ohm(strapped) == pytest.approx(_dead_end_ohm(plain), rel=1e-6)
    dominance = _net(strapped, "GATE")["integrity"]["poly_dominance"]
    assert dominance["gate_terminal_count"] == 68
    assert dominance["non_gate_terminal_count"] == 65
    assert _role_ohm(_net(strapped, "GATE"), "metal1") > 0


def _cut(layout, layer, box):
    shapes = layout.top_cell().shapes(layout.layer(*layer))
    kept = kdb.Region(shapes) - kdb.Region(box)
    shapes.clear()
    shapes.insert(kept)


def _gate_branch_loop_layout(height, *, second_contact=True, split_pads=False):
    """The comb is cut away from the resistor head and re-joined by an li1 bar
    that also takes a licon on the comb lead. A U of poly, ``height`` dbu
    tall, hangs off that lead; its far end takes the optional second licon
    onto the same bar. With ``split_pads`` the bar is cut between the two
    licons and the GATE pin moves to the comb's pad, so the U is the only
    conductor from the pin to the head."""
    layout = _make_gate_lead_mos_layout()
    top = layout.top_cell()
    _cut(layout, POLY, kdb.Box(4000, 1550, 5100, 2050))
    for box in (
        kdb.Box(3700, 1600, 4100, height),
        kdb.Box(3700, height - 400, 4900, height),
        kdb.Box(4500, 1600, 4900, height),
    ):
        top.shapes(layout.layer(*POLY)).insert(box)
    top.shapes(layout.layer(*LI)).insert(kdb.Box(3650, 1640, 5500, 1960))
    for x in (3900, 4700) if second_contact else (3900,):
        top.shapes(layout.layer(*LICON)).insert(kdb.Box(x - 85, 1715, x + 85, 1885))
    if split_pads:
        _cut(layout, LI, kdb.Box(4230, 1520, 4430, 2080))
        labels = top.shapes(layout.layer(*LI_LABEL))
        for shape in list(labels.each()):
            if shape.is_text() and shape.text.string == "GATE":
                shape.delete()
        labels.insert(kdb.Text("GATE", kdb.Trans(3900, 1800)))
    return layout


def _loop_head_ohms(tmp_path, name, **options):
    reports = [
        _extract(tmp_path, _gate_branch_loop_layout(h, **options), f"{name}_{h}")
        for h in (U_SHALLOW, U_DEEP)
    ]
    return [_emitted_head_ohm(report, 1) for report in reports], reports


def test_gate_branch_contacting_the_head_pad_twice_stays_off_the_head(tmp_path):
    (shallow, deep), (short, long) = _loop_head_ohms(tmp_path, "twice")
    assert deep == pytest.approx(shallow)
    # The common attachment is one port: a second licon onto it changes nothing.
    (once, _), _ = _loop_head_ohms(tmp_path, "once", second_contact=False)
    assert shallow == pytest.approx(once)
    growth = _role_ohm(_net(long, "GATE"), "poly") - _role_ohm(
        _net(short, "GATE"), "poly"
    )
    assert growth > 1000.0
    assert _dead_end_ohm(long) - _dead_end_ohm(short) == pytest.approx(growth)


def test_gate_branch_between_separate_pads_stays_in_series(tmp_path):
    (shallow, deep), _ = _loop_head_ohms(tmp_path, "split", split_pads=True)
    assert deep - shallow > 1000.0


@pytest.mark.parametrize("bridge", ["diffusion", "well"])
def test_poly_route_from_a_pin_across_two_contacted_pads(tmp_path, bridge):
    shallow, deep = [
        _extract(tmp_path, _bridged_pin_layout(depth, bridge), f"{bridge}_{depth}")
        for depth in (U_SHALLOW, U_DEEP)
    ]
    for report in (shallow, deep):
        dominance = _net(report, "GATE")["integrity"]["poly_dominance"]
        assert dominance["poly_dead_end_ohm"] is None
        assert (
            "connectivity for the split could not be established" in dominance["reason"]
        )
    growth = _role_ohm(_net(deep, "GATE"), "poly") - _role_ohm(
        _net(shallow, "GATE"), "poly"
    )
    assert growth > 4000
    assert _emitted_head_ohm(deep, 1) - _emitted_head_ohm(shallow, 1) > 0.4 * growth


def _mim_cap_layout(depth):
    layout = _metal_resistor_layout(depth)
    top = layout.top_cell()
    top.shapes(layout.layer(110, 11)).clear()  # remove Metal1 resistor
    for shape in list(top.shapes(layout.layer(34, 10)).each()):
        if shape.is_text() and shape.text.string == "RB":
            shape.delete()
    stack = kdb.Box(17500, 1100, 18000, 1700)
    for layer in (35, 36, 38, 42, 40):  # Via1 through Via3
        top.shapes(layout.layer(layer, 0)).insert(stack)
    top.shapes(layout.layer(46, 0)).insert(kdb.Box(16500, 500, 31000, 12500))
    for layer in ((75, 0), (117, 5), (117, 10)):  # FuseTop, CAP_MK, MIM_L_MK
        top.shapes(layout.layer(*layer)).insert(kdb.Box(19500, 1500, 29500, 11500))
    return layout


def test_poly_route_to_a_mim_bottom_plate_through_upper_metal(tmp_path):
    values = []
    for depth in (U_SHALLOW, U_DEEP):
        path = _write_gds(_mim_cap_layout(depth), tmp_path / f"mim_{depth}.gds")
        report = run_extract(
            path,
            "gf180mcu",
            output=str(tmp_path / f"mim_{depth}.spice"),
            parasitics=True,
        )
        assert _dead_end_ohm(report, "DRIVE") is None
        assert report["device_counts"]["cap_mim_2f0_m4m5_noshield"] == 1
        assert {t["terminal"] for t in _net(report, "DRIVE")["terminals"]} == {"A", "G"}
        values.append(
            (
                _emitted_head_ohm(report, 1, "DRIVE"),
                _role_ohm(_net(report, "DRIVE"), "poly"),
            )
        )
    (near, short_poly), (far, long_poly) = values
    assert long_poly - short_poly > 700
    assert far - near > 0.45 * (long_poly - short_poly)
