"""`klt extract --parasitics-delay DEVICE.TERMINAL` (issue #9674): a first-order
Elmore driver->sink delay per net, and `parasitics.set_statistics` across the
nets a `--parasitics-net-pattern` selected.

The regression tests here build `parasitics.nets[]` entries by hand with known
R and C, so each expected value is the closed-form Elmore sum worked out in the
comment beside it -- not a number copied from the code under test. Units:
``ohm * fF = 1e-3 ps``, so 1000 ohm * 100 fF = 100 ps.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_base import ExtractError
from klayout_tools.extract_netselect import NetSelectors
from klayout_tools.extract_parasitic_body import parse_parasitic_variants
from klayout_tools.extract_parasitics_delay import (
    DelayDriver,
    attach_delays,
    elmore_delays,
    parse_delay_drivers,
)
from test_extract import (
    _extract_error_message,
    _extract_request_document,
    _make_inverter_layout,
    _run_extract_json,
    _write_gds,
)

# ---------------------------------------------------------------------------
# Fixtures: hand-built `parasitics.nets[]` entries
# ---------------------------------------------------------------------------


def _star_net(
    name: str,
    *,
    c_ff: float,
    legs: list[tuple[str, str, float]],
    net_id: int = 1,
    r_ohm: float = 0.0,
    coupled: tuple[float, ...] = (),
) -> dict:
    """A lumped-star net: ``legs`` is ``(device, terminal, leg_r_ohm)``; a 0 ohm
    leg is a hub-only terminal sitting on the hub itself."""
    return {
        "net": name,
        "net_id": net_id,
        "resistance_ohm": r_ohm,
        "capacitance_ff": c_ff,
        "inductance_nh": 0.0,
        "hub_net": name,
        "rc_model": "lumped",
        "terminals": [
            {
                "device": device,
                "terminal": terminal,
                "leg_net": name if leg_r == 0.0 else f"{name}__t{i}",
                "resistance_ohm": leg_r,
            }
            for i, (device, terminal, leg_r) in enumerate(legs)
        ],
        "segments": [],
        "coupled": [
            {"net": f"agg{i}", "capacitance_ff": c} for i, c in enumerate(coupled)
        ],
    }


def _ladder_net(name: str, *, node_c_ff: list[float], seg_r_ohm: list[float]) -> dict:
    """A distributed ladder with one terminal per position ``U<k>.A``; the
    middle position keeps the net's own name, like the real emitter."""
    mid = len(node_c_ff) // 2
    names = [name if k == mid else f"{name}__t{k}" for k in range(len(node_c_ff))]
    return {
        "net": name,
        "net_id": 1,
        "resistance_ohm": sum(seg_r_ohm),
        "capacitance_ff": sum(node_c_ff),
        "inductance_nh": 0.0,
        "hub_net": name,
        "rc_model": "distributed",
        "terminals": [
            {
                "device": f"U{k}",
                "terminal": "A",
                "leg_net": names[k],
                "order": k,
                "capacitance_ff": node_c_ff[k],
            }
            for k in range(len(node_c_ff))
        ],
        "segments": [
            {"net_a": names[k], "net_b": names[k + 1], "resistance_ohm": r}
            for k, r in enumerate(seg_r_ohm)
        ],
        "coupled": [],
    }


def _report(*nets: dict) -> dict:
    return {"nets": list(nets), "model": {"capacitance": "..."}}


def _attach(report, drivers, *, selectors=None, variants=None):
    warnings: list[str] = []
    attach_delays(
        report,
        parse_delay_drivers(drivers, parasitics=True),
        variants,
        selectors,
        warnings,
    )
    return warnings


def _delays(net: dict) -> dict[str, float | None]:
    return {f"{t['device']}.{t['terminal']}": t["delay_ps"] for t in net["terminals"]}


# ---------------------------------------------------------------------------
# Flag parsing
# ---------------------------------------------------------------------------


def test_parse_splits_on_the_last_dot_so_hierarchical_device_names_survive():
    assert parse_delay_drivers(["XI0.M1.D"], parasitics=True) == (
        DelayDriver("XI0.M1", "D"),
    )


def test_parse_not_given_is_an_empty_tuple():
    assert parse_delay_drivers(None, parasitics=False) == ()
    assert parse_delay_drivers([], parasitics=True) == ()


def test_parse_deduplicates_and_keeps_given_order():
    got = parse_delay_drivers(["B.Y", "A.Y", "B.Y"], parasitics=True)
    assert [d.spelling for d in got] == ["B.Y", "A.Y"]


@pytest.mark.parametrize("bad", ["M1", ".D", "M1.", "", "  "])
def test_parse_rejects_anything_but_device_dot_terminal(bad):
    with pytest.raises(ExtractError, match="--parasitics-delay"):
        parse_delay_drivers([bad], parasitics=True)


def test_parse_requires_parasitics():
    with pytest.raises(ExtractError, match="--parasitics-delay requires --parasitics"):
        parse_delay_drivers(["M1.D"], parasitics=False)


# ---------------------------------------------------------------------------
# The Elmore kernel
# ---------------------------------------------------------------------------


def test_elmore_kernel_matches_the_closed_form_on_an_rc_chain():
    # source -R1=100-> a(C=10) -R2=200-> b(C=30), in ohm / fF.
    #   T(a) = R1 * (Ca + Cb) = 100 * 40 = 4000 ohm.fF = 4.0 ps
    #   T(b) = T(a) + R2 * Cb = 4000 + 200 * 30 = 10000 ohm.fF = 10.0 ps
    got = elmore_delays(
        [("s", "a", 100.0), ("a", "b", 200.0)], {"a": 10.0, "b": 30.0}, "s"
    )
    assert got == pytest.approx({"s": 0.0, "a": 4.0, "b": 10.0})


def test_elmore_kernel_branches_only_share_the_common_path():
    # s -R=100-> m(C=0) with two leaves: x (R=50, C=20), y (R=70, C=40).
    #   T(m) = 100 * (20 + 40) = 6000;  T(x) = 6000 + 50*20 = 7000;
    #   T(y) = 6000 + 70*40 = 8800   (ohm.fF) -> 6.0 / 7.0 / 8.8 ps
    got = elmore_delays(
        [("s", "m", 100.0), ("m", "x", 50.0), ("m", "y", 70.0)],
        {"x": 20.0, "y": 40.0},
        "s",
    )
    assert got == pytest.approx({"s": 0.0, "m": 6.0, "x": 7.0, "y": 8.8})


def test_elmore_kernel_rejects_a_loop():
    with pytest.raises(ValueError, match="loop"):
        elmore_delays(
            [("s", "a", 1.0), ("a", "b", 1.0), ("b", "s", 1.0)], {"a": 1.0}, "s"
        )


# ---------------------------------------------------------------------------
# Per-net delay on the emitted star
# ---------------------------------------------------------------------------


def test_star_delay_is_driver_leg_r_times_hub_c_for_every_sink():
    # Driver leg 1000 ohm, hub C 100 fF; the sinks' own legs carry no
    # capacitance, so nothing past the hub adds delay:
    #   T = 1000 * 100 = 1e5 ohm.fF = 100 ps at every sink.
    net = _star_net(
        "bus0",
        c_ff=100.0,
        legs=[("D0", "Y", 1000.0), ("L0", "A", 500.0), ("L1", "A", 250.0)],
    )
    _attach(_report(net), ["D0.Y"])
    assert net["delay_ps"] == pytest.approx(100.0)
    assert net["delay_model"] == "elmore_star"
    assert net["delay_driver"] == "D0.Y"
    assert _delays(net) == pytest.approx({"D0.Y": 0.0, "L0.A": 100.0, "L1.A": 100.0})


def test_star_delay_counts_coupling_as_grounded_hub_capacitance():
    # Hub C = 100 ground + 30 + 20 coupling (neighbours held quiet) = 150 fF:
    #   T = 1000 * 150 = 150 ps.
    net = _star_net(
        "bus0",
        c_ff=100.0,
        legs=[("D0", "Y", 1000.0), ("L0", "A", 500.0)],
        coupled=(30.0, 20.0),
    )
    _attach(_report(net), ["D0.Y"])
    assert net["delay_ps"] == pytest.approx(150.0)


def test_star_delay_is_zero_for_a_hub_only_driver():
    # `drop-r` leaves every terminal on the hub: the source *is* the hub, so
    # there is no resistance between it and the capacitance.
    net = _star_net("bus0", c_ff=100.0, legs=[("D0", "Y", 0.0), ("L0", "A", 0.0)])
    _attach(_report(net), ["D0.Y"])
    assert net["delay_ps"] == 0.0


def test_star_delay_drops_ground_c_the_drop_c_ground_variant_did_not_emit():
    # `drop-c-ground` omits the ground capacitor, so only the 40 fF of coupling
    # is on the hub: T = 1000 * 40 = 40 ps -- not 1000 * 140.
    net = _star_net(
        "bus0",
        c_ff=100.0,
        legs=[("D0", "Y", 1000.0), ("L0", "A", 500.0)],
        coupled=(40.0,),
    )
    variants = parse_parasitic_variants(["drop-c-ground:bus0"], ExtractError)
    _attach(_report(net), ["D0.Y"], variants=variants)
    assert net["delay_ps"] == pytest.approx(40.0)


def test_star_delay_ignores_coupling_the_drop_c_coupling_variant_did_not_emit():
    # `coupled[]` still lists the pairs under `drop-c-coupling`, but no cc_*
    # capacitor is written, so the hub carries the 100 fF ground C alone:
    # T = 1000 * 100 = 100 ps -- not 1000 * 130.
    net = _star_net(
        "bus0",
        c_ff=100.0,
        legs=[("D0", "Y", 1000.0), ("L0", "A", 500.0)],
        coupled=(30.0,),
    )
    variants = parse_parasitic_variants(["drop-c-coupling"], ExtractError)
    _attach(_report(net), ["D0.Y"], variants=variants)
    assert net["delay_ps"] == pytest.approx(100.0)


def test_two_nets_of_known_r_and_c_give_the_hand_computed_delays_and_spread():
    a = _star_net(
        "bus0", c_ff=100.0, net_id=1, r_ohm=1500.0,
        legs=[("D0", "Y", 1000.0), ("L0", "A", 500.0)],
    )  # fmt: skip
    b = _star_net(
        "bus1", c_ff=150.0, net_id=2, r_ohm=2600.0,
        legs=[("D1", "Y", 2000.0), ("L1", "A", 600.0)],
    )  # fmt: skip
    report = _report(a, b)
    _attach(
        report,
        ["D0.Y", "D1.Y"],
        selectors=NetSelectors(parasitics_patterns=("bus*",)),
    )
    # T(bus0) = 1000 * 100 = 100 ps ; T(bus1) = 2000 * 150 = 300 ps.
    assert (a["delay_ps"], b["delay_ps"]) == pytest.approx((100.0, 300.0))
    stats = report["set_statistics"]
    assert stats["delay_ps"]["min"] == pytest.approx(100.0)
    assert stats["delay_ps"]["max"] == pytest.approx(300.0)
    assert stats["delay_ps"]["spread"] == pytest.approx(200.0)  # 300 - 100
    assert stats["c_ff"]["spread"] == pytest.approx(50.0)  # 150 - 100
    assert stats["r_ohm"]["spread"] == pytest.approx(1100.0)  # 2600 - 1500
    pair = stats["delay_ps"]["worst_adjacent_pair"]
    assert pair["nets"] == ["bus0", "bus1"]
    assert pair["delta"] == pytest.approx(200.0)


# ---------------------------------------------------------------------------
# Per-net delay on the --distributed-rc ladder
# ---------------------------------------------------------------------------


def test_ladder_delay_driver_at_the_end_walks_the_whole_chain():
    # C = 10/20/30 fF at positions 0/1/2; R01 = 100, R12 = 200 ohm. Driver U0:
    #   T(1) = 100 * (20 + 30)            = 5000 ohm.fF = 5.0 ps
    #   T(2) = T(1) + 200 * 30            = 11000       = 11.0 ps
    net = _ladder_net("n", node_c_ff=[10.0, 20.0, 30.0], seg_r_ohm=[100.0, 200.0])
    _attach(_report(net), ["U0.A"])
    assert net["delay_model"] == "elmore_ladder"
    assert _delays(net) == pytest.approx({"U0.A": 0.0, "U1.A": 5.0, "U2.A": 11.0})
    assert net["delay_ps"] == pytest.approx(11.0)  # the worst sink


def test_ladder_delay_driver_in_the_middle_splits_into_two_branches():
    # Driver U1: T(0) = 100 * 10 = 1.0 ps ; T(2) = 200 * 30 = 6.0 ps.
    net = _ladder_net("n", node_c_ff=[10.0, 20.0, 30.0], seg_r_ohm=[100.0, 200.0])
    _attach(_report(net), ["U1.A"])
    assert _delays(net) == pytest.approx({"U0.A": 1.0, "U1.A": 0.0, "U2.A": 6.0})
    assert net["delay_ps"] == pytest.approx(6.0)


def test_ladder_coupling_hangs_on_the_middle_node():
    # 40 fF of coupling lands on the middle node (U1, the net's own hub):
    # driver U0 -> T(1) = 100 * (20 + 40 + 30) = 9.0 ps.
    net = _ladder_net("n", node_c_ff=[10.0, 20.0, 30.0], seg_r_ohm=[100.0, 200.0])
    net["coupled"] = [{"net": "agg", "capacitance_ff": 40.0}]
    _attach(_report(net), ["U0.A"])
    assert _delays(net)["U1.A"] == pytest.approx(9.0)


# ---------------------------------------------------------------------------
# Not computable: null + warning, never a guess
# ---------------------------------------------------------------------------


def test_a_net_without_the_driver_gets_null_and_a_warning():
    net = _star_net("bus0", c_ff=100.0, legs=[("L0", "A", 500.0), ("L1", "A", 250.0)])
    warnings = _attach(_report(net), ["D0.Y"])
    assert net["delay_ps"] is None
    assert net["delay_model"] is None
    assert net["delay_driver"] is None
    assert all(t["delay_ps"] is None for t in net["terminals"])
    assert any("bus0" in w and "D0.Y" in w for w in warnings)


def test_a_driver_that_is_the_only_terminal_has_no_sink_and_yields_null():
    net = _star_net("bus0", c_ff=100.0, legs=[("D0", "Y", 1000.0)])
    warnings = _attach(_report(net), ["D0.Y"])
    assert net["delay_ps"] is None
    assert any("no sink" in w for w in warnings)


def test_two_requested_drivers_on_one_net_are_ambiguous_not_guessed():
    net = _star_net(
        "bus0",
        c_ff=100.0,
        legs=[("D0", "Y", 1000.0), ("D1", "Y", 800.0), ("L0", "A", 500.0)],
    )
    warnings = _attach(_report(net), ["D0.Y", "D1.Y"])
    assert net["delay_ps"] is None
    assert any("more than one" in w for w in warnings)


@pytest.mark.parametrize(
    ("patch", "needle"),
    [
        ({"rc_model": "reduced"}, "reduced"),
        ({"inductance_nh": 2.0}, "inductor"),
    ],
)
def test_a_model_elmore_cannot_describe_yields_null_and_a_warning(patch, needle):
    net = _star_net("bus0", c_ff=100.0, legs=[("D0", "Y", 1000.0), ("L0", "A", 5.0)])
    net.update(patch)
    warnings = _attach(_report(net), ["D0.Y"])
    assert net["delay_ps"] is None
    assert any(needle in w for w in warnings)


def test_a_driver_matching_no_net_at_all_is_called_out_once():
    nets = [
        _star_net("a", c_ff=1.0, legs=[("L0", "A", 1.0)], net_id=1),
        _star_net("b", c_ff=1.0, legs=[("L1", "A", 1.0)], net_id=2),
    ]
    warnings = _attach(_report(*nets), ["NOPE.Y"])
    assert len([w for w in warnings if "NOPE.Y" in w]) == 1


# ---------------------------------------------------------------------------
# Report-level fields
# ---------------------------------------------------------------------------


def test_the_report_names_the_delay_model_and_marks_it_an_estimate():
    net = _star_net("bus0", c_ff=100.0, legs=[("D0", "Y", 1000.0), ("L0", "A", 5.0)])
    report = _report(net)
    _attach(report, ["D0.Y"])
    assert report["delay"]["model"] == "elmore"
    assert report["delay"]["estimate"] is True
    assert report["delay"]["drivers"] == ["D0.Y"]
    assert "elmore_star" in report["model"]["delay"]
    assert "estimate" in report["model"]["delay"]
    assert "not a field solve" in report["model"]["delay"]


def test_without_the_flag_no_net_or_report_field_is_added():
    net = _star_net("bus0", c_ff=100.0, legs=[("D0", "Y", 1000.0), ("L0", "A", 5.0)])
    before = {k: v for k, v in net.items()}
    report = _report(net)
    _attach(report, None)
    assert net == before
    assert "delay" not in report
    assert "delay" not in report["model"]
    assert "set_statistics" not in report


# ---------------------------------------------------------------------------
# set_statistics
# ---------------------------------------------------------------------------


def _bus(*specs: tuple[str, float, float]) -> dict:
    nets = [
        _star_net(name, c_ff=c, r_ohm=r, net_id=i, legs=[("L", "A", 1.0)])
        for i, (name, c, r) in enumerate(specs)
    ]
    return _report(*nets)


def test_set_statistics_needs_more_than_one_pattern_matched_net():
    report = _bus(("bus0", 10.0, 1.0), ("other", 99.0, 9.0))
    _attach(report, None, selectors=NetSelectors(parasitics_patterns=("bus*",)))
    assert "set_statistics" not in report  # only bus0 matches


def test_set_statistics_is_absent_without_a_pattern_selector():
    report = _bus(("bus0", 10.0, 1.0), ("bus1", 12.0, 1.0))
    _attach(report, None, selectors=None)
    assert "set_statistics" not in report
    _attach(report, None, selectors=NetSelectors(critical_patterns=("bus*",)))
    assert "set_statistics" not in report


def test_set_statistics_covers_only_the_pattern_matched_nets():
    report = _bus(("bus0", 10.0, 1.0), ("bus1", 14.0, 3.0), ("other", 999.0, 99.0))
    _attach(report, None, selectors=NetSelectors(parasitics_patterns=("bus*",)))
    stats = report["set_statistics"]
    assert stats["net_count"] == 2
    assert stats["c_ff"]["min"] == 10.0
    assert stats["c_ff"]["max"] == 14.0
    assert stats["c_ff"]["spread"] == pytest.approx(4.0)  # 14 - 10
    assert stats["r_ohm"]["spread"] == pytest.approx(2.0)  # 3 - 1


def test_adjacency_is_natural_sorted_name_order_not_lexicographic():
    # Lexicographic order would be bus1, bus10, bus2 and pair bus10/bus2 at
    # the 5 -> 90 jump; natural order is bus1, bus2, bus10 and the biggest
    # step is bus2 -> bus10 (|90 - 20| = 70), against bus1 -> bus2 (|20 - 10|).
    report = _bus(("bus10", 90.0, 1.0), ("bus2", 20.0, 1.0), ("bus1", 10.0, 1.0))
    _attach(report, None, selectors=NetSelectors(parasitics_patterns=("bus*",)))
    pair = report["set_statistics"]["c_ff"]["worst_adjacent_pair"]
    assert pair["nets"] == ["bus2", "bus10"]
    assert pair["delta"] == pytest.approx(70.0)
    assert report["set_statistics"]["c_ff"]["spread"] == pytest.approx(80.0)


def test_a_quantity_missing_on_some_nets_is_computed_over_the_rest_and_listed():
    a = _star_net(
        "bus0", c_ff=1.0, net_id=1, legs=[("D0", "Y", 1000.0), ("L", "A", 1.0)]
    )
    b = _star_net("bus1", c_ff=1.0, net_id=2, legs=[("L", "A", 1.0)])  # no driver
    c = _star_net(
        "bus2", c_ff=1.0, net_id=3, legs=[("D2", "Y", 3000.0), ("L", "A", 1.0)]
    )
    report = _report(a, b, c)
    _attach(
        report,
        ["D0.Y", "D2.Y"],
        selectors=NetSelectors(parasitics_patterns=("bus*",)),
    )
    delay = report["set_statistics"]["delay_ps"]
    # bus0: 1000 * 1 = 1 ps; bus2: 3000 * 1 = 3 ps; bus1 has no driver.
    assert delay["min"] == pytest.approx(1.0)
    assert delay["max"] == pytest.approx(3.0)
    assert delay["spread"] == pytest.approx(2.0)
    assert delay["excluded_nets"] == ["bus1"]
    # bus1 is skipped, so bus0 and bus2 are the adjacent pair.
    assert delay["worst_adjacent_pair"]["nets"] == ["bus0", "bus2"]
    assert report["set_statistics"]["c_ff"]["excluded_nets"] == []


def test_delay_statistics_are_null_when_no_delay_was_requested():
    report = _bus(("bus0", 10.0, 1.0), ("bus1", 14.0, 3.0))
    _attach(report, None, selectors=NetSelectors(parasitics_patterns=("bus*",)))
    assert report["set_statistics"]["delay_ps"] is None
    assert report["set_statistics"]["c_ff"] is not None


def test_a_single_available_value_has_a_spread_of_zero_and_no_adjacent_pair():
    a = _star_net(
        "bus0", c_ff=1.0, net_id=1, legs=[("D0", "Y", 1000.0), ("L", "A", 1.0)]
    )
    b = _star_net("bus1", c_ff=1.0, net_id=2, legs=[("L", "A", 1.0)])
    report = _report(a, b)
    _attach(report, ["D0.Y"], selectors=NetSelectors(parasitics_patterns=("bus*",)))
    delay = report["set_statistics"]["delay_ps"]
    assert delay["spread"] == 0.0
    assert delay["worst_adjacent_pair"] is None


# ---------------------------------------------------------------------------
# End to end on the sky130 inverter (net A: two gate terminals, $1.G and $2.G)
# ---------------------------------------------------------------------------

_DELAY_NET_KEYS = ("delay_ps", "delay_model", "delay_driver")


@pytest.fixture
def inverter(tmp_path) -> str:
    return str(_write_gds(_make_inverter_layout(), tmp_path / "inv.gds"))


def _extract(inverter: str, tmp_path, name: str, **kwargs) -> dict:
    return run_extract(
        inverter,
        "sky130",
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        **kwargs,
    )


def _net(report: dict, name: str) -> dict:
    return next(n for n in report["parasitics"]["nets"] if n["net"] == name)


def _coupling_ff(net: dict) -> float:
    return sum(c["capacitance_ff"] for c in net["coupled"])


def _without_delay_fields(parasitics: dict) -> dict:
    """The ``parasitics`` block with everything ``--parasitics-delay`` adds
    taken back out, for comparison against a run that never had the flag."""
    out = json.loads(json.dumps(parasitics))
    out.pop("delay", None)
    out["model"].pop("delay", None)
    for net in out["nets"]:
        for key in _DELAY_NET_KEYS:
            net.pop(key, None)
        for terminal in net["terminals"]:
            terminal.pop("delay_ps", None)
    return out


def test_star_net_delay_is_the_driver_leg_r_times_the_hub_c(inverter, tmp_path):
    report = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])
    net = _net(report, "A")
    legs = {t["device"]: t for t in net["terminals"]}
    # Closed form from the report's own numbers (R in ohm, C in fF -> ps):
    #   T = R(driver leg) * (C(ground) + C(coupling)) * 1e-3
    expected = (
        legs["$1"]["resistance_ohm"]
        * (net["capacitance_ff"] + _coupling_ff(net))
        * 1e-3
    )
    assert expected > 0.0
    assert net["delay_ps"] == pytest.approx(expected, abs=1e-6)
    assert legs["$1"]["delay_ps"] == 0.0  # the driver
    assert legs["$2"]["delay_ps"] == pytest.approx(expected, abs=1e-6)
    assert net["delay_model"] == "elmore_star"
    assert net["delay_driver"] == "$1.G"


def test_nets_without_the_driver_are_null_with_one_aggregated_warning(
    inverter, tmp_path
):
    report = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])
    for name in ("VGND", "VPB", "VPWR"):
        net = _net(report, name)
        assert net["delay_ps"] is None
        assert net["delay_model"] is None
        assert all(t["delay_ps"] is None for t in net["terminals"])
    warned = [w for w in report["warnings"] if w.startswith("--parasitics-delay")]
    assert len(warned) == 1  # one per reason, not one per net
    assert "'VGND'" in warned[0]
    assert "$1.G" in warned[0]


def test_the_delay_fields_change_nothing_else_in_the_report_or_netlist(
    inverter, tmp_path
):
    base = _extract(inverter, tmp_path, "base")
    report = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])
    assert report["netlist_sha256"] == base["netlist_sha256"]
    assert _without_delay_fields(report["parasitics"]) == base["parasitics"]
    assert "delay" not in base["parasitics"]
    assert "delay" not in base["parasitics"]["model"]
    assert not any(k in n for n in base["parasitics"]["nets"] for k in _DELAY_NET_KEYS)


def test_the_report_names_the_model_and_marks_it_an_estimate(inverter, tmp_path):
    parasitics = _extract(inverter, tmp_path, "d", parasitics_delay=["$1.G"])[
        "parasitics"
    ]
    assert parasitics["delay"] == {
        "model": "elmore",
        "estimate": True,
        "unit": "ps",
        "drivers": ["$1.G"],
    }
    assert "elmore_star" in parasitics["model"]["delay"]
    assert "not a field solve" in parasitics["model"]["delay"]


def test_distributed_rc_net_uses_the_ladder_model(inverter, tmp_path):
    report = _extract(
        inverter,
        tmp_path,
        "ladder",
        critical_nets=["A"],
        distributed_rc=True,
        parasitics_delay=["$1.G"],
    )
    net = _net(report, "A")
    assert net["rc_model"] == "distributed"
    assert net["delay_model"] == "elmore_ladder"
    (segment,) = net["segments"]
    driver, sink = (
        next(t for t in net["terminals"] if t["device"] == device)
        for device in ("$1", "$2")
    )
    # Two nodes joined by one segment: the driver's own C is not charged
    # through it, so T(sink) = R(segment) * C(sink node) -- and coupling hangs
    # on the middle node, which is whichever terminal `pin_order` names.
    sink_c = sink["capacitance_ff"] + (
        _coupling_ff(net) if sink["order"] == net["pin_order"] else 0.0
    )
    expected = segment["resistance_ohm"] * sink_c * 1e-3
    assert expected > 0.0
    assert sink["delay_ps"] == pytest.approx(expected, abs=1e-6)
    assert driver["delay_ps"] == 0.0
    assert net["delay_ps"] == pytest.approx(expected, abs=1e-6)


def test_set_statistics_follow_a_pattern_that_matches_several_nets(inverter, tmp_path):
    report = _extract(inverter, tmp_path, "s", parasitics_net_patterns=["V*"])
    stats = report["parasitics"]["set_statistics"]
    caps = {
        n["net"]: n["capacitance_ff"]
        for n in report["parasitics"]["nets"]
        if n["net"].startswith("V")
    }
    assert stats["net_count"] == len(caps) == 3
    assert stats["adjacency"] == "natural-sorted net name"
    assert stats["c_ff"]["min"] == min(caps.values())
    assert stats["c_ff"]["max"] == max(caps.values())
    assert stats["c_ff"]["spread"] == pytest.approx(
        max(caps.values()) - min(caps.values()), abs=1e-6
    )
    assert stats["delay_ps"] is None  # --parasitics-delay was not given


def test_set_statistics_are_absent_for_one_net_or_no_pattern(inverter, tmp_path):
    for name, kwargs in (
        ("one", {"parasitics_net_patterns": ["VGND"]}),
        ("none", {}),
        ("exact", {"parasitics_nets": ["VGND", "VPWR"]}),
    ):
        parasitics = _extract(inverter, tmp_path, name, **kwargs)["parasitics"]
        assert "set_statistics" not in parasitics, name


def test_cli_flag_and_request_field_give_the_same_delay(inverter, tmp_path, capsys):
    output = str(tmp_path / "cli.spice")
    argv_code, argv_report = _run_extract_json(
        capsys,
        [inverter, "--deck", "sky130", "-o", output, "--parasitics"]
        + ["--parasitics-delay", "$1.G"],
    )
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            _extract_request_document(
                inverter,
                tmp_path / "req.spice",
                parasitics=True,
                parasitics_delay=["$1.G"],
            )
        )
    )
    request_code, request_report = _run_extract_json(capsys, [str(request)])

    assert argv_code == request_code == 0
    assert _net(argv_report, "A")["delay_ps"] > 0.0
    assert _net(request_report, "A")["delay_ps"] == _net(argv_report, "A")["delay_ps"]
    assert request_report["parasitics"]["delay"] == argv_report["parasitics"]["delay"]


def test_request_field_accepts_a_single_string(inverter, tmp_path, capsys):
    request = tmp_path / "extract.request.json"
    request.write_text(
        json.dumps(
            _extract_request_document(
                inverter, tmp_path / "r.spice", parasitics=True, parasitics_delay="$1.G"
            )
        )
    )
    code, report = _run_extract_json(capsys, [str(request)])
    assert code == 0
    assert report["parasitics"]["delay"]["drivers"] == ["$1.G"]


def test_cli_refuses_the_flag_without_parasitics_or_in_the_wrong_shape(
    inverter, capsys
):
    base = [inverter, "--deck", "sky130"]
    no_parasitics = _extract_error_message(
        capsys, [*base, "--parasitics-delay", "$1.G"]
    )
    assert "--parasitics-delay requires --parasitics" in no_parasitics
    wrong_shape = _extract_error_message(
        capsys, [*base, "--parasitics", "--parasitics-delay", "nodot"]
    )
    assert "DEVICE.TERMINAL" in wrong_shape


def test_the_runset_engine_refuses_the_flag_by_name():
    from klayout_tools import extract_runset

    assert (
        extract_runset.REFUSED_FLAG_BY_PARAM["parasitics_delay"] == "--parasitics-delay"
    )
