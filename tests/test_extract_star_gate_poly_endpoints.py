"""Non-gate endpoints reached through continuous poly in the lumped star."""

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_extract import _draw_gf180mcu_mos_cap, _draw_gf180mcu_nmos, _write_gds
from test_extract_star_gate_poly_report import (
    LI,
    LI_LABEL,
    LICON,
    _extract,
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
