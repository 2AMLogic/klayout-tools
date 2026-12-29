"""The merged runset leg's per-terminal join (issue #11528): which runset
device terminal each leg of the curated star pairs with, and why a terminal
cannot be paired, over hand-built reports.

The writer over that join is ``tests/test_pex_merged_cards.py``; the whole
merged route is ``tests/test_pex_merged_terminals_route.py``.
"""

from __future__ import annotations

import pytest

from helpers.merged_terminals_fixtures import (
    CURATED_NETS,
    DRIVER,
    MATCHED,
    PARASITICS,
    RECEIVER,
    RUNSET_NETS,
    _device,
    _leg,
    _parasitic,
    _runset_devices,
)
from klayout_tools.pex_merged_terminals import map_terminals


def _join(runset_devices, *, parasitics=PARASITICS, curated=(DRIVER, RECEIVER)):
    return map_terminals(
        matched=MATCHED,
        parasitic_nets=parasitics,
        runset_devices=runset_devices,
        runset_nets=RUNSET_NETS,
        curated_devices=list(curated),
        curated_nets=CURATED_NETS,
    )


def _legs(net):
    return [
        (
            leg.device,
            leg.terminal,
            leg.curated_device,
            leg.curated_terminal,
            leg.resistance_ohm,
        )
        for leg in net.legs
    ]


def _unmapped(net):
    return [
        (row["side"], row["device"], row["terminal"], row["reason"])
        for row in net.unmapped
    ]


# --------------------------------------------------------------------------- #
# Unit layer: the join over two reports
# --------------------------------------------------------------------------- #


def test_terminals_are_joined_by_connectivity_never_by_name_or_order():
    """``DRV.D`` and ``RCV.G`` land on the runset terminals whose *devices*
    hang on the same matched nets, though the runset numbers the devices
    the other way round and names their class differently."""
    runset = _runset_devices(("$1", RECEIVER["nets"]), ("$2", DRIVER["nets"]))
    plan = _join(runset)

    net = plan[1]
    assert _legs(net) == [
        ("$2", "d", "DRV", "D", 0.5),
        ("$1", "g", "RCV", "G", 0.5),
    ]
    assert _unmapped(net) == []
    # VGND: each source maps; the bodies, which the curated star gives no
    # leg, are listed and not moved.
    assert _legs(plan[2]) == [
        ("$2", "s", "DRV", "S", 0.1),
        ("$1", "s", "RCV", "S", 0.1),
    ]
    assert _unmapped(plan[2]) == [
        ("runset", "$1", "b", "no_curated_terminal"),
        ("runset", "$2", "b", "no_curated_terminal"),
    ]
    assert _legs(plan[3]) == [("$1", "d", "RCV", "D", 0.2)]
    assert _legs(plan[4]) == [("$2", "g", "DRV", "G", 0.2)]


def test_parallel_devices_pair_as_a_group_only_where_every_unit_has_a_leg():
    """Twin drivers cannot be told apart, so their drains pair as a group and
    split the group's R evenly (issue #11908). On ``VGND`` the curated star
    gives only one twin a leg, so that group does not move there."""
    twin = _device("DRV2", DRIVER["nets"])
    parasitics = list(PARASITICS)
    parasitics[0] = _parasitic(
        "N", 1, [_leg("DRV", 0.5), _leg("RCV", 0.5, "G"), _leg("DRV2", 0.7)]
    )
    runset = _runset_devices(
        ("$1", DRIVER["nets"]), ("$2", DRIVER["nets"]), ("$3", RECEIVER["nets"])
    )
    plan = _join(runset, parasitics=parasitics, curated=(DRIVER, twin, RECEIVER))

    net = plan[1]
    assert _legs(net) == [
        ("$1", "d", "DRV", "D", pytest.approx(0.6)),
        ("$3", "g", "RCV", "G", 0.5),
        ("$2", "d", "DRV2", "D", pytest.approx(0.6)),
    ]
    assert _unmapped(net) == []
    assert [row for row in _unmapped(plan[2]) if row[2].lower() == "s"] == [
        ("runset", "$1", "s", "ambiguous_device"),
        ("runset", "$2", "s", "ambiguous_device"),
        ("curated", "DRV", "S", "ambiguous_device"),
    ]


def test_a_device_count_difference_leaves_the_extra_terminal_on_the_hub():
    """The runset recognised no receiver: the curated gate leg has no runset
    terminal to move, and the report says so rather than moving anything."""
    net = _join(_runset_devices(("$2", DRIVER["nets"])))[1]
    assert _legs(net) == [("$2", "d", "DRV", "D", 0.5)]
    assert _unmapped(net) == [("curated", "RCV", "G", "no_runset_terminal")]
    assert net.unmapped[0]["resistance_ohm"] == 0.5


def test_a_device_that_disagrees_on_a_matched_net_is_refused():
    """The runset device's gate sits on a *different matched* net than the
    curated device's: they are not the same device, and the drain stays on
    the hub with its leg R unwritten."""
    runset = _runset_devices(
        ("$1", RECEIVER["nets"]), ("$2", {"s": "VGND", "g": "P", "d": "N", "b": "VGND"})
    )
    net = _join(runset)[1]
    assert _legs(net) == [("$1", "g", "RCV", "G", 0.5)]
    assert _unmapped(net) == [
        ("runset", "$2", "d", "device_mismatch"),
        ("curated", "DRV", "D", "device_mismatch"),
    ]


def test_a_different_terminal_set_is_refused():
    """A three-terminal runset class cannot be the curated four-terminal
    device, whatever its nets."""
    runset = _runset_devices(
        ("$1", {k: v for k, v in RECEIVER["nets"].items() if k != "b"}),
        ("$2", {k: v for k, v in DRIVER["nets"].items() if k != "b"}),
    )
    net = _join(runset)[1]
    assert net.legs == []
    assert _unmapped(net) == [
        ("runset", "$1", "g", "device_mismatch"),
        ("runset", "$2", "d", "device_mismatch"),
        ("curated", "DRV", "D", "device_mismatch"),
        ("curated", "RCV", "G", "device_mismatch"),
    ]


def test_terminals_on_unmatched_nets_verify_nothing():
    """A body the runset puts on a net of its own and the curated deck on
    its well is no evidence either way: the matched terminals still join."""
    well = {"b": "VWELL"}
    runset = _runset_devices(
        ("$1", {**RECEIVER["nets"], "b": "$7"}), ("$2", {**DRIVER["nets"], "b": "$7"})
    )
    plan = _join(
        runset,
        curated=(
            {**DRIVER, "nets": {**DRIVER["nets"], **well}},
            {**RECEIVER, "nets": {**RECEIVER["nets"], **well}},
        ),
    )
    assert _legs(plan[1]) == [
        ("$2", "d", "DRV", "D", 0.5),
        ("$1", "g", "RCV", "G", 0.5),
    ]


def test_a_net_with_no_series_resistance_plans_nothing():
    flat = list(PARASITICS)
    flat[0] = {**flat[0], "resistance_ohm": 0.0, "terminals": []}
    plan = _join(
        _runset_devices(("$1", RECEIVER["nets"]), ("$2", DRIVER["nets"])),
        parasitics=flat,
    )
    assert plan[1].topology == "none" and plan[1].legs == [] and plan[1].unmapped == []
    assert [leg.index for leg in plan[2].legs] == [0, 1]
