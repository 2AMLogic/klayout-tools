"""Physical via connections and open landings on ownership-grouped SKY130 nets."""

import klayout.db as kdb
import pytest

from test_extract_resistance_graph_admission import (
    _isolated_source_islands,
    _net,
    _net_resistors,
    _network_run,
    _wide_parallel_fingers,
)
from test_extract_resistance_network_fingers import _cards, _parallel_fingers


@pytest.mark.parametrize("fingers", [1, 2], ids=["scalar", "multi_terminal"])
def test_unclaimed_landing_cannot_stand_in_for_a_capacitor(tmp_path, fingers):
    layout = _wide_parallel_fingers(fingers)
    top = layout.top_cell()
    top.shapes(layout.layer(67, 5)).clear()
    # The via stack connects the source bus to a MiM bottom plate. The open
    # MCON is on the same bus, away from the plate's actual connection.
    for layer in (67, 68, 69):
        top.shapes(layout.layer(layer, 44)).insert(kdb.Box(165, -985, 335, -815))
    for layer in (68, 69):
        top.shapes(layout.layer(layer, 20)).insert(kdb.Box(100, -1050, 400, -750))
    top.shapes(layout.layer(70, 20)).insert(kdb.Box(-100, -1100, 1500, 1100))
    top.shapes(layout.layer(89, 44)).insert(kdb.Box(100, -300, 1100, 700))
    top.shapes(layout.layer(67, 44)).insert(kdb.Box(165, -385, 335, -215))

    star_legs = []
    for cap in (64, fingers + 1):
        report, path = _network_run(
            tmp_path, f"mim_{cap}", layout, {"max_terminals": cap}
        )
        (net,) = [
            n
            for n in report["extraction"]["resistance_graph"]["nets"]
            if "via@0.2500,-0.3000" in n["terminals"]
        ]
        assert net["network"] == {
            "written": "legacy",
            "resistor_count": None,
            "fallback_reason": "terminal_mismatch",
        }
        if cap == fingers + 1:
            assert len(net["terminals"]) == cap
        cards = _cards(path)
        (bottom_plate,) = [c[1] for c in cards if c[0].startswith("C$")]
        endpoints = {bottom_plate, *(c[3] for c in cards if c[0].startswith("M$"))}
        star_legs.append(
            [c for c in cards if c[0].startswith("R") and c[1] in endpoints]
        )
    assert len(star_legs[0]) == fingers + 1
    assert star_legs[1] == star_legs[0]


def _stacked_source_layout():
    layout = _parallel_fingers()
    top = layout.top_cell()
    top.shapes(layout.layer(67, 44)).insert(kdb.Box(165, 165, 335, 335))
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(100, 100, 400, 400))
    return layout


def test_stacked_contact_preserves_the_pin_to_card_resistances(tmp_path):
    layout = _stacked_source_layout()
    reference, reference_path = _network_run(tmp_path, "raw", layout)
    report, path = _network_run(tmp_path, "grouped", layout, {"max_terminals": 3})
    assert len(_net(reference, "S")["terminals"]) == 5
    source = _net(report, "S")
    assert len(source["terminals"]) == 3
    assert source["network"]["written"] == "reduced"
    resistors = _net_resistors(reference_path, "S")
    assert len(resistors) == 2
    assert _net_resistors(path, "S") == pytest.approx(resistors, rel=1e-6)


def test_stacked_contact_preserves_the_over_cap_count(tmp_path):
    report, _ = _network_run(
        tmp_path, "count", _stacked_source_layout(), {"max_terminals": 2}
    )
    (diagnostic,) = _net(report, "S")["diagnostics"]
    assert diagnostic["detail"] == {
        "terminals": 3,
        "raw_terminals": 5,
        "adjusted_terminals": 3,
        "max_terminals": 2,
    }


@pytest.mark.parametrize("bridge", [True, False], ids=["metal_bridge", "separate_pads"])
def test_stacked_contacts_follow_physical_metal_between_islands(tmp_path, bridge):
    layout = _isolated_source_islands()
    top = layout.top_cell()
    for y in (250, 750):
        top.shapes(layout.layer(67, 44)).insert(kdb.Box(165, y - 85, 335, y + 85))
        top.shapes(layout.layer(68, 20)).insert(kdb.Box(100, y - 150, 400, y + 150))
    if bridge:
        top.shapes(layout.layer(68, 20)).insert(kdb.Box(100, 400, 400, 600))
    report, _ = _network_run(tmp_path, "islands", layout, {"max_terminals": 2})
    source = _net(report, "S")
    if bridge:
        assert source["terminals"] == ["device@0.2500,0.2500", "pin:S@0.2500,0.2500"]
        assert source["diagnostics"] == []
    else:
        (diagnostic,) = source["diagnostics"]
        assert diagnostic["detail"]["adjusted_terminals"] == 3
        assert source["network"]["fallback_reason"] == "graph_too_large"
