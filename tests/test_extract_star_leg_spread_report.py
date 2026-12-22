"""Lumped-star leg-resistance spread, report level (issue #9407).

Companion to `tests/test_extract_star_leg_spread.py`, which pins the pure
helper. Here the check runs where it ships: after `_inject_parasitics` on
an in-memory current mirror (no GDS deck needed), and end to end on a
three-NMOS sky130 fixture shaped like `_make_series_nmos_layout` in
`tests/test_extract.py`, with the sources strapped to one VGND rail at
unequal spacing so the star hands them unequal legs.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitic_body import parse_parasitic_variants
from klayout_tools.extract_star_leg_spread import (
    LEG_RESISTANCE_SPREAD_RATIO,
    attach_star_leg_spread,
    format_star_leg_spread_warning,
)
from test_extract import _make_inverter_layout, _write_gds
from test_extract_star_leg_spread import _Circuit

# ---------------------------------------------------------------------------
# `_inject_parasitics` level: an in-memory current mirror
# ---------------------------------------------------------------------------


def _mirror_circuit(*, body_on_net: bool):
    """Two identical `nfet` devices 10 um apart whose sources share net `N`
    -- the issue's current-mirror shared source net. With ``body_on_net``,
    M1's body terminal also lands on `N`, which puts the net's terminal
    centroid off the two sources' midpoint and so hands them unequal star
    weights; without it the two sources are symmetric and get equal legs.
    The ground net is created first: hand-built nets all share `cluster_id`
    0, and `_inject_parasitics` resolves that id to the last net created."""
    built = _Circuit()
    ground = built.circuit.create_net("0")
    net = built.circuit.create_net("N")
    nfet = kdb.DeviceClassMOS4Transistor()
    nfet.name = "nfet"
    built.netlist.add(nfet)
    for name, x in (("M1", 0.0), ("M2", 10.0)):
        device = built.circuit.create_device(nfet, name)
        device.trans = kdb.DCplxTrans(x, 0)
        device.set_parameter("W", 1.0)
        device.set_parameter("L", 0.15)
        device.connect_terminal("S", net)
        device.connect_terminal("G", ground)
        device.connect_terminal("D", ground)
        device.connect_terminal("B", net if body_on_net and name == "M1" else ground)
    return built, net


def _inject(built, net, **kwargs):
    from klayout_tools.extract_parasitics import _inject_parasitics

    report = _inject_parasitics(
        kdb,
        built.circuit,
        [
            {
                "net_id": net.cluster_id,
                "net": "N",
                "resistance_ohm": 100.0,
                "capacitance_ff": 2.0,
            }
        ],
        [],
        "0",
        **kwargs,
    )
    warnings = []
    attach_star_leg_spread(report, warnings, built.circuit)
    return report, warnings


def test_inject_mirror_shared_source_with_body_tie_is_flagged():
    report, warnings = _inject(*_mirror_circuit(body_on_net=True))
    (record,) = report["leg_resistance_spread"]
    assert record["net"] == "N"
    assert record["net_id"] == report["nets"][0]["net_id"]
    assert record["group"] == {
        "model": "nfet",
        "w_um": 1.0,
        "l_um": 0.15,
        "terminal": "S",
    }
    assert [(t["device"], t["terminal"]) for t in record["terminals"]] == [
        ("M1", "S"),
        ("M2", "S"),
    ]
    legs = {
        (t["device"], t["terminal"]): t["resistance_ohm"]
        for t in report["nets"][0]["terminals"]
    }
    assert legs[("M1", "S")] == pytest.approx(25.0, abs=1e-4)
    assert legs[("M2", "S")] == pytest.approx(50.0, abs=1e-4)
    assert legs[("M1", "B")] == pytest.approx(25.0, abs=1e-4)
    assert record["min_resistance_ohm"] == legs[("M1", "S")]
    assert record["max_resistance_ohm"] == legs[("M2", "S")]
    assert record["ratio"] == 2.0
    assert warnings == [format_star_leg_spread_warning(record)]
    assert "--distributed-rc --critical-net 'N'" in warnings[0]


def test_inject_symmetric_mirror_is_not_flagged():
    report, warnings = _inject(*_mirror_circuit(body_on_net=False))
    assert "leg_resistance_spread" not in report
    assert warnings == []


def test_inject_distributed_rc_mirror_net_is_not_flagged():
    report, warnings = _inject(
        *_mirror_circuit(body_on_net=True), distributed_rc_nets=frozenset({"N"})
    )
    assert report["nets"][0]["rc_model"] == "distributed"
    assert "leg_resistance_spread" not in report
    assert warnings == []


def test_inject_drop_r_mirror_net_is_not_flagged():
    report, warnings = _inject(
        *_mirror_circuit(body_on_net=True),
        variants=parse_parasitic_variants(["drop-r:*"], ValueError),
    )
    assert all(t["resistance_ohm"] == 0.0 for t in report["nets"][0]["terminals"])
    assert "leg_resistance_spread" not in report
    assert warnings == []


# ---------------------------------------------------------------------------
# End to end on the sky130 deck
# ---------------------------------------------------------------------------


def _make_mirror_layout(top_name: str = "TOP") -> kdb.Layout:
    """Three identical sky130 NMOS in a row at unequal x spacing (0, 6 um,
    16 um), each shaped like `_make_series_nmos_layout`'s T1, with their
    source pads strapped to one VGND li1 rail routed below them -- the
    shared source net of a current mirror. No tap is drawn, so every body
    takes the substrate-global fallback and VGND carries exactly the three
    `S` terminals."""
    layout = kdb.Layout()
    top = layout.create_cell(top_name)

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    placements = ((0, "A1", "Y1"), (6000, "A2", "Y2"), (16000, "A3", "Y3"))
    for x0, gate_label, drain_label in placements:
        draw(65, 20, kdb.Box(x0, 0, x0 + 2000, 1000))  # diff.drawing
        draw(66, 20, kdb.Box(x0 + 800, -200, x0 + 1200, 1200))  # poly.drawing (gate)
        draw(66, 44, kdb.Box(x0 + 100, 300, x0 + 300, 700))  # source licon1
        draw(67, 20, kdb.Box(x0, 200, x0 + 400, 800))  # source li1 pad
        draw(66, 44, kdb.Box(x0 + 1700, 300, x0 + 1900, 700))  # drain licon1
        draw(67, 20, kdb.Box(x0 + 1600, 200, x0 + 2000, 800))  # drain li1 pad
        label(67, 5, drain_label, x0 + 1800, 500)
        draw(67, 20, kdb.Box(x0 + 850, 1050, x0 + 1150, 1250))  # gate li1 pad
        draw(66, 44, kdb.Box(x0 + 900, 1050, x0 + 1100, 1150))  # gate licon1
        label(67, 5, gate_label, x0 + 1000, 1150)
        draw(67, 20, kdb.Box(x0 + 100, -1500, x0 + 300, 600))  # VGND stub
    draw(67, 20, kdb.Box(100, -1500, 16300, -1000))  # VGND rail
    label(67, 5, "VGND", 5000, -1200)
    return layout


def _spread_warnings(report):
    return [w for w in report["warnings"] if "lumped-star modelling artifact" in w]


def test_extract_mirror_shared_source_is_flagged_and_distributed_rc_clears_it(
    tmp_path,
):
    path = _write_gds(_make_mirror_layout(), tmp_path / "mirror.gds")
    star = run_extract(
        path, "sky130", output=str(tmp_path / "star.spice"), parasitics=True
    )
    vgnd = next(n for n in star["parasitics"]["nets"] if n["net"] == "VGND")
    assert vgnd["rc_model"] == "lumped"
    sources = [t for t in vgnd["terminals"] if t["terminal"] == "S"]
    assert len(sources) == 3
    assert len({t["device"] for t in sources}) == 3

    (record,) = star["parasitics"]["leg_resistance_spread"]
    assert record["net"] == "VGND"
    assert record["net_id"] == vgnd["net_id"]
    assert record["group"]["terminal"] == "S"
    assert record["group"]["model"] == "nfet"
    assert record["group"]["w_um"] == pytest.approx(1.0)
    assert record["group"]["l_um"] == pytest.approx(0.4)
    assert record["terminals"] == [
        {"device": t["device"], "terminal": "S", "resistance_ohm": t["resistance_ohm"]}
        for t in sources
    ]
    legs = [t["resistance_ohm"] for t in sources]
    assert record["min_resistance_ohm"] == min(legs)
    assert record["max_resistance_ohm"] == max(legs)
    assert record["ratio"] == round(max(legs) / min(legs), 4)
    assert record["ratio"] > LEG_RESISTANCE_SPREAD_RATIO
    assert record["threshold_ratio"] == LEG_RESISTANCE_SPREAD_RATIO
    assert _spread_warnings(star) == [format_star_leg_spread_warning(record)]
    assert "--distributed-rc --critical-net 'VGND'" in _spread_warnings(star)[0]
    warnings_without_spread = [
        w for w in star["warnings"] if w not in _spread_warnings(star)
    ]

    ladder = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "ladder.spice"),
        parasitics=True,
        critical_nets=["VGND"],
        distributed_rc=True,
    )
    ladder_vgnd = next(n for n in ladder["parasitics"]["nets"] if n["net"] == "VGND")
    assert ladder_vgnd["rc_model"] == "distributed"
    assert "leg_resistance_spread" not in ladder["parasitics"]
    assert _spread_warnings(ladder) == []
    assert set(warnings_without_spread) <= set(ladder["warnings"])


def test_extract_without_spread_leaves_report_and_text_unchanged(tmp_path, capsys):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    report = run_extract(
        path, "sky130", output=str(tmp_path / "inv.spice"), parasitics=True
    )
    assert "leg_resistance_spread" not in report["parasitics"]
    assert _spread_warnings(report) == []
    assert (
        main(["extract", path, "--deck", "sky130", "--parasitics", "--format", "text"])
        == 0
    )
    out = capsys.readouterr().out
    assert "star leg resistances" not in out


def test_cli_mirror_json_and_text_carry_the_spread(tmp_path, capsys):
    path = _write_gds(_make_mirror_layout(), tmp_path / "mirror.gds")
    assert (
        main(["extract", path, "--deck", "sky130", "--parasitics", "--format", "json"])
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    (record,) = out["parasitics"]["leg_resistance_spread"]
    assert record["net"] == "VGND"
    assert record["group"]["terminal"] == "S"
    assert len(record["terminals"]) == 3
    assert _spread_warnings(out) == [format_star_leg_spread_warning(record)]

    assert main(["extract", path, "--deck", "sky130", "--parasitics"]) == 0
    text = capsys.readouterr().out
    assert "warnings:" in text
    assert f"  {format_star_leg_spread_warning(record)}" in text.splitlines()
