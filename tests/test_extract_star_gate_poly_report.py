"""Gate poly on the gate legs of a lumped star, end to end (issue #9918).

Companion to `tests/test_extract_star_gate_poly.py`, which pins the pure
helpers, the integrity block and `_inject_parasitics` on an in-memory
circuit. Here the change runs where it ships, on a hand-drawn sky130
fixture shaped like the issue's measured net: a four-finger NMOS whose
poly gate comb -- fingers joined by a strap, every finger extending past
the active -- leads into the contacted head of a `res_generic_po` body, so
the GATE net carries four gate terminals and one resistor terminal.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_extract import _write_gds

# sky130 drawing layers the fixture needs.
DIFF, POLY, LICON, LI, LI_LABEL, POLY_RES = (
    (65, 20),
    (66, 20),
    (66, 44),
    (67, 20),
    (67, 5),
    (66, 13),
)


def _make_gate_lead_mos_layout(*, resistor_head: bool = True) -> kdb.Layout:
    """A four-finger NMOS (w = 1 um per finger, l = 0.5 um) whose gate is one
    poly comb: four fingers joined by a 0.4 um strap above the active, each
    finger extending past the active on both sides -- poly outside every
    channel. The S/D segments are strapped below (SRC) and above (DRN) the
    active. With ``resistor_head`` the strap runs on into the contacted head
    of a ``res_generic_po`` body, so the GATE net carries four gate
    terminals and the resistor's near-end terminal; without it the gate
    contact lands on the strap itself and GATE is a gate-only net."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def draw(layer, box):
        top.shapes(layout.layer(*layer)).insert(box)

    def label(text, x, y):
        top.shapes(layout.layer(*LI_LABEL)).insert(kdb.Text(text, kdb.Trans(x, y)))

    fingers, pitch, width = 4, 900, 500
    x_right = 400 + (fingers - 1) * pitch + width
    draw(DIFF, kdb.Box(0, 0, x_right + 400, 1000))
    comb = kdb.Region()
    for i in range(fingers):
        x0 = 400 + i * pitch
        comb += kdb.Region(kdb.Box(x0, -150, x0 + width, 2000))
    comb += kdb.Region(kdb.Box(400, 1600, x_right, 2000))
    if resistor_head:
        body_x0 = x_right + 1600
        comb += kdb.Region(kdb.Box(x_right, 1600, body_x0, 2000))
    for poly in comb.merged().each():
        draw(POLY, poly)
    if resistor_head:
        draw(POLY, kdb.Box(body_x0, 1600, body_x0 + 5000, 2000))
        draw(POLY_RES, kdb.Box(body_x0 + 420, 1600, body_x0 + 4580, 2000))
        draw(LICON, kdb.Box(body_x0 + 125, 1700, body_x0 + 295, 1900))
        draw(LI, kdb.Box(body_x0, 1550, body_x0 + 420, 2050))
        label("GATE", body_x0 + 210, 1800)
        draw(LICON, kdb.Box(body_x0 + 4705, 1700, body_x0 + 4875, 1900))
        draw(LI, kdb.Box(body_x0 + 4580, 1550, body_x0 + 5040, 2050))
        label("RBODY", body_x0 + 4810, 1800)
    else:
        draw(LICON, kdb.Box(x_right - 500, 1700, x_right - 330, 1900))
        draw(LI, kdb.Box(x_right - 700, 1550, x_right - 130, 2050))
        label("GATE", x_right - 415, 1800)
    for i in range(fingers + 1):
        sx0 = i * pitch
        draw(LICON, kdb.Box(sx0 + 100, 100, sx0 + 300, 300))
        if i % 2 == 0:
            draw(LI, kdb.Box(sx0, -400, sx0 + 400, 400))
        else:
            draw(LI, kdb.Box(sx0, 0, sx0 + 400, 1300))
    draw(LI, kdb.Box(0, -400, x_right + 400, -100))
    label("SRC", (x_right + 400) // 2, -250)
    draw(LI, kdb.Box(pitch, 1100, x_right, 1300))
    label("DRN", x_right // 2, 1200)
    return layout


def _extract(tmp_path, layout, name):
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    return run_extract(
        path, "sky130", output=str(tmp_path / f"{name}.spice"), parasitics=True
    )


def _role_ohm(entry, role):
    (layer_entry,) = [e for e in entry["by_layer"] if e["layer"] == role]
    return layer_entry["resistance_ohm"]


def _net(report, name):
    return next(n for n in report["parasitics"]["nets"] if n["net"] == name)


@pytest.fixture()
def gate_lead_report(tmp_path):
    return _extract(tmp_path, _make_gate_lead_mos_layout(), "gate_lead")


def test_fixture_has_gate_poly_outside_the_channel_dominating_the_net(gate_lead_report):
    """The precondition the issue describes: poly outside the channel (the
    comb's field sections, the strap, the lead -- the channel itself is
    already excluded by #226) is most of the GATE net's series R, and the
    net has both gate and non-gate terminals."""
    assert gate_lead_report["device_counts"] == {"nfet": 4, "res_generic_po": 1}
    gate = _net(gate_lead_report, "GATE")
    assert _role_ohm(gate, "poly") > 10.0 * _role_ohm(gate, "metal0")
    assert sorted(t["terminal"] for t in gate["terminals"]) == ["A", "G", "G", "G", "G"]


def test_gate_poly_stays_off_the_non_gate_leg(gate_lead_report):
    """The acceptance bar: the poly term does not appear in the series sum
    the resistor head's leg is cut from. Before #9918 the head's leg was
    `resistance_ohm * position weight` -- 712 ohm of gate comb in series
    with a terminal whose own metal path is 15 ohm."""
    gate = _net(gate_lead_report, "GATE")
    poly, metal = _role_ohm(gate, "poly"), _role_ohm(gate, "metal0")
    head = next(t for t in gate["terminals"] if t["terminal"] == "A")
    gate_legs = [t["resistance_ohm"] for t in gate["terminals"] if t["terminal"] == "G"]
    assert head["resistance_ohm"] <= metal
    # The legs still sum back to the net's total (the star's invariant)...
    assert head["resistance_ohm"] + sum(gate_legs) == pytest.approx(
        gate["resistance_ohm"], rel=1e-6
    )
    # ...and the poly term sits on the gate legs, which carry all of it.
    assert sum(gate_legs) >= poly
    # The measured values themselves are untouched.
    assert gate["resistance_ohm"] == pytest.approx(poly + metal, rel=1e-6)


def test_gate_poly_dominance_is_reported_in_integrity(gate_lead_report):
    gate = _net(gate_lead_report, "GATE")
    dominance = gate["integrity"]["poly_dominance"]
    assert dominance["status"] == "flagged"
    assert dominance["poly_resistance_ohm"] == _role_ohm(gate, "poly")
    assert dominance["metal_resistance_ohm"] == _role_ohm(gate, "metal0")
    assert dominance["non_gate_terminal_count"] == 1
    assert dominance["non_gate_terminals"][0].endswith(".A")
    assert dominance["details_truncated"] is False
    assert "--resistance-graph" in dominance["reason"]
    summary = gate_lead_report["parasitics"]["integrity"]
    assert summary["poly_dominant_nets"] == 1
    assert summary["nets_with_findings"] == 1
    # Every other net of the fixture is untouched by the finding.
    others = {
        n["integrity"]["poly_dominance"]["status"]
        for n in gate_lead_report["parasitics"]["nets"]
        if n["net"] != "GATE"
    }
    assert others == {"not_applicable"}


def test_written_netlist_puts_metal_only_in_series_with_the_resistor_head(
    gate_lead_report,
):
    gate = _net(gate_lead_report, "GATE")
    head = next(t for t in gate["terminals"] if t["terminal"] == "A")
    text = Path(gate_lead_report["netlist_path"]).read_text()
    cards = [
        line.split()
        for line in text.splitlines()
        if line.startswith("RGATE_t") and line.split()[1] == head["leg_net"]
    ]
    assert len(cards) == 1
    ohm = float(cards[0][3])
    assert ohm == pytest.approx(head["resistance_ohm"], abs=1e-3)
    assert ohm <= _role_ohm(gate, "metal0")


def test_poly_resistor_node_without_a_gate_is_not_flagged(tmp_path):
    """A poly-dominated net with no gate anywhere -- a resistor's far end,
    or a poly-resistor chain's internal node -- is the net's own routing,
    in every terminal's path: no finding, and the plain star."""
    report = _extract(tmp_path, _make_gate_lead_mos_layout(), "resistor_node")
    rbody = _net(report, "RBODY")
    assert _role_ohm(rbody, "poly") > _role_ohm(rbody, "metal0")
    assert rbody["integrity"]["poly_dominance"]["status"] == "not_applicable"
    assert rbody["integrity"]["poly_dominance"]["reason"].startswith("no MOS gate leg")
    (leg,) = rbody["terminals"]
    assert leg["resistance_ohm"] == pytest.approx(rbody["resistance_ohm"], rel=1e-6)


def test_gate_only_net_keeps_the_plain_star(tmp_path):
    """Without the resistor head the GATE net's legs are all gates: nothing
    to keep the poly off, so every leg keeps the pre-#9918 `total * weight`
    and the finding reports `not_applicable`."""
    report = _extract(
        tmp_path, _make_gate_lead_mos_layout(resistor_head=False), "gate_only"
    )
    assert report["device_counts"] == {"nfet": 4}
    gate = _net(report, "GATE")
    assert _role_ohm(gate, "poly") > _role_ohm(gate, "metal0")
    legs = [t["resistance_ohm"] for t in gate["terminals"]]
    assert len(legs) == 4 and all(t["terminal"] == "G" for t in gate["terminals"])
    assert sum(legs) == pytest.approx(gate["resistance_ohm"], rel=1e-6)
    assert gate["integrity"]["poly_dominance"]["status"] == "not_applicable"
    assert gate["integrity"]["poly_dominance"]["reason"].startswith("no non-gate leg")
    assert report["parasitics"]["integrity"]["poly_dominant_nets"] == 0
    assert report["parasitics"]["integrity"]["nets_with_findings"] == 0


def test_model_revision_discloses_the_leg_change(gate_lead_report):
    assert gate_lead_report["parasitics"]["model_revision"] == 4
