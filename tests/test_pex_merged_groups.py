"""Interchangeable parallel units pair as a group (issue #11908), over
hand-built reports of a matched pair with four units a side: nets, sources
and drains as a differential pair draws them, every curated leg a different
value so a swapped or half-taken group shows in the sums.

The whole merged route over a drawn 4 + 4 pair is in
``tests/test_pex_merged_terminals_route.py``.
"""

from __future__ import annotations

import math

import pytest

from helpers.merged_terminals_fixtures import _device, _leg, _parasitic
from klayout_tools.pex_merged_terminals import map_terminals

NET_IDS = {"INP": 1, "INN": 2, "OUTP": 3, "OUTN": 4, "TAIL": 5, "VWELL": 6}
NETS = [{"name": name, "net_id": net_id} for name, net_id in NET_IDS.items()]
#: The body net carries no metal, so the correspondence never matches it.
SIGNALS = ("INP", "INN", "OUTP", "OUTN", "TAIL")

SIDE_A = {"s": "TAIL", "g": "INP", "d": "OUTP", "b": "VWELL"}
SIDE_B = {"s": "TAIL", "g": "INN", "d": "OUTN", "b": "VWELL"}

#: Curated ``A1..A4`` / ``B1..B4``; the runset numbers the sides interleaved.
CURATED = [_device(f"A{i}", SIDE_A) for i in range(1, 5)] + [
    _device(f"B{i}", SIDE_B) for i in range(1, 5)
]
A_UNITS = ("$2", "$4", "$6", "$8")
B_UNITS = ("$1", "$3", "$5", "$7")


def _runset(a_nets=SIDE_A, b_nets=SIDE_B, a_units=A_UNITS, b_units=B_UNITS):
    devices = [_device(name, a_nets, "NMOS") for name in a_units]
    devices += [_device(name, b_nets, "NMOS") for name in b_units]
    return sorted(devices, key=lambda device: device["name"])


def _parasitics(curated):
    """One curated star per net, a leg per gate, drain and source terminal;
    every leg its own value. A net is keyed by its cluster, so two nets of
    one label stay apart."""
    legs: dict[int, list] = {}
    for position, device in enumerate(curated):
        for terminal, net in device["nets"].items():
            cluster = device.get("clusters", {}).get(terminal, NET_IDS.get(net))
            if terminal != "b":
                ohm = 0.1 * (position + 1) + 0.01 * "sgd".index(terminal)
                legs.setdefault(cluster, []).append(
                    _leg(device["name"], round(ohm, 4), terminal.upper())
                )
    return [_parasitic(f"n{cluster}", cluster, legs[cluster]) for cluster in legs]


def _join(runset=None, *, curated=CURATED, matched=SIGNALS, parasitics=None, **nets):
    return map_terminals(
        matched=[
            {
                "runset": name,
                "runset_cluster_id": NET_IDS[name],
                "curated": name,
                "cluster_id": NET_IDS[name],
            }
            for name in matched
        ],
        parasitic_nets=parasitics or _parasitics(curated),
        runset_devices=_runset() if runset is None else runset,
        runset_nets=nets.get("runset_nets", NETS),
        curated_devices=curated,
        curated_nets=nets.get("curated_nets", NETS),
    )


def _assert_nothing_moved(plan, *net_ids):
    for net_id in net_ids:
        net = plan[net_id]
        assert net.legs == [], net.curated
        assert {
            row["reason"] for row in net.unmapped if row["terminal"].lower() != "b"
        } <= {"ambiguous_device", "device_mismatch"}


def _sides(net):
    return {(leg.curated_device[0], leg.device in A_UNITS) for leg in net.legs}


def test_four_and_four_units_pair_by_side_and_share_each_group_evenly():
    plan = _join()
    curated = {
        net["net_id"]: {
            (leg["device"], leg["terminal"]): leg["resistance_ohm"]
            for leg in net["terminals"]
        }
        for net in _parasitics(CURATED)
    }

    for name in SIGNALS:
        net = plan[NET_IDS[name]]
        assert len(net.legs) == (8 if name == "TAIL" else 4), name
        assert net.unmapped == [], name
        assert net.written_resistance_ohm == pytest.approx(
            math.fsum(curated[net.cluster_id].values())
        )
        assert net.unwritten_resistance_ohm == 0.0
        assert _sides(net) <= {("A", True), ("B", False)}
        for leg in net.legs:
            group = leg.group
            assert group["resistance_rule"] == "even_share"
            assert len(group["curated_devices"]) == len(group["runset_devices"]) == 4
            assert leg.device in group["runset_devices"]
            assert leg.curated_device in group["curated_devices"]
            assert leg.resistance_ohm == pytest.approx(group["resistance_ohm"] / 4)
            assert group["resistance_ohm"] == pytest.approx(
                math.fsum(
                    curated[net.cluster_id][device, leg.curated_terminal]
                    for device in group["curated_devices"]
                )
            )
    # A runset unit names the same curated unit's leg slot on every net.
    named = {(leg.device, leg.curated_device) for n in plan.values() for leg in n.legs}
    assert len(named) == 8


def test_the_report_row_marks_group_legs_and_only_those():
    row = _join()[NET_IDS["INP"]].report()
    assert row["legs"][0]["group"]["curated_devices"] == ["A1", "A2", "A3", "A4"]
    assert row["legs"][0]["group"]["runset_devices"] == list(A_UNITS)

    single = _join(
        _runset(a_units=("$2",), b_units=("$1",)), curated=[CURATED[0], CURATED[4]]
    )[NET_IDS["INP"]].report()
    assert len(single["legs"]) == 1 and "group" not in single["legs"][0]


def test_the_result_does_not_depend_on_either_reports_device_order():
    expected = {key: net.report() for key, net in _join().items()}
    runset = _runset()
    parasitics = _parasitics(CURATED)
    shuffled = _join(
        runset[::-1],
        curated=CURATED[3:] + CURATED[:3][::-1],
        parasitics=parasitics,
    )
    assert {key: net.report() for key, net in shuffled.items()} == expected


def test_unmatched_drains_leave_the_gates_to_keep_the_sides_apart():
    plan = _join(matched=("INP", "INN", "TAIL"))
    for name in ("INP", "INN", "TAIL"):
        assert plan[NET_IDS[name]].unmapped == []
        assert _sides(plan[NET_IDS[name]]) <= {("A", True), ("B", False)}


def test_sides_that_only_unmatched_drains_tell_apart_are_refused():
    """A current mirror's shape: shared gate and source. With the drains
    unmatched, nothing says which runset group is which."""
    shared = {"g": "INP"}
    curated = [{**device, "nets": {**device["nets"], **shared}} for device in CURATED]
    plan = _join(
        _runset({**SIDE_A, **shared}, {**SIDE_B, **shared}),
        curated=curated,
        matched=("INP", "TAIL"),
    )
    _assert_nothing_moved(plan, NET_IDS["INP"], NET_IDS["TAIL"])


def test_two_drain_nets_of_one_curated_label_stay_two_groups():
    """Both sides' drains are labelled ``OUT``. The curated star's legs still
    name each cluster, so the sides do not merge into one group of eight."""
    curated = [
        {
            **device,
            "nets": {**device["nets"], "g": "INP", "d": "OUT"},
            "clusters": {"d": NET_IDS[device["nets"]["d"]]},
        }
        for device in CURATED
    ]
    curated_nets = [n for n in NETS if not n["name"].startswith("OUT")] + [
        {"name": "OUT", "net_id": 3},
        {"name": "OUT", "net_id": 4},
    ]
    runset = _runset({**SIDE_A, "g": "INP"}, {**SIDE_B, "g": "INP"})

    matched = _join(runset, curated=curated, curated_nets=curated_nets)
    assert _sides(matched[NET_IDS["OUTP"]]) == {("A", True)}
    assert _sides(matched[NET_IDS["OUTN"]]) == {("B", False)}

    unmatched = _join(
        runset, curated=curated, curated_nets=curated_nets, matched=("INP", "TAIL")
    )
    _assert_nothing_moved(unmatched, NET_IDS["INP"], NET_IDS["TAIL"])


def test_a_runset_label_on_two_nets_groups_nothing_on_it():
    runset_nets = [*NETS, {"name": "VWELL", "net_id": 7}]
    plan = _join(runset_nets=runset_nets)
    _assert_nothing_moved(plan, *(NET_IDS[name] for name in SIGNALS))


def _with(devices, name, **changes):
    return [{**d, **changes} if d["name"] == name else d for d in devices]


@pytest.mark.parametrize(
    "runset",
    [
        pytest.param(_runset(a_units=A_UNITS[:3]), id="a-unit-missing"),
        pytest.param(_runset(a_units=("$2",)), id="units-reported-combined"),
        pytest.param(_runset(a_units=(*A_UNITS, "$9")), id="an-extra-unit"),
        pytest.param(_with(_runset(), "$8", **{"class": "HV"}), id="model"),
        pytest.param(_with(_runset(), "$8", params={"w_um": 2.0}), id="parameter"),
        pytest.param(
            _with(_runset(), "$8", nets={**SIDE_A, "b": "TAIL"}), id="terminal-net"
        ),
        pytest.param(
            _with(_runset(), "$8", nets={k: SIDE_A[k] for k in "sgd"}),
            id="terminal-set",
        ),
    ],
)
def test_a_side_that_differs_between_the_extractions_is_not_grouped(runset):
    """Side A is refused with a reason on every one of its nets; side B,
    which agrees on both sides, still pairs."""
    plan = _join(runset)
    for name in ("INP", "OUTP"):
        net = plan[NET_IDS[name]]
        assert net.legs == [], name
        assert {row["reason"] for row in net.unmapped} <= {
            "ambiguous_device",
            "device_mismatch",
        }
        assert net.unwritten_resistance_ohm == pytest.approx(net.resistance_ohm)
    for name in ("INN", "OUTN"):
        assert len(plan[NET_IDS[name]].legs) == 4


def test_two_models_on_the_same_nets_are_two_groups_nobody_can_tell_apart():
    """Class names are each engine's own, so two groups on one set of nets
    have two candidates apiece."""
    curated = _with(_with(CURATED, "A3", **{"class": "hv"}), "A4", **{"class": "hv"})
    runset = _with(_with(_runset(), "$6", **{"class": "H"}), "$8", **{"class": "H"})
    plan = _join(runset, curated=curated)
    _assert_nothing_moved(plan, NET_IDS["INP"], NET_IDS["OUTP"])


def test_units_differing_only_in_junction_geometry_still_group():
    """An end unit of an array has its own diffusion area and perimeter."""
    runset = _with(_runset(), "$8", params={"as_um2": 0.3, "pd_um": 2.0})
    assert len(_join(runset)[NET_IDS["OUTP"]].legs) == 4


def test_a_group_never_takes_one_partner_on_a_net_and_another_on_the_next():
    """``A`` verifies only on its drain and ``C`` only on its gate, and both
    fit the one runset group: it takes neither, on either net."""
    curated = [_device(f"A{i}", {**SIDE_A, "g": "VWELL"}) for i in (1, 2)]
    curated += [_device(f"C{i}", {**SIDE_A, "d": "VWELL"}) for i in (1, 2)]
    plan = _join(
        _runset(a_units=A_UNITS[:2], b_units=()),
        curated=curated,
        matched=("INP", "OUTP"),
    )
    _assert_nothing_moved(plan, NET_IDS["INP"], NET_IDS["OUTP"])


def _ambiguities(plan, *net_names):
    """``{(side, device): ambiguity}`` over the named nets' rows, every one of
    which must explain itself exactly when it is ``ambiguous_device``."""
    found = {}
    for name in net_names:
        for row in plan[NET_IDS[name]].report()["unmapped_terminals"]:
            assert ("ambiguity" in row) == (row["reason"] == "ambiguous_device"), row
            if "ambiguity" in row:
                found[row["side"], row["device"]] = row["ambiguity"]
    return found


def _on(devices, names, **nets):
    return [
        {**d, "nets": {**d["nets"], **nets}} if d["name"] in names else d
        for d in devices
    ]


def _sized(devices, names):
    return [
        {**d, "params": {"w_um": 2.0}} if d["name"] in names else d for d in devices
    ]


#: The one record every side A device of the different-size case shares.
TWO_SIZES = {
    "cause": "multiple_partner_groups",
    "curated_groups": [["A1", "A2"], ["A3", "A4"]],
    "runset_groups": [["$2", "$4"], ["$6", "$8"]],
    "unverified_nets": [],
}


def test_two_sizes_on_the_same_nets_name_the_groups_that_cannot_be_told_apart():
    curated = _sized(CURATED, ("A3", "A4"))
    runset = _sized(_runset(), ("$6", "$8"))
    plan = _join(runset, curated=curated)

    found = _ambiguities(plan, "INP", "OUTP", "TAIL")
    assert set(found) == {("curated", f"A{i}") for i in range(1, 5)} | {
        ("runset", unit) for unit in A_UNITS
    }
    assert all(record == TWO_SIZES for record in found.values())
    # Side B is untouched and takes nothing of side A's.
    assert _sides(plan[NET_IDS["OUTN"]]) == {("B", False)}
    assert plan[NET_IDS["OUTN"]].unmapped == []

    shuffled = _join(
        runset[::-1], curated=curated[::-1], parasitics=_parasitics(curated)
    )
    assert {k: n.report() for k, n in shuffled.items()} == {
        k: n.report() for k, n in plan.items()
    }


def test_a_drain_on_an_unmatched_net_names_that_net_and_the_two_groups():
    nets = [*NETS, {"name": "X", "net_id": 7}]
    curated = _on(CURATED, ("A4",), d="X")
    runset = _on(_runset(), ("$8",), d="X")
    plan = _join(runset, curated=curated, curated_nets=nets, runset_nets=nets)

    found = _ambiguities(plan, "INP", "OUTP", "TAIL")
    assert {device for _, device in found} >= {"A1", "A4", "$2", "$8"}
    record = found["curated", "A1"]
    assert all(other == record for other in found.values())
    assert record == {
        "cause": "multiple_partner_groups",
        "curated_groups": [["A1", "A2", "A3"], ["A4"]],
        "runset_groups": [["$2", "$4", "$6"], ["$8"]],
        "unverified_nets": [
            {"side": "curated", "net": "X", "cluster_id": 7, "reason": "unmatched_net"}
        ],
    }


def test_groups_of_different_size_say_so():
    plan = _join(_runset(a_units=A_UNITS[:3]))
    record = _ambiguities(plan, "INP", "OUTP")["curated", "A1"]
    assert record["cause"] == "group_size_mismatch"
    assert record["curated_groups"] == [["A1", "A2", "A3", "A4"]]
    assert record["runset_groups"] == [["$2", "$4", "$6"]]
    # The body net is unmatched, but every unit is on it: it is not the reason.
    assert record["unverified_nets"] == []


def test_a_group_that_cannot_move_as_a_whole_says_so():
    parasitics = _parasitics(CURATED)
    for net in parasitics:
        for leg in net["terminals"]:
            if (leg["device"], leg["terminal"]) == ("A1", "G"):
                leg["resistance_ohm"] = 0.0
    plan = _join(parasitics=parasitics)

    found = _ambiguities(plan, "INP")
    assert found["runset", "$2"]["cause"] == "group_not_whole"
    assert found["curated", "A2"]["curated_groups"] == [["A1", "A2", "A3", "A4"]]
    assert found["curated", "A2"]["runset_groups"] == [list(A_UNITS)]
    assert _ambiguities(plan, "OUTP") == {}


def test_sides_told_apart_only_by_unmatched_drains_name_both_drain_nets():
    shared = {"g": "INP"}
    curated = [{**device, "nets": {**device["nets"], **shared}} for device in CURATED]
    plan = _join(
        _runset({**SIDE_A, **shared}, {**SIDE_B, **shared}),
        curated=curated,
        matched=("INP", "TAIL"),
    )
    record = _ambiguities(plan, "INP", "TAIL")["curated", "B1"]
    assert record["cause"] == "multiple_partner_groups"
    assert [row["net"] for row in record["unverified_nets"]] == ["OUTN", "OUTP"]


@pytest.mark.parametrize(
    ("side", "cluster_side"),
    [("runset", "runset_nets"), ("curated", "curated_nets")],
)
def test_a_label_on_two_nets_is_named_as_why_no_units_group(side, cluster_side):
    plan = _join(**{cluster_side: [*NETS, {"name": "VWELL", "net_id": 7}]})
    record = _ambiguities(plan, "INP")["curated", "A1"]
    assert record["cause"] == "multiple_partner_groups"
    assert record["unverified_nets"] == [
        {
            "side": side,
            "net": "VWELL",
            "cluster_id": None,
            "reason": "ambiguous_label",
        }
    ]
