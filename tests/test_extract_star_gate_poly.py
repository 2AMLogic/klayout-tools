"""Dead-end gate poly goes to the gate legs of a lumped star (issue #9918).

`--parasitics` sums a net's series R over its conductor roles -- poly
included, minus the MOS *channel* (#226) -- and distributes the total as a
star, one leg per device terminal, weighted by position. A multi-finger
device's gate comb and its gate lead are poly outside the channel, so on a
net that ties several gates to a terminal carrying DC current (a resistor
divider node with gate fingers on it) the poly term dominated
`resistance_ohm` and the star put it in series with the resistor heads.

The fix is the "each terminal's own path" option of the issue: Pass 1
measures the *dead-end* part of the poly term from the geometry
(`poly_dead_end_ohm`, tests in `tests/test_extract_poly_dead_end.py`), and a
net with both MOS gate and non-gate terminals splits its budget into a
backbone part (the metal and every poly ohm on a path between non-gate
ports) and that dead-end part; the dead-end part is re-weighted over the gate
legs alone, and a non-gate leg carries backbone only. The legs still sum to
the net's total. Poly that joins two resistor heads is *not* dead-end and
stays on the backbone. `parasitics.integrity` additionally reports a
`poly_dominance` finding whenever a net with non-gate terminals has a poly
term above its metal term, with a `cause` that separates a poly resistor's
own routing from gate poly, and a reason that names what the emitted
topology did with it.

This module pins the pure helpers on hand-built `by_layer` lists and an
in-memory circuit (no GDS deck), and `_inject_parasitics` on that circuit.
The `poly_dominance` block on hand-built integrity records is in
`tests/test_parasitic_integrity_poly_dominance.py`; the sky130 end-to-end
case lives in `tests/test_extract_star_gate_poly_report.py`.
"""

from __future__ import annotations

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools.extract_parasitic_body import parse_parasitic_variants
from klayout_tools.extract_parasitics import _inject_parasitics
from klayout_tools.extract_star_gate_poly import (
    dead_end_share,
    gate_terminal_flags,
    metal_resistance_ohm,
    poly_dominance_fields,
    poly_resistance_ohm,
    star_leg_resistances,
)

#: A gate-bearing net's `by_layer[]`: the poly term dwarfs the metal.
POLY_OHM, METAL_OHM = 1000.0, 10.0
#: ...and Pass 1 measured all of that poly as dead-end gate branch.
DEAD_END_OHM = POLY_OHM
MIXED_BY_LAYER = [
    {"layer": "poly", "resistance_ohm": POLY_OHM, "capacitance_ff": 1.0},
    {"layer": "metal0", "resistance_ohm": METAL_OHM, "capacitance_ff": 1.0},
]


# ---------------------------------------------------------------------------
# Pure helpers: the role terms and the dead-end share
# ---------------------------------------------------------------------------


def test_role_terms_sum_their_own_layers_only():
    by_layer = [
        {"layer": "diffusion", "resistance_ohm": 3.0},
        {"layer": "poly", "resistance_ohm": 200.0},
        {"layer": "metal0", "resistance_ohm": 5.0},
        {"layer": "metal1", "resistance_ohm": 7.0},
    ]
    assert poly_resistance_ohm(by_layer) == pytest.approx(200.0)
    assert metal_resistance_ohm(by_layer) == pytest.approx(12.0)


def test_role_terms_of_a_net_without_a_breakdown_are_zero():
    assert poly_resistance_ohm(None) == 0.0
    assert metal_resistance_ohm([]) == 0.0
    assert poly_resistance_ohm([{"layer": "metal0"}]) == 0.0
    assert dead_end_share(None, 5.0) == 0.0
    assert dead_end_share([], 5.0) == 0.0
    assert dead_end_share([{"layer": "poly", "resistance_ohm": 0.0}], 5.0) == 0.0


def test_dead_end_share_is_the_measured_fraction_of_the_role_sum():
    assert dead_end_share(MIXED_BY_LAYER, 1000.0) == pytest.approx(1000.0 / 1010.0)
    assert dead_end_share(MIXED_BY_LAYER, 400.0) == pytest.approx(400.0 / 1010.0)
    # A single-pass iterable is fine: the breakdown is read once.
    assert dead_end_share(iter(MIXED_BY_LAYER), 400.0) == pytest.approx(400.0 / 1010.0)


def test_dead_end_share_is_zero_without_a_measurement_and_clamped_above():
    """`None` (Pass 1 measured nothing) and `0.0` (every gate-touching
    fragment is a through path) both leave the plain star; a measurement
    larger than the breakdown it is applied to cannot exceed the whole."""
    assert dead_end_share(MIXED_BY_LAYER, None) == 0.0
    assert dead_end_share(MIXED_BY_LAYER, 0.0) == 0.0
    assert dead_end_share(MIXED_BY_LAYER, -3.0) == 0.0
    # The dead-end part is a part of the poly term: it is capped there.
    assert dead_end_share(MIXED_BY_LAYER, 5000.0) == pytest.approx(1000.0 / 1010.0)
    assert dead_end_share([{"layer": "metal0", "resistance_ohm": 100.0}], 40.0) == 0.0


# ---------------------------------------------------------------------------
# Terminal census and leg resistances on an in-memory circuit
# ---------------------------------------------------------------------------


def _legs(total, dead_end_ohm, refs, hub_only, *, by_layer=MIXED_BY_LAYER):
    """`star_leg_resistances` on a net entry carrying ``by_layer`` and the
    ``poly_dead_end_ohm`` Pass 1 would have measured (``None``: none)."""
    entry = {"by_layer": by_layer, "poly_dead_end_ohm": dead_end_ohm}
    return star_leg_resistances(total, entry, refs, hub_only)


def _mixed_circuit(terminals):
    """One circuit whose net `N` carries the given ``(device, terminal)``
    pairs; every other terminal of the two devices goes to ground.

    `M` is a MOS4 at x = 0 um and `R` a resistor at x = 10 um. The ground
    net is created first: hand-built nets all share `cluster_id` 0, and
    `_inject_parasitics` resolves that id to the last net created. Returns
    a namespace with ``netlist``, ``circuit``, ``net`` and ``refs`` (the
    latter ``list(net.each_terminal())`` in connection order). Keep the
    namespace alive while using any of them: KLayout owns the C++ objects,
    and a device, net or terminal ref whose netlist is garbage-collected is
    a dangling wrapper."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    ground = circuit.create_net("0")
    net = circuit.create_net("N")
    devices = {}
    for cls, name, x in (
        (kdb.DeviceClassMOS4Transistor, "M", 0.0),
        (kdb.DeviceClassResistor, "R", 10.0),
    ):
        device_class = cls()
        device_class.name = "nfet" if name == "M" else "res"
        netlist.add(device_class)
        device = circuit.create_device(device_class, name)
        device.trans = kdb.DCplxTrans(x, 0)
        devices[name] = device
    wanted = set(terminals)
    for name, names in (("M", ("S", "G", "D", "B")), ("R", ("A", "B"))):
        for terminal in names:
            devices[name].connect_terminal(
                terminal, net if (name, terminal) in wanted else ground
            )
    return SimpleNamespace(
        netlist=netlist, circuit=circuit, net=net, refs=list(net.each_terminal())
    )


def test_gate_flags_recognise_only_the_mos_gate():
    built = _mixed_circuit([("M", "G"), ("M", "D"), ("R", "A")])
    assert gate_terminal_flags(built.refs) == [True, False, False]
    fields = poly_dominance_fields(MIXED_BY_LAYER, built.refs, 400.0)
    assert fields["poly_dead_end_ohm"] == 400.0
    assert (
        poly_dominance_fields(MIXED_BY_LAYER, built.refs)["poly_dead_end_ohm"] is None
    )
    assert fields["poly_resistance_ohm"] == pytest.approx(POLY_OHM)
    assert fields["metal_resistance_ohm"] == pytest.approx(METAL_OHM)
    assert fields["gate_terminal_count"] == 1
    assert fields["non_gate_terminals"] == ("M.D", "R.A")


def test_census_counts_the_emitted_legs_not_the_hub_only_terminals():
    """A `hub_only` terminal stays on the hub with no leg, so it is neither
    a gate leg nor a non-gate leg: the census is of what the star emits."""
    built = _mixed_circuit([("M", "G"), ("M", "B"), ("R", "A")])
    assert gate_terminal_flags(built.refs) == [True, False, False]
    everything = poly_dominance_fields(MIXED_BY_LAYER, built.refs, 400.0)
    assert everything["non_gate_terminals"] == ("M.B", "R.A")
    legs_only = poly_dominance_fields(MIXED_BY_LAYER, built.refs, 400.0, frozenset({1}))
    assert legs_only["gate_terminal_count"] == 1
    assert legs_only["non_gate_terminals"] == ("R.A",)
    # `drop-r`: every terminal is hub-only, there is nothing to count.
    none_left = poly_dominance_fields(
        MIXED_BY_LAYER, built.refs, 400.0, frozenset({0, 1, 2})
    )
    assert none_left["gate_terminal_count"] == 0
    assert none_left["non_gate_terminals"] == ()


def test_legs_put_the_poly_on_the_gate_leg_only():
    """The split: the backbone keeps the position weights over every leg,
    the poly is re-weighted over the gates. One gate and one non-gate
    terminal sit 10 um apart, so both weights are `0.5`, and the lone gate
    leg carries the whole poly term."""
    total = POLY_OHM + METAL_OHM
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    assert _legs(total, DEAD_END_OHM, built.refs, frozenset()) == [
        pytest.approx(METAL_OHM * 0.5 + POLY_OHM),
        pytest.approx(METAL_OHM * 0.5),
    ]
    # The legs follow the refs' order, whatever terminals were connected first.
    built = _mixed_circuit([("R", "A"), ("M", "G")])
    assert gate_terminal_flags(built.refs) == [True, False]
    assert _legs(total, DEAD_END_OHM, built.refs, frozenset()) == [
        pytest.approx(METAL_OHM * 0.5 + POLY_OHM),
        pytest.approx(METAL_OHM * 0.5),
    ]


def test_legs_still_sum_to_the_total_with_two_non_gate_terminals():
    """G and D share the MOS placement (x = 0), R sits at x = 10: the
    centroid is at 10/3 and the position weights are 0.25, 0.25, 0.5. The
    lone gate leg takes the whole poly term on top of its backbone share."""
    built = _mixed_circuit([("M", "G"), ("M", "D"), ("R", "A")])
    legs = _legs(POLY_OHM + METAL_OHM, DEAD_END_OHM, built.refs, frozenset())
    assert legs[0] == pytest.approx(METAL_OHM * 0.25 + POLY_OHM)
    assert legs[1] == pytest.approx(METAL_OHM * 0.25)
    assert legs[2] == pytest.approx(METAL_OHM * 0.5)
    assert sum(legs) == pytest.approx(POLY_OHM + METAL_OHM)


def test_legs_fall_back_to_the_plain_star_without_a_poly_term():
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    metal_only = [{"layer": "metal0", "resistance_ohm": 100.0}]
    assert _legs(100.0, 40.0, built.refs, frozenset(), by_layer=metal_only) == [
        pytest.approx(50.0),
        pytest.approx(50.0),
    ]
    assert _legs(100.0, 40.0, built.refs, frozenset(), by_layer=None) == [
        pytest.approx(50.0),
        pytest.approx(50.0),
    ]


def test_legs_fall_back_to_the_plain_star_when_every_leg_is_a_gate():
    built = _mixed_circuit([("M", "G")])
    assert _legs(1010.0, DEAD_END_OHM, built.refs, frozenset()) == [
        pytest.approx(1010.0)
    ]


def test_legs_fall_back_to_the_plain_star_when_no_leg_is_a_gate():
    built = _mixed_circuit([("R", "A"), ("R", "B")])
    assert _legs(1010.0, DEAD_END_OHM, built.refs, frozenset()) == [
        pytest.approx(505.0),
        pytest.approx(505.0),
    ]


def test_legs_keep_through_poly_on_the_backbone():
    """Only the measured dead-end part moves. Of the 1000 ohm poly term 400
    is dead-end gate branch; the other 600 joins non-gate ports and is in
    every leg's backbone with the 10 ohm of metal (610 * 0.5 per leg), so the
    non-gate leg keeps 305 ohm where moving the whole poly term would have
    left it 5."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    legs = _legs(POLY_OHM + METAL_OHM, 400.0, built.refs, frozenset())
    assert legs == [pytest.approx(305.0 + 400.0), pytest.approx(305.0)]
    assert sum(legs) == pytest.approx(POLY_OHM + METAL_OHM)


def test_legs_use_the_plain_star_when_nothing_is_dead_end():
    """`0.0` measured (every poly fragment that touches a gate also joins
    non-gate ports) and `None` (not measured) are the pre-#9918 legs."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    for dead_end in (0.0, None):
        assert _legs(1010.0, dead_end, built.refs, frozenset()) == [
            pytest.approx(505.0),
            pytest.approx(505.0),
        ]


def test_hub_only_non_gate_leg_does_not_trigger_the_split():
    """A `drop-r`/`drop-r-body` net whose only non-gate terminal stays on
    the hub has no non-gate *leg* to keep the poly off, so the gate leg
    keeps the whole total."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    assert _legs(1010.0, DEAD_END_OHM, built.refs, frozenset({1})) == [
        pytest.approx(1010.0),
        0.0,
    ]


# ---------------------------------------------------------------------------
# `_inject_parasitics` level
# ---------------------------------------------------------------------------


def _inject(terminals, entry_extra=None, variants=None):
    built = _mixed_circuit(terminals)
    entry = {
        "net_id": built.net.cluster_id,
        "net": "N",
        "resistance_ohm": POLY_OHM + METAL_OHM,
        "capacitance_ff": 2.0,
    }
    entry.update(entry_extra or {})
    if "by_layer" in entry:
        entry["by_layer"] = [dict(layer) for layer in entry["by_layer"]]
    return _inject_parasitics(kdb, built.circuit, [entry], [], "0", variants=variants)


def test_inject_keeps_gate_poly_off_the_non_gate_leg_and_flags_the_net():
    report = _inject(
        [("M", "G"), ("R", "A")],
        {"by_layer": MIXED_BY_LAYER, "poly_dead_end_ohm": DEAD_END_OHM},
    )
    (entry,) = report["nets"]
    legs = {
        (t["device"], t["terminal"]): t["resistance_ohm"] for t in entry["terminals"]
    }
    # Pre-#9918 both legs were `1010 * 0.5 = 505` ohm.
    assert legs[("R", "A")] == pytest.approx(METAL_OHM * 0.5, abs=1e-4)
    assert legs[("M", "G")] == pytest.approx(METAL_OHM * 0.5 + POLY_OHM, abs=1e-4)
    assert sum(legs.values()) == pytest.approx(entry["resistance_ohm"], abs=1e-4)
    # `resistance_ohm` and `by_layer[]` are the measured values, unchanged.
    assert entry["resistance_ohm"] == pytest.approx(POLY_OHM + METAL_OHM)
    assert [e["resistance_ohm"] for e in entry["by_layer"]] == [POLY_OHM, METAL_OHM]

    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "flagged"
    assert dominance["cause"] == "gate_poly"
    assert dominance["poly_resistance_ohm"] == pytest.approx(POLY_OHM)
    assert dominance["metal_resistance_ohm"] == pytest.approx(METAL_OHM)
    assert dominance["poly_dead_end_ohm"] == pytest.approx(DEAD_END_OHM)
    assert dominance["gate_terminal_count"] == 1
    assert dominance["non_gate_terminal_count"] == 1
    assert dominance["non_gate_terminals"] == ["R.A"]
    assert dominance["details_truncated"] is False
    assert "dead-end gate poly" in dominance["reason"]
    assert report["integrity"]["poly_dominant_nets"] == 1
    assert report["integrity"]["nets_with_findings"] == 1


def test_inject_keeps_through_poly_on_the_non_gate_leg():
    """Judge finding 1 at the injection level: with 600 of the 1000 ohm poly
    on a path between non-gate ports, the non-gate leg keeps its share of
    that 600 -- the legs of the resistor head are not stripped of the poly
    that carries the current."""
    report = _inject(
        [("M", "G"), ("R", "A")],
        {"by_layer": MIXED_BY_LAYER, "poly_dead_end_ohm": 400.0},
    )
    (entry,) = report["nets"]
    legs = {
        (t["device"], t["terminal"]): t["resistance_ohm"] for t in entry["terminals"]
    }
    assert legs[("R", "A")] == pytest.approx(305.0, abs=1e-4)
    assert legs[("M", "G")] == pytest.approx(705.0, abs=1e-4)
    assert sum(legs.values()) == pytest.approx(entry["resistance_ohm"], abs=1e-4)
    assert entry["integrity"]["poly_dominance"]["poly_dead_end_ohm"] == 400.0


def test_inject_gate_only_net_keeps_the_plain_star():
    report = _inject(
        [("M", "G")], {"by_layer": MIXED_BY_LAYER, "poly_dead_end_ohm": DEAD_END_OHM}
    )
    (entry,) = report["nets"]
    (leg,) = entry["terminals"]
    assert leg["resistance_ohm"] == pytest.approx(POLY_OHM + METAL_OHM)
    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "not_applicable"
    assert dominance["reason"].startswith("no non-gate leg")
    assert report["integrity"]["poly_dominant_nets"] == 0
    assert report["integrity"]["nets_with_findings"] == 0


def test_inject_without_a_dead_end_measurement_keeps_the_plain_star():
    """A breakdown but no `poly_dead_end_ohm` (a caller that never ran Pass
    1's measurement): the plain star, and the finding says why."""
    report = _inject([("M", "G"), ("R", "A")], {"by_layer": MIXED_BY_LAYER})
    (entry,) = report["nets"]
    assert [t["resistance_ohm"] for t in entry["terminals"]] == [505.0, 505.0]
    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "flagged"
    assert dominance["poly_dead_end_ohm"] is None
    assert "no dead-end gate poly was measured" in dominance["reason"]


def test_inject_without_a_breakdown_keeps_the_plain_star():
    report = _inject([("M", "G"), ("R", "A")])
    (entry,) = report["nets"]
    assert [t["resistance_ohm"] for t in entry["terminals"]] == [505.0, 505.0]
    # No poly term, no metal term: nothing to compare, and no finding.
    assert entry["integrity"]["poly_dominance"]["status"] == "pass"
    assert report["integrity"]["poly_dominant_nets"] == 0


# ---------------------------------------------------------------------------
# `drop-r-body`: the finding reads the legs the emitter wrote
# ---------------------------------------------------------------------------

DROP_BODY = parse_parasitic_variants(["drop-r-body:N"], ValueError)
DEAD_ENTRY = {"by_layer": MIXED_BY_LAYER, "poly_dead_end_ohm": DEAD_END_OHM}


def test_inject_gate_and_hub_only_body_is_a_gate_only_net_to_the_finding():
    """Review finding 2. A MOS4 whose gate and body share the net, with
    `drop-r-body`: the body stays on the hub at 0 ohm and the gate gets the
    only leg, all 1,010 ohm of it. The star made no split and there is no
    non-gate leg to keep the poly off, so the finding must not call the net a
    mixed-leg star, list `M.B` as its non-gate leg, or count it a finding."""
    report = _inject([("M", "G"), ("M", "B")], DEAD_ENTRY, DROP_BODY)
    (entry,) = report["nets"]
    legs = {
        (t["device"], t["terminal"]): t["resistance_ohm"] for t in entry["terminals"]
    }
    assert legs[("M", "B")] == 0.0
    assert legs[("M", "G")] == pytest.approx(POLY_OHM + METAL_OHM, abs=1e-4)
    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "not_applicable"
    assert dominance["cause"] is None
    assert dominance["reason"].startswith("no non-gate leg")
    assert dominance["gate_terminal_count"] == 1
    assert dominance["non_gate_terminal_count"] == 0
    assert dominance["non_gate_terminals"] == []
    assert report["integrity"]["poly_dominant_nets"] == 0
    assert report["integrity"]["nets_with_findings"] == 0


def test_inject_without_the_variant_the_body_is_a_non_gate_leg():
    """The control: the same net without `drop-r-body` emits a leg for the
    body, so the star splits and the finding lists it."""
    report = _inject([("M", "G"), ("M", "B")], DEAD_ENTRY)
    (entry,) = report["nets"]
    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "flagged"
    assert dominance["non_gate_terminals"] == ["M.B"]
    assert report["integrity"]["nets_with_findings"] == 1


def test_inject_hub_only_body_beside_a_real_non_gate_leg_is_left_out_of_the_list():
    """With a resistor terminal on the net as well, `drop-r-body` still
    leaves the star split between the gate and that terminal: the finding
    lists the resistor, not the body that has no leg."""
    report = _inject([("M", "G"), ("M", "B"), ("R", "A")], DEAD_ENTRY, DROP_BODY)
    (entry,) = report["nets"]
    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "flagged"
    assert dominance["gate_terminal_count"] == 1
    assert dominance["non_gate_terminals"] == ["R.A"]
    assert dominance["non_gate_terminal_count"] == 1
    legs = {
        (t["device"], t["terminal"]): t["resistance_ohm"] for t in entry["terminals"]
    }
    assert legs[("M", "B")] == 0.0
    assert legs[("R", "A")] == pytest.approx(METAL_OHM * 0.5, abs=1e-4)
    assert report["integrity"]["nets_with_findings"] == 1
