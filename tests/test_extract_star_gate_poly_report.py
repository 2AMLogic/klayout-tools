"""Gate poly on the gate legs of a lumped star, end to end (issue #9918).

Companion to `tests/test_extract_star_gate_poly.py`, which pins the pure
helpers, the integrity block and `_inject_parasitics` on an in-memory
circuit. Here the change runs where it ships, on a hand-drawn sky130
fixture shaped like the issue's measured net: a four-finger NMOS whose
poly gate comb -- fingers joined by a strap, every finger extending past
the active -- leads into the contacted head of a `res_generic_po` body, so
the GATE net carries four gate terminals and one resistor terminal.

Two options on the fixture draw what the review of the first version asked
for. `left_head_gap` adds a *second* resistor head on the far side of the
comb, joined to it by a 0.4 um poly strip: that strip is the only
connection between the two heads, so it carries their current and must stay
in series between them. `stub_extension` lengthens one gate finger past the
strap: a gate-only stub, which must leave the heads' path alone.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract_poly_dead_end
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


def _draw_left_route(draw, x1: int, rise: int, u_depth: int | None) -> None:
    """The poly between the left head (its near end at ``x1``, ``rise`` dbu
    above the comb) and the comb's left end at x = 400, 0.4 um wide: a
    straight strip, or with ``u_depth`` an inverted U that goes up that far
    and comes back down, so the only conductor between the two is a detour."""
    if u_depth is not None:
        top = 2000 + u_depth
        draw(POLY, kdb.Box(x1, 1600, x1 + 400, top))
        draw(POLY, kdb.Box(x1, top - 400, 400, top))
        draw(POLY, kdb.Box(0, 1600, 400, top))
        return
    draw(POLY, kdb.Box(x1, 1600, 400, 2000))  # the strip into the comb
    if rise:  # a vertical run from the strip up to the raised head
        draw(POLY, kdb.Box(x1, 1600, x1 + 400, 2000 + rise))


def _draw_left_resistor_head(
    draw, label, gap: int | None, rise: int = 0, u_depth: int | None = None
) -> None:
    if gap is None:
        return

    x1, y = 400 - gap, rise
    _draw_left_route(draw, x1, rise, u_depth)
    draw(POLY, kdb.Box(x1 - 5000, 1600 + y, x1, 2000 + y))
    draw(POLY_RES, kdb.Box(x1 - 4580, 1600 + y, x1 - 420, 2000 + y))
    draw(LICON, kdb.Box(x1 - 295, 1700 + y, x1 - 125, 1900 + y))
    draw(LI, kdb.Box(x1 - 420, 1550 + y, x1, 2050 + y))
    label("GATE", x1 - 210, 1800 + y)
    draw(LICON, kdb.Box(x1 - 4875, 1700 + y, x1 - 4705, 1900 + y))
    draw(LI, kdb.Box(x1 - 5040, 1550 + y, x1 - 4580, 2050 + y))
    label("RBODY2", x1 - 4810, 1800 + y)


def _make_gate_lead_mos_layout(
    *,
    resistor_head: bool = True,
    left_head_gap: int | None = None,
    left_head_rise: int = 0,
    left_route_depth: int | None = None,
    stub_extension: int = 0,
    lead_extension: int = 0,
) -> kdb.Layout:
    """A four-finger NMOS (w = 1 um per finger, l = 0.5 um) whose gate is one
    poly comb: four fingers joined by a 0.4 um strap above the active, each
    finger extending past the active on both sides -- poly outside every
    channel. The S/D segments are strapped below (SRC) and above (DRN) the
    active. With ``resistor_head`` the strap runs on into the contacted head
    of a ``res_generic_po`` body, so the GATE net carries four gate
    terminals and the resistor's near-end terminal; without it the gate
    contact lands on the strap itself and GATE is a gate-only net.

    ``left_head_gap`` (dbu) adds a second ``res_generic_po`` head to the left
    of the comb -- its near end on ``GATE``, its far end on ``RBODY2`` --
    joined to the comb by a 0.4 um poly strip that long. (A resistor's two
    terminals are symmetric: which of them the extractor names ``A`` depends
    on the drawing, so the tests count terminals and never name this one.)
    ``left_head_rise`` (dbu) lifts that head, with a vertical poly run back to
    the strip, and ``left_route_depth`` (dbu) replaces the strip with an
    inverted U that deep: both lengthen the conductor *between* the heads.
    ``stub_extension`` (dbu) grows the rightmost finger's top end past the
    strap, a gate-only stub. ``lead_extension`` (dbu) lengthens the poly lead
    from the comb to the resistor head, a gate-only lead."""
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
        body_x0 = x_right + 1600 + lead_extension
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
    _draw_left_resistor_head(
        draw, label, left_head_gap, left_head_rise, left_route_depth
    )
    if stub_extension:
        x0 = 400 + (fingers - 1) * pitch
        draw(POLY, kdb.Box(x0, 2000, x0 + width, 2000 + stub_extension))
    return layout


def _extract(tmp_path, layout, name, **options):
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    return run_extract(
        path,
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        **options,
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


@pytest.mark.parametrize("extra_gates", [32, 64])
def test_shared_gate_bus_checks_only_its_own_contact_groups(
    tmp_path, monkeypatch, extra_gates
):
    layout = _make_gate_lead_mos_layout()
    top = layout.top_cell()

    def draw(layer, *coords):
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*coords))

    xs = [-3000 - 1500 * i for i in range(extra_gates)]
    draw(DIFF, xs[-1] - 500, 0, xs[0] + 1000, 1000)
    draw(LI, xs[-1] - 200, 1640, 5500, 1960)
    for x in xs:
        draw(POLY, x, -150, x + 500, 2000)
        draw(LICON, x + 160, 1715, x + 330, 1885)

    contact_checks = 0
    non_gate_ports = extract_poly_dead_end._non_gate_ports

    def count_contact_checks(component, contacts, drawn, poly_plates=None):
        nonlocal contact_checks
        contact_checks += contacts is not None
        return non_gate_ports(component, contacts, drawn, poly_plates)

    monkeypatch.setattr(extract_poly_dead_end, "_non_gate_ports", count_contact_checks)
    gate = _net(_extract(tmp_path, layout, "shared_gate_bus"), "GATE")
    assert gate["integrity"]["poly_dominance"]["gate_terminal_count"] == extra_gates + 4
    # Each added island has one contact group, as does the original comb.
    assert contact_checks == extra_gates + 1


def test_gate_poly_stays_off_the_non_gate_leg(gate_lead_report):
    """The acceptance bar: the dead-end gate poly does not appear in the
    series sum the resistor head's leg is cut from. Before #9918 the head's
    leg was `resistance_ohm * position weight` -- 712 ohm, nearly half the
    net's 1,486 ohm of poly, in series with a terminal whose own metal path
    is 15 ohm. The head keeps the poly of its own short run to the contact
    (it is on the path between the resistor body and the contact) and
    nothing of the comb behind it."""
    gate = _net(gate_lead_report, "GATE")
    poly, metal = _role_ohm(gate, "poly"), _role_ohm(gate, "metal0")
    dead_end = gate["integrity"]["poly_dominance"]["poly_dead_end_ohm"]
    backbone = gate["resistance_ohm"] - dead_end
    head = next(t for t in gate["terminals"] if t["terminal"] == "A")
    gate_legs = [t["resistance_ohm"] for t in gate["terminals"] if t["terminal"] == "G"]
    # The comb, strap and finger leads are nearly all of the poly term...
    assert 0.9 * poly < dead_end <= poly
    # ...the head's leg is cut from the backbone alone...
    assert metal <= backbone < 0.1 * poly
    assert head["resistance_ohm"] <= backbone
    assert head["resistance_ohm"] < 0.1 * poly
    # ...and the gate legs carry the dead-end part on top of their backbone share.
    assert sum(gate_legs) >= dead_end
    # The legs still sum back to the net's total (the star's invariant)...
    assert head["resistance_ohm"] + sum(gate_legs) == pytest.approx(
        gate["resistance_ohm"], rel=1e-6
    )
    # ...and the measured values themselves are untouched.
    assert gate["resistance_ohm"] == pytest.approx(poly + metal, rel=1e-6)


def test_gate_poly_dominance_is_reported_in_integrity(gate_lead_report):
    gate = _net(gate_lead_report, "GATE")
    dominance = gate["integrity"]["poly_dominance"]
    assert dominance["status"] == "flagged"
    assert dominance["cause"] == "gate_poly"
    assert dominance["poly_resistance_ohm"] == _role_ohm(gate, "poly")
    assert dominance["metal_resistance_ohm"] == _role_ohm(gate, "metal0")
    assert 0.0 < dominance["poly_dead_end_ohm"] <= dominance["poly_resistance_ohm"]
    assert dominance["gate_terminal_count"] == 4
    assert dominance["non_gate_terminal_count"] == 1
    assert dominance["non_gate_terminals"][0].endswith(".A")
    assert dominance["details_truncated"] is False
    assert "dead-end gate poly" in dominance["reason"]
    assert "--resistance-graph" in dominance["reason"]
    # GATE and the resistor's far end are both poly-dominated nets with a
    # non-gate terminal, but only GATE is a finding (see the RBODY test); the
    # MOS S/D nets are not poly-dominated.
    summary = gate_lead_report["parasitics"]["integrity"]
    assert summary["poly_dominant_nets"] == 2
    assert summary["nets_with_findings"] == 1
    others = {
        n["net"]: n["integrity"]["poly_dominance"]["status"]
        for n in gate_lead_report["parasitics"]["nets"]
        if n["net"] not in ("GATE", "RBODY")
    }
    assert others == {"DRN": "pass", "SRC": "pass"}


def test_written_netlist_carries_the_head_leg_without_the_comb(gate_lead_report):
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
    dead_end = gate["integrity"]["poly_dominance"]["poly_dead_end_ohm"]
    assert ohm <= gate["resistance_ohm"] - dead_end
    assert ohm < 0.1 * _role_ohm(gate, "poly")


def test_poly_resistor_node_without_a_gate_is_reported_as_resistor_routing(tmp_path):
    """A poly-dominated net with no gate anywhere -- a resistor's far end,
    or a poly-resistor chain's internal node -- is the net's own routing, in
    every terminal's path. The measured condition is still reported (the
    issue asks for it on any net with non-gate terminals), as `expected` /
    `resistor_routing` so a consumer can tell it from gate poly: it counts in
    `poly_dominant_nets` but is not a finding. The star stays the plain one."""
    report = _extract(tmp_path, _make_gate_lead_mos_layout(), "resistor_node")
    rbody = _net(report, "RBODY")
    assert _role_ohm(rbody, "poly") > _role_ohm(rbody, "metal0")
    block = rbody["integrity"]["poly_dominance"]
    assert block["status"] == "expected"
    assert block["cause"] == "resistor_routing"
    assert block["gate_terminal_count"] == 0
    assert block["poly_dead_end_ohm"] is None
    assert block["non_gate_terminal_count"] == 1
    assert "no MOS gate leg" in block["reason"]
    assert report["parasitics"]["integrity"]["poly_dominant_nets"] == 2
    assert report["parasitics"]["integrity"]["nets_with_findings"] == 1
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
    assert "poly_dead_end_ohm" in gate["integrity"]["poly_dominance"]
    assert report["parasitics"]["integrity"]["poly_dominant_nets"] == 0
    assert report["parasitics"]["integrity"]["nets_with_findings"] == 0


def test_model_revision_discloses_the_leg_change(gate_lead_report):
    assert gate_lead_report["parasitics"]["model_revision"] == 4


# ---------------------------------------------------------------------------
# Review of the first version: poly that carries current stays in series
# ---------------------------------------------------------------------------

NEAR_GAP, FAR_GAP = 1600, 41600  # dbu: 1.6 um and 41.6 um of strip to head #2


def _non_gate_legs_ohm(report):
    """The summed legs of the GATE net's non-gate terminals: the resistance
    a simulation reads between the two resistor heads through the star."""
    gate = _net(report, "GATE")
    return sum(t["resistance_ohm"] for t in gate["terminals"] if t["terminal"] != "G")


def _two_head_report(tmp_path, name, gap=NEAR_GAP, stub=0, **options):
    layout = _make_gate_lead_mos_layout(
        left_head_gap=gap, stub_extension=stub, **options
    )
    return _extract(tmp_path, layout, name)


def test_two_head_net_has_gates_and_two_resistor_terminals(tmp_path):
    report = _two_head_report(tmp_path, "two_heads")
    assert report["device_counts"] == {"nfet": 4, "res_generic_po": 2}
    gate = _net(report, "GATE")
    terminals = [t["terminal"] for t in gate["terminals"]]
    assert terminals.count("G") == 4 and len(terminals) == 6
    block = gate["integrity"]["poly_dominance"]
    assert (block["gate_terminal_count"], block["non_gate_terminal_count"]) == (4, 2)
    assert block["status"] == "flagged" and block["cause"] == "gate_poly"
    # Part of the poly is dead-end comb, but the strip between the heads is not.
    assert 0.0 < block["poly_dead_end_ohm"] < 0.75 * _role_ohm(gate, "poly")
    legs = [t["resistance_ohm"] for t in gate["terminals"]]
    assert sum(legs) == pytest.approx(gate["resistance_ohm"], rel=1e-6)


def test_poly_strip_between_resistor_heads_stays_in_series(tmp_path):
    """Review finding 1. The only connection between the two heads is a
    0.4 um poly strip, so lengthening it by 40 um adds ~100 squares of DC
    path between them. The first version moved the whole poly term to the
    gate legs and the heads' legs *fell* (22.5 -> 20.1 ohm) while the poly
    term quadrupled; the head-to-head resistance must grow with the strip."""
    near = _two_head_report(tmp_path, "near", NEAR_GAP)
    far = _two_head_report(tmp_path, "far", FAR_GAP)
    poly_growth = _role_ohm(_net(far, "GATE"), "poly") - _role_ohm(
        _net(near, "GATE"), "poly"
    )
    assert poly_growth > 4000.0
    heads_near, heads_far = _non_gate_legs_ohm(near), _non_gate_legs_ohm(far)
    assert heads_far > 3.0 * heads_near
    # The growth is path, not gate stub: the dead-end share did not follow it.
    dead_near = _net(near, "GATE")["integrity"]["poly_dominance"]["poly_dead_end_ohm"]
    dead_far = _net(far, "GATE")["integrity"]["poly_dominance"]["poly_dead_end_ohm"]
    assert dead_far == pytest.approx(dead_near, rel=0.01)
    # The strip is in the heads' legs, in ohms, not just ahead of the old value.
    assert heads_near > 10.0 * _role_ohm(_net(near, "GATE"), "metal0")


def test_gate_stub_growth_leaves_the_head_to_head_path_alone(tmp_path):
    """Review finding 1, the other half. Lengthening a gate finger past the
    strap doubles the poly term, but none of it is on a path between the
    heads: their legs are bit-for-bit what they were, the whole growth is
    dead-end, and it lands on the gate legs."""
    base = _two_head_report(tmp_path, "base")
    stub = _two_head_report(tmp_path, "stub", stub=20000)
    gate_base, gate_stub = _net(base, "GATE"), _net(stub, "GATE")
    poly_growth = _role_ohm(gate_stub, "poly") - _role_ohm(gate_base, "poly")
    assert poly_growth > 1000.0
    assert _non_gate_legs_ohm(stub) == pytest.approx(_non_gate_legs_ohm(base), rel=1e-9)
    dead_base = gate_base["integrity"]["poly_dominance"]["poly_dead_end_ohm"]
    dead_stub = gate_stub["integrity"]["poly_dominance"]["poly_dead_end_ohm"]
    assert dead_stub - dead_base == pytest.approx(poly_growth, rel=1e-6)
    gates_base = sum(
        t["resistance_ohm"] for t in gate_base["terminals"] if t["terminal"] == "G"
    )
    gates_stub = sum(
        t["resistance_ohm"] for t in gate_stub["terminals"] if t["terminal"] == "G"
    )
    assert gates_stub - gates_base == pytest.approx(poly_growth, rel=1e-6)


# ---------------------------------------------------------------------------
# Review of the first version: the finding names the topology that was written
# ---------------------------------------------------------------------------


def test_finding_names_the_ladder_when_the_net_is_distributed(tmp_path):
    """Review finding 3. With `--distributed-rc --critical-net GATE` the
    emitter writes a ladder whose segments sum to the whole series total --
    poly included -- so the star's "kept the poly off the non-gate legs" is
    not what happened. The measured dominance is still reported."""
    report = _extract(
        tmp_path,
        _make_gate_lead_mos_layout(),
        "ladder",
        distributed_rc=True,
        critical_nets=("GATE",),
    )
    gate = _net(report, "GATE")
    assert gate["rc_model"] == "distributed"
    poly, metal = _role_ohm(gate, "poly"), _role_ohm(gate, "metal0")
    assert sum(s["resistance_ohm"] for s in gate["segments"]) == pytest.approx(
        poly + metal, rel=1e-6
    )
    block = gate["integrity"]["poly_dominance"]
    assert block["status"] == "flagged"
    assert block["cause"] == "gate_poly"
    assert block["poly_resistance_ohm"] == poly
    assert "distributed ladder" in block["reason"]
    assert "no gate-poly correction is applied" in block["reason"]
    assert "star kept" not in block["reason"]
    assert report["parasitics"]["integrity"]["poly_dominant_nets"] >= 1


def test_two_head_finding_counts_both_poly_resistor_nodes(tmp_path):
    """Review finding 2 on the second fixture: GATE (gate poly, a finding)
    plus the two resistors' far ends (`resistor_routing`, expected) are three
    poly-dominated nets."""
    report = _two_head_report(tmp_path, "three_dominated")
    causes = {
        n["net"]: n["integrity"]["poly_dominance"]["cause"]
        for n in report["parasitics"]["nets"]
        if n["integrity"]["poly_dominance"]["status"] in ("flagged", "expected")
    }
    assert causes == {
        "GATE": "gate_poly",
        "RBODY": "resistor_routing",
        "RBODY2": "resistor_routing",
    }
    assert report["parasitics"]["integrity"]["poly_dominant_nets"] == 3
    assert report["parasitics"]["integrity"]["nets_with_findings"] == 1
