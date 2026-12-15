"""Gate poly goes to the gate legs of a lumped star (issue #9918).

`--parasitics` sums a net's series R over its conductor roles -- poly
included, minus the MOS *channel* (#226) -- and distributes the total as a
star, one leg per device terminal, weighted by position. A multi-finger
device's gate comb and its gate lead are poly outside the channel, so on a
net that ties several gates to a terminal carrying DC current (a resistor
divider node with gate fingers on it) the poly term dominated
`resistance_ohm` and the star put it in series with the resistor heads.

The fix is the "each terminal's own path" option of the issue: a net with
both MOS gate and non-gate terminals splits its budget into a backbone part
(every non-poly role) and the poly part, the poly is re-weighted over the
gate legs alone, and a non-gate leg carries metal only. The legs still sum
to the net's total. `parasitics.integrity` additionally reports a
`poly_dominance` finding when a gate-bearing net's poly term exceeds its
metal term while it has non-gate terminals.

This module pins the pure helpers on hand-built `by_layer` lists and an
in-memory circuit (no GDS deck), the `poly_dominance` block on hand-built
integrity records, and `_inject_parasitics` on that circuit; the sky130
end-to-end case lives in `tests/test_extract_star_gate_poly_report.py`.
"""

from __future__ import annotations

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools.extract_parasitics import _inject_parasitics
from klayout_tools.extract_star_gate_poly import (
    gate_terminal_flags,
    metal_resistance_ohm,
    poly_dominance_fields,
    poly_resistance_ohm,
    poly_resistance_share,
    star_leg_resistances,
)
from klayout_tools.parasitic_integrity import (
    GROUND_OWNER,
    MAX_DETAIL_ITEMS,
    IntegrityRecordBuilder,
    ParasiticNetworkRecord,
    check_parasitic_network,
    empty_integrity_summary,
)

#: A gate-bearing net's `by_layer[]`: the poly term dwarfs the metal.
POLY_OHM, METAL_OHM = 1000.0, 10.0
MIXED_BY_LAYER = [
    {"layer": "poly", "resistance_ohm": POLY_OHM, "capacitance_ff": 1.0},
    {"layer": "metal0", "resistance_ohm": METAL_OHM, "capacitance_ff": 1.0},
]


# ---------------------------------------------------------------------------
# Pure helpers: the role terms and the poly share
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
    assert poly_resistance_share(None) == 0.0
    assert poly_resistance_share([]) == 0.0
    assert poly_resistance_share([{"layer": "poly", "resistance_ohm": 0.0}]) == 0.0


def test_poly_share_is_the_poly_fraction_of_the_role_sum():
    assert poly_resistance_share(MIXED_BY_LAYER) == pytest.approx(1000.0 / 1010.0)
    only_poly = [{"layer": "poly", "resistance_ohm": 4.0}]
    assert poly_resistance_share(only_poly) == pytest.approx(1.0)
    # A single-pass iterable is fine: the breakdown is read once.
    assert poly_resistance_share(iter(MIXED_BY_LAYER)) == pytest.approx(1000.0 / 1010.0)


# ---------------------------------------------------------------------------
# Terminal census and leg resistances on an in-memory circuit
# ---------------------------------------------------------------------------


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
    fields = poly_dominance_fields(MIXED_BY_LAYER, built.refs)
    assert fields["poly_resistance_ohm"] == pytest.approx(POLY_OHM)
    assert fields["metal_resistance_ohm"] == pytest.approx(METAL_OHM)
    assert fields["gate_terminal_count"] == 1
    assert fields["non_gate_terminals"] == ("M.D", "R.A")


def test_legs_put_the_poly_on_the_gate_leg_only():
    """The split: the backbone keeps the position weights over every leg,
    the poly is re-weighted over the gates. One gate and one non-gate
    terminal sit 10 um apart, so both weights are `0.5`, and the lone gate
    leg carries the whole poly term."""
    total = POLY_OHM + METAL_OHM
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    assert star_leg_resistances(total, MIXED_BY_LAYER, built.refs, frozenset()) == [
        pytest.approx(METAL_OHM * 0.5 + POLY_OHM),
        pytest.approx(METAL_OHM * 0.5),
    ]
    # The legs follow the refs' order, whatever terminals were connected first.
    built = _mixed_circuit([("R", "A"), ("M", "G")])
    assert gate_terminal_flags(built.refs) == [True, False]
    assert star_leg_resistances(total, MIXED_BY_LAYER, built.refs, frozenset()) == [
        pytest.approx(METAL_OHM * 0.5 + POLY_OHM),
        pytest.approx(METAL_OHM * 0.5),
    ]


def test_legs_still_sum_to_the_total_with_two_non_gate_terminals():
    """G and D share the MOS placement (x = 0), R sits at x = 10: the
    centroid is at 10/3 and the position weights are 0.25, 0.25, 0.5. The
    lone gate leg takes the whole poly term on top of its backbone share."""
    built = _mixed_circuit([("M", "G"), ("M", "D"), ("R", "A")])
    legs = star_leg_resistances(
        POLY_OHM + METAL_OHM, MIXED_BY_LAYER, built.refs, frozenset()
    )
    assert legs[0] == pytest.approx(METAL_OHM * 0.25 + POLY_OHM)
    assert legs[1] == pytest.approx(METAL_OHM * 0.25)
    assert legs[2] == pytest.approx(METAL_OHM * 0.5)
    assert sum(legs) == pytest.approx(POLY_OHM + METAL_OHM)


def test_legs_fall_back_to_the_plain_star_without_a_poly_term():
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    metal_only = [{"layer": "metal0", "resistance_ohm": 100.0}]
    assert star_leg_resistances(100.0, metal_only, built.refs, frozenset()) == [
        pytest.approx(50.0),
        pytest.approx(50.0),
    ]
    assert star_leg_resistances(100.0, None, built.refs, frozenset()) == [
        pytest.approx(50.0),
        pytest.approx(50.0),
    ]


def test_legs_fall_back_to_the_plain_star_when_every_leg_is_a_gate():
    built = _mixed_circuit([("M", "G")])
    assert star_leg_resistances(1010.0, MIXED_BY_LAYER, built.refs, frozenset()) == [
        pytest.approx(1010.0)
    ]


def test_legs_fall_back_to_the_plain_star_when_no_leg_is_a_gate():
    built = _mixed_circuit([("R", "A"), ("R", "B")])
    assert star_leg_resistances(1010.0, MIXED_BY_LAYER, built.refs, frozenset()) == [
        pytest.approx(505.0),
        pytest.approx(505.0),
    ]


def test_hub_only_non_gate_leg_does_not_trigger_the_split():
    """A `drop-r`/`drop-r-body` net whose only non-gate terminal stays on
    the hub has no non-gate *leg* to keep the poly off, so the gate leg
    keeps the whole total."""
    built = _mixed_circuit([("M", "G"), ("R", "A")])
    assert star_leg_resistances(1010.0, MIXED_BY_LAYER, built.refs, frozenset({1})) == [
        pytest.approx(1010.0),
        0.0,
    ]


# ---------------------------------------------------------------------------
# `_inject_parasitics` level
# ---------------------------------------------------------------------------


def _inject(terminals, entry_extra=None):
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
    return _inject_parasitics(kdb, built.circuit, [entry], [], "0")


def test_inject_keeps_gate_poly_off_the_non_gate_leg_and_flags_the_net():
    report = _inject([("M", "G"), ("R", "A")], {"by_layer": MIXED_BY_LAYER})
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
    assert dominance["poly_resistance_ohm"] == pytest.approx(POLY_OHM)
    assert dominance["metal_resistance_ohm"] == pytest.approx(METAL_OHM)
    assert dominance["non_gate_terminal_count"] == 1
    assert dominance["non_gate_terminals"] == ["R.A"]
    assert dominance["details_truncated"] is False
    assert "--resistance-graph" in dominance["reason"]
    assert report["integrity"]["poly_dominant_nets"] == 1
    assert report["integrity"]["nets_with_findings"] == 1


def test_inject_gate_only_net_keeps_the_plain_star():
    report = _inject([("M", "G")], {"by_layer": MIXED_BY_LAYER})
    (entry,) = report["nets"]
    (leg,) = entry["terminals"]
    assert leg["resistance_ohm"] == pytest.approx(POLY_OHM + METAL_OHM)
    dominance = entry["integrity"]["poly_dominance"]
    assert dominance["status"] == "not_applicable"
    assert dominance["reason"].startswith("no non-gate leg")
    assert report["integrity"]["poly_dominant_nets"] == 0
    assert report["integrity"]["nets_with_findings"] == 0


def test_inject_without_a_breakdown_keeps_the_plain_star():
    report = _inject([("M", "G"), ("R", "A")])
    (entry,) = report["nets"]
    assert [t["resistance_ohm"] for t in entry["terminals"]] == [505.0, 505.0]
    # No poly term, no metal term: nothing to compare, and no finding.
    assert entry["integrity"]["poly_dominance"]["status"] == "pass"
    assert report["integrity"]["poly_dominant_nets"] == 0


# ---------------------------------------------------------------------------
# Integrity checker: the `poly_dominance` block on a hand-built record
# ---------------------------------------------------------------------------


def _mixed_net_builder(*, rc_model="lumped", **overrides):
    """One two-leg star net (`N`) with the `poly_dominance` inputs of a
    gate-bearing, poly-dominated net, plus any ``overrides``."""
    b = IntegrityRecordBuilder()
    ground = b.add_node("vsubs", GROUND_OWNER)
    hub = b.add_node("N", 1)
    gate = b.add_node("N__t0", 1)
    head = b.add_node("N__t1", 1)
    b.add_resistor("N_t0", gate, hub, 1005.0, 1)
    b.add_resistor("N_t1", head, hub, 5.0, 1)
    b.add_ground_capacitor("N", hub, ground, 2.0, 1)
    kwargs = {
        "poly_resistance_ohm": 1000.0,
        "metal_resistance_ohm": 10.0,
        "gate_terminal_count": 1,
        "non_gate_terminals": ("R.A",),
    }
    kwargs.update(overrides)
    b.add_net(1, "N", rc_model, (gate, head), 2.0, **kwargs)
    return b


def _dominance(builder, **record_overrides):
    result = check_parasitic_network(
        builder.build(ParasiticNetworkRecord(**record_overrides))
    )
    return result, result["nets"][0]["poly_dominance"]


def test_integrity_flags_poly_above_metal_on_a_mixed_net():
    result, block = _dominance(_mixed_net_builder())
    assert block["status"] == "flagged"
    assert block["poly_resistance_ohm"] == 1000.0
    assert block["metal_resistance_ohm"] == 10.0
    assert block["non_gate_terminal_count"] == 1
    assert block["non_gate_terminals"] == ["R.A"]
    assert block["details_truncated"] is False
    assert block["reason"].startswith("poly series R exceeds metal series R")
    assert "--resistance-graph" in block["reason"]
    assert result["poly_dominant_nets"] == 1
    assert result["nets_with_findings"] == 1


def test_integrity_passes_poly_at_or_below_metal():
    for poly, metal in ((10.0, 10.0), (5.0, 10.0), (0.0, 0.0)):
        result, block = _dominance(
            _mixed_net_builder(poly_resistance_ohm=poly, metal_resistance_ohm=metal)
        )
        assert block["status"] == "pass", (poly, metal)
        assert block["reason"] is None
        assert result["poly_dominant_nets"] == 0
        assert result["nets_with_findings"] == 0


def test_integrity_counts_a_flagged_net_once_alongside_other_findings():
    b = _mixed_net_builder()
    stray = b.add_node("N_bad", 1)
    b.add_resistor("N_bad", stray, stray, -1.0, 1)
    result = check_parasitic_network(b.build(ParasiticNetworkRecord()))
    assert result["poly_dominant_nets"] == 1
    assert result["suspicious_resistors"] == 1
    assert result["nets_with_findings"] == 1


@pytest.mark.parametrize(
    ("overrides", "reason_prefix"),
    [
        ({"gate_terminal_count": 0}, "no MOS gate leg"),
        ({"non_gate_terminals": ()}, "no non-gate leg"),
    ],
)
def test_integrity_is_not_applicable_without_a_mixed_leg_set(overrides, reason_prefix):
    result, block = _dominance(_mixed_net_builder(**overrides))
    assert block["status"] == "not_applicable"
    assert block["reason"].startswith(reason_prefix)
    assert result["poly_dominant_nets"] == 0
    assert result["nets_with_findings"] == 0


def test_integrity_is_not_applicable_without_leg_resistors():
    b = _mixed_net_builder()
    b.add_net(
        2,
        "D",
        "lumped",
        (),
        0.0,
        network_dropped=True,
        poly_resistance_ohm=1000.0,
        metal_resistance_ohm=10.0,
        gate_terminal_count=1,
        non_gate_terminals=("R.A",),
    )
    result = check_parasitic_network(b.build(ParasiticNetworkRecord()))
    block = result["nets"][1]["poly_dominance"]
    assert block["status"] == "not_applicable"
    assert block["reason"] == "no leg resistors emitted for this net"
    assert result["poly_dominant_nets"] == 1
    assert result["nets_with_findings"] == 1


def test_integrity_is_not_applicable_on_a_reduced_net():
    result, block = _dominance(_mixed_net_builder(rc_model="reduced"))
    assert block["status"] == "not_applicable"
    assert block["reason"].startswith("reduced network")
    assert result["poly_dominant_nets"] == 0
    assert result["nets_with_findings"] == 0


def test_integrity_is_not_applicable_for_a_non_finite_role_term():
    result, block = _dominance(_mixed_net_builder(poly_resistance_ohm=float("nan")))
    assert block["status"] == "not_applicable"
    assert block["poly_resistance_ohm"] is None
    assert block["reason"] == "poly or metal series term is not finite"


def test_integrity_truncates_the_terminal_list_but_keeps_the_count():
    terminals = tuple(f"R{i}.A" for i in range(MAX_DETAIL_ITEMS + 5))
    result, block = _dominance(_mixed_net_builder(non_gate_terminals=terminals))
    assert block["status"] == "flagged"
    assert block["non_gate_terminal_count"] == MAX_DETAIL_ITEMS + 5
    assert block["non_gate_terminals"] == list(terminals[:MAX_DETAIL_ITEMS])
    assert block["details_truncated"] is True


def test_integrity_legacy_record_without_the_census_is_not_applicable():
    b = IntegrityRecordBuilder()
    hub = b.add_node("N", 1)
    leg = b.add_node("N__t0", 1)
    b.add_resistor("N_t0", leg, hub, 1.0, 1)
    b.add_net(1, "N", "lumped", (leg,), 0.0)
    result, block = _dominance(b)
    assert block["status"] == "not_applicable"
    assert result["poly_dominant_nets"] == 0


def test_empty_summary_carries_the_new_counter():
    assert empty_integrity_summary()["poly_dominant_nets"] == 0
