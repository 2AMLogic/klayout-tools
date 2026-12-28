"""The `poly_dominance` integrity finding on hand-built records (issue #9918).

`parasitics.nets[].integrity.poly_dominance` reports a net whose poly series-R
term exceeds its metal term while it has non-gate terminals, whatever the
emitted topology did with the poly. `cause` separates a poly resistor's own
routing (`resistor_routing`, no MOS gate leg: expected) from gate poly
(`gate_poly`), and `reason` names the topology's treatment: the lumped star's
dead-end split, the distributed ladder's plain conservation, or neither.
Companion to `tests/test_extract_star_gate_poly.py` (the leg split) and the
sky130 end-to-end cases in `tests/test_extract_star_gate_poly_report.py`.
"""

from __future__ import annotations

from klayout_tools.parasitic_integrity import (
    GROUND_OWNER,
    MAX_DETAIL_ITEMS,
    IntegrityRecordBuilder,
    ParasiticNetworkRecord,
    check_parasitic_network,
    empty_integrity_summary,
)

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
        "poly_dead_end_ohm": 1000.0,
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
    assert block["cause"] == "gate_poly"
    assert block["poly_resistance_ohm"] == 1000.0
    assert block["metal_resistance_ohm"] == 10.0
    assert block["poly_dead_end_ohm"] == 1000.0
    assert block["gate_terminal_count"] == 1
    assert block["non_gate_terminal_count"] == 1
    assert block["non_gate_terminals"] == ["R.A"]
    assert block["details_truncated"] is False
    assert block["reason"].startswith("poly series R exceeds metal series R")
    assert "kept the measured dead-end gate poly" in block["reason"]
    assert "--resistance-graph" in block["reason"]
    assert result["poly_dominant_nets"] == 1
    assert result["nets_with_findings"] == 1


def test_integrity_reports_resistor_routing_on_a_net_without_a_gate_leg():
    """Review finding 2: the measured condition is reported on any net with
    non-gate terminals, gate or not. With no gate leg the cause is the net's
    own routing -- a poly resistor's node is poly-dominated by construction
    -- so the status is `expected`: it counts in `poly_dominant_nets` but is
    not a finding (`tests/test_pex.py` pins that a healthy extraction trips
    nothing, and a poly resistor is healthy)."""
    result, block = _dominance(
        _mixed_net_builder(gate_terminal_count=0, poly_dead_end_ohm=None)
    )
    assert block["status"] == "expected"
    assert block["cause"] == "resistor_routing"
    assert block["gate_terminal_count"] == 0
    assert block["poly_dead_end_ohm"] is None
    assert block["reason"].startswith("poly series R exceeds metal series R")
    assert "no MOS gate leg" in block["reason"]
    assert "expected" in block["reason"]
    assert result["poly_dominant_nets"] == 1
    assert result["nets_with_findings"] == 0


def test_integrity_counts_expected_routing_beside_a_flagged_gate_net():
    """Both causes are poly-dominated nets; only the gate one is a finding."""
    b = _mixed_net_builder()
    hub = b.add_node("R", 2)
    leg = b.add_node("R__t0", 2)
    b.add_resistor("R_t0", leg, hub, 60.0, 2)
    b.add_net(
        2,
        "R",
        "lumped",
        (leg,),
        0.0,
        poly_resistance_ohm=50.0,
        metal_resistance_ohm=10.0,
        gate_terminal_count=0,
        non_gate_terminals=("R.B",),
    )
    result = check_parasitic_network(b.build(ParasiticNetworkRecord()))
    assert [n["poly_dominance"]["status"] for n in result["nets"]] == [
        "flagged",
        "expected",
    ]
    assert result["poly_dominant_nets"] == 2
    assert result["nets_with_findings"] == 1


def test_integrity_reason_names_the_distributed_ladder_not_the_star():
    """Judge finding 3: a ladder conserves the whole total along its
    segments, so the star-correction wording would describe a topology that
    was not written. The measured dominance is still reported, and so is the
    dead-end figure, but the reason says nothing was moved."""
    result, block = _dominance(_mixed_net_builder(rc_model="distributed"))
    assert block["status"] == "flagged"
    assert block["cause"] == "gate_poly"
    assert block["poly_dead_end_ohm"] == 1000.0
    assert "distributed ladder" in block["reason"]
    assert "no gate-poly correction is applied" in block["reason"]
    assert "star kept" not in block["reason"]
    assert result["poly_dominant_nets"] == 1


def test_integrity_reason_without_a_dead_end_measurement_names_the_fallback():
    _, block = _dominance(_mixed_net_builder(poly_dead_end_ohm=None))
    assert block["status"] == "flagged"
    assert "retained the full poly budget" in block["reason"]
    assert "connectivity for the split could not be established" in block["reason"]


def test_integrity_reason_with_a_zero_measurement_names_the_shared_budget():
    _, block = _dominance(_mixed_net_builder(poly_dead_end_ohm=0.0))
    assert block["status"] == "flagged"
    assert "found no removable dead-end gate poly" in block["reason"]
    assert "kept the full poly budget" in block["reason"]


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


def test_integrity_is_not_applicable_without_a_non_gate_leg():
    result, block = _dominance(_mixed_net_builder(non_gate_terminals=()))
    assert block["status"] == "not_applicable"
    assert block["cause"] is None
    assert block["reason"].startswith("no non-gate leg")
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
        poly_dead_end_ohm=1000.0,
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
    assert block["cause"] is None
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
