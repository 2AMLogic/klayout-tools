"""The merged runset leg's per-terminal join (issue #11528): where the
curated star's legs land on the runset devices, what happens to a terminal
that cannot be mapped, and what the report says about both.

The unit layer joins hand-built reports; the writer layer runs
:func:`klayout_tools.pex_merged_leg.merge_parasitics` over a hand-written
netlist; the end-to-end layer drives the whole merged route over the faked
subprocess of ``tests/test_pex_net_correspondence.py`` with its runset
standing in for one that connects the gate poly (``join_poly``), on a
two-inverter chain whose middle net carries the first inverter's drains and
the second's gates.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.extract_inverter_fixtures import _SG13CMOS5L_TAP_LAYERS as _LAYERS
from klayout_tools.pex_boundary_paths import (
    _MERGED_RESISTANCE_SCOPE,
    merged_boundary_paths,
)
from klayout_tools.pex_merged_leg import merge_parasitics
from klayout_tools.pex_merged_terminals import map_terminals
from test_pex_net_correspondence import _merged
from test_pex_net_correspondence import fake_klayout as fake_klayout

MATCHED = [
    {"runset": "N", "runset_cluster_id": 1, "curated": "N", "cluster_id": 1},
    {"runset": "VGND", "runset_cluster_id": 2, "curated": "VGND", "cluster_id": 2},
    {"runset": "P", "runset_cluster_id": 3, "curated": "P", "cluster_id": 3},
    {"runset": "M", "runset_cluster_id": 4, "curated": "M", "cluster_id": 4},
]
CURATED_NETS = [
    {"name": name, "net_id": net_id}
    for name, net_id in (("N", 1), ("VGND", 2), ("P", 3), ("M", 4), ("VWELL", 5))
]
RUNSET_NETS = [
    {"name": name, "net_id": net_id}
    for name, net_id in (("N", 1), ("VGND", 2), ("P", 3), ("M", 4))
]


def _device(name, nets, cls="nfet"):
    return {"name": name, "class": cls, "nets": nets, "params": {}}


def _leg(device, resistance, terminal="D"):
    return {
        "device": device,
        "terminal": terminal,
        "leg_net": "",
        "resistance_ohm": resistance,
    }


def _parasitic(name, net_id, terminals, capacitance=1.0):
    return {
        "net": name,
        "net_id": net_id,
        "resistance_ohm": sum(t["resistance_ohm"] for t in terminals),
        "capacitance_ff": capacitance,
        "coupled": [],
        "terminals": terminals,
    }


#: A driver whose drain and a receiver whose gate share net ``N``; the
#: runset numbers them the other way round, and types both as the runset's
#: own class.
DRIVER = _device("DRV", {"s": "VGND", "g": "M", "d": "N", "b": "VGND"})
RECEIVER = _device("RCV", {"s": "VGND", "g": "N", "d": "P", "b": "VGND"})
PARASITICS = [
    _parasitic("N", 1, [_leg("DRV", 0.5), _leg("RCV", 0.5, "G")]),
    _parasitic("VGND", 2, [_leg("DRV", 0.1, "S"), _leg("RCV", 0.1, "S")]),
    _parasitic("P", 3, [_leg("RCV", 0.2)]),
    _parasitic("M", 4, [_leg("DRV", 0.2, "G")]),
]


def _runset_devices(*devices):
    return [_device(name, nets, "NMOS") for name, nets in devices]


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


def test_parallel_devices_are_ambiguous_on_both_sides_and_never_guessed():
    twin = _device("DRV2", DRIVER["nets"])
    parasitics = list(PARASITICS)
    parasitics[0] = _parasitic(
        "N", 1, [_leg("DRV", 0.5), _leg("RCV", 0.5, "G"), _leg("DRV2", 0.5)]
    )
    runset = _runset_devices(
        ("$1", DRIVER["nets"]), ("$2", DRIVER["nets"]), ("$3", RECEIVER["nets"])
    )
    plan = _join(runset, parasitics=parasitics, curated=(DRIVER, twin, RECEIVER))

    net = plan[1]
    # The receiver's gate is unambiguous and still maps; the twin drains
    # cannot be told apart, so neither moves.
    assert _legs(net) == [("$3", "g", "RCV", "G", 0.5)]
    assert _unmapped(net) == [
        ("runset", "$1", "d", "ambiguous_device"),
        ("runset", "$2", "d", "ambiguous_device"),
        ("curated", "DRV", "D", "ambiguous_device"),
        ("curated", "DRV2", "D", "ambiguous_device"),
    ]
    assert [row["candidates"] for row in net.unmapped] == [
        ["DRV.D", "DRV2.D"],
        ["DRV.D", "DRV2.D"],
        ["$1.d", "$2.d"],
        ["$1.d", "$2.d"],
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


# --------------------------------------------------------------------------- #
# Writer layer: the cards and the node each terminal ends on
# --------------------------------------------------------------------------- #

#: Only ``N`` carries R here, so every leg below is its star's.
WRITER_PARASITICS = [
    PARASITICS[0],
    _parasitic("VGND", 2, [], 2.0),
    _parasitic("P", 3, [], 3.0),
    _parasitic("M", 4, [], 4.0),
]
LEG = (
    "* extracted by klt extract --engine klayout-runset --deck-file p.lvs\n"
    "* no parasitics: this engine extracts devices and connectivity only\n"
    ".SUBCKT CHILD p\n"
    "R1 p 0 1k\n"
    ".ENDS CHILD\n"
    "* cell TOP\n"
    ".SUBCKT TOP N M\n"
    "Xsub N CHILD\n"
    "X$1 VGND N P VGND NMOS\n"
    "X$2 VGND M N VGND NMOS\n"
    "+ w=1u\n"
    ".ENDS TOP\n"
)
RUNSET = _runset_devices(("$1", RECEIVER["nets"]), ("$2", DRIVER["nets"]))
TIE = {"resistance_ohm": 1e12, "nets": [{"net": "vsubs"}]}
#: ``Xsub``'s pin is on ``N`` in every writer fixture: a terminal inside a
#: child circuit, which the join does not enter and the report names.
_CHILD_PIN = {
    "side": "runset",
    "device": "Xsub",
    "terminal": "p",
    "reason": "child_circuit_pin",
    "candidates": [],
}


def _write(tmp_path, *, runset=RUNSET, leg=LEG, overrides=()):
    path = tmp_path / "leg.spice"
    path.write_text(leg)
    corr = {"matched": MATCHED, "unmatched_runset_nets": [], "disagreements": []}
    count = merge_parasitics(
        str(path),
        top="TOP",
        all_runset_nets=["N", "VGND", "P", "M"],
        curated_nets=CURATED_NETS,
        substrate="vsubs",
        parasitics={"nets": WRITER_PARASITICS, "substrate_dc_tie": TIE},
        deck_name="fixture",
        report_block=corr,
        **{
            "runset_devices": runset,
            "runset_nets": RUNSET_NETS,
            "curated_devices": [DRIVER, RECEIVER],
            **dict(overrides),
        },
    )
    return path.read_text(), corr, count


def _rows(net):
    return [
        (row["side"], row["device"], row["terminal"], row["reason"])
        for row in net["unmapped_terminals"]
    ]


def test_mapped_terminals_sit_on_distinct_nodes_with_resistance_between_them(tmp_path):
    text, corr, count = _write(tmp_path)
    lines = text.splitlines()

    # The driver's drain and the receiver's gate are two nodes now, each
    # behind its own leg resistor back to the hub the capacitors hang on.
    assert "X$1 VGND N__kltt1 P VGND NMOS" in lines
    assert "X$2 VGND M N__kltt0 VGND NMOS" in lines
    assert "RN_plt0 N__kltt0 N 0.5" in lines
    assert "RN_plt1 N__kltt1 N 0.5" in lines
    assert "CN_plc N vsubs 1e-15" in lines
    # The legs agree with the curated star's own per-terminal values, and
    # the netlist carries the whole of the net's R exactly once.
    net = corr["series_resistance"][0]
    assert net["topology"] == "star" and net["hub"] == "N"
    assert [leg["resistance_ohm"] for leg in net["legs"]] == [0.5, 0.5]
    assert (
        net["written_resistance_ohm"] == 1.0 and net["unwritten_resistance_ohm"] == 0.0
    )
    # The child instance's pin on the net is named too: it stays on the hub.
    assert net["unmapped_terminals"] == [_CHILD_PIN]
    # One ground capacitor per net, each on its hub, once.
    assert sorted(card.split()[:3] for card in lines if "_plc " in card) == [
        ["CM_plc", "M", "vsubs"],
        ["CN_plc", "N", "vsubs"],
        ["CP_plc", "P", "vsubs"],
        ["CVGND_plc", "VGND", "vsubs"],
    ]
    assert count == 7  # 2 legs + 4 ground capacitors + the substrate tie
    assert "Rvsubs_dctie vsubs 0 1e+12" in lines
    # Declared ports keep their names and order; other circuits and the
    # card's parameters are intact.
    assert ".SUBCKT TOP N M\n" in text
    assert ".SUBCKT CHILD p\nR1 p 0 1k\n.ENDS CHILD\n" in text
    assert "X$2 VGND M N__kltt0 VGND NMOS\n+ w=1u\n" in text


def test_an_unmappable_terminal_stays_on_the_hub_and_its_leg_is_unwritten(tmp_path):
    text, corr, _ = _write(
        tmp_path,
        runset=_runset_devices(("$2", DRIVER["nets"])),
        leg=LEG.replace("X$1 VGND N P VGND NMOS\n", ""),
    )
    lines = text.splitlines()

    # Only the driver exists on the runset side: its drain moves, the
    # receiver's gate has nothing to move and the child instance's pin
    # stays on the hub, connected.
    assert "X$2 VGND M N__kltt0 VGND NMOS" in lines
    assert "Xsub N CHILD" in lines
    assert "RN_plt0 N__kltt0 N 0.5" in lines
    assert not any(card.startswith("RN_plt1") for card in lines)
    net = corr["series_resistance"][0]
    assert net["topology"] == "star"
    assert (
        net["written_resistance_ohm"] == 0.5 and net["unwritten_resistance_ohm"] == 0.5
    )
    assert net["unmapped_terminals"] == [
        {
            "side": "curated",
            "device": "RCV",
            "terminal": "G",
            "resistance_ohm": 0.5,
            "reason": "no_runset_terminal",
            "candidates": [],
        },
        _CHILD_PIN,
    ]


def test_a_net_with_nothing_mapped_keeps_the_shielding_form_and_says_so(tmp_path):
    """Both runset devices put their body on a net of their own where the
    curated deck has it on matched ``VGND``: nothing joins, and the net
    keeps the one side-branch R that no signal crosses."""
    apart = {"b": "$7"}
    text, corr, _ = _write(
        tmp_path,
        runset=_runset_devices(
            ("$1", {**RECEIVER["nets"], **apart}), ("$2", {**DRIVER["nets"], **apart})
        ),
        leg=LEG.replace("VGND NMOS", "$7 NMOS"),
    )
    lines = text.splitlines()
    assert "X$2 VGND M N $7 NMOS" in lines
    assert "RN_plr N N__kltph 1" in lines
    assert "CN_plc N__kltph vsubs 1e-15" in lines
    net = corr["series_resistance"][0]
    assert net["topology"] == "shielding" and net["hub"] == "N__kltph"
    assert (
        net["written_resistance_ohm"] == 1.0 and net["unwritten_resistance_ohm"] == 0.0
    )
    assert _rows(net) == [
        ("runset", "$1", "g", "device_mismatch"),
        ("runset", "$2", "d", "device_mismatch"),
        ("curated", "DRV", "D", "device_mismatch"),
        ("curated", "RCV", "G", "device_mismatch"),
        ("runset", "Xsub", "p", "child_circuit_pin"),
    ]
    assert [row["topology"] for row in corr["series_resistance"][1:]] == ["none"] * 3


def test_a_device_card_the_report_does_not_describe_is_left_as_written(tmp_path):
    """The runset report names the device's nodes one way and the card
    spells them another (a runset that wrote the card itself): no terminal
    of that card is moved, and the reason is the writer's own."""
    text, corr, _ = _write(
        tmp_path,
        leg=LEG.replace("X$2 VGND M N VGND NMOS", "X$2 VGND M OTHER VGND NMOS"),
    )
    lines = text.splitlines()
    assert "X$2 VGND M OTHER VGND NMOS" in lines
    assert "X$1 VGND N__kltt1 P VGND NMOS" in lines
    net = corr["series_resistance"][0]
    assert [(leg["device"], leg["terminal"]) for leg in net["legs"]] == [("$1", "g")]
    assert _rows(net) == [
        ("runset", "$2", "d", "card_mismatch"),
        ("curated", "DRV", "D", "card_mismatch"),
        ("runset", "Xsub", "p", "child_circuit_pin"),
    ]
    assert net["written_resistance_ohm"] == 0.5


def test_without_the_device_lists_nothing_is_mapped(tmp_path):
    """The pre-#11528 call shape (no ``devices[]``) writes the shielding
    form for every net, and publishes no terminal rows."""
    text, corr, _ = _write(
        tmp_path,
        overrides={
            "runset_devices": None,
            "runset_nets": None,
            "curated_devices": None,
        },
    )
    assert "RN_plr N N__kltph 1" in text
    assert "X$1 VGND N P VGND NMOS" in text
    assert corr["series_resistance"] == []


def test_the_report_rows_are_json_and_the_boundary_scope_describes_the_star(tmp_path):
    _, corr, _ = _write(tmp_path)
    json.dumps(corr["series_resistance"])
    assert [row["runset"] for row in corr["series_resistance"]] == [
        "N",
        "VGND",
        "P",
        "M",
    ]
    assert (
        "star" in _MERGED_RESISTANCE_SCOPE
        and "contact and via" in _MERGED_RESISTANCE_SCOPE
    )
    assert merged_boundary_paths(corr)["shared_supply_ground"]["scope"].startswith(
        _MERGED_RESISTANCE_SCOPE
    )


# --------------------------------------------------------------------------- #
# End to end over the faked runset
# --------------------------------------------------------------------------- #


def _make_chain_layout() -> kdb.Layout:
    """Two of the fixture's inverters in a row, the first driving the second.

    Shape-for-shape ``_make_derived_tap_inverter_layout`` twice (the second
    at x + 3 um, its drains labelled ``Z``), plus the metal1 wire that
    makes the first inverter's two drain pads the second's gate: net ``Y``
    then carries two driver drains and two receiver gates."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(role, box):
        top.shapes(layout.layer(*role)).insert(box)

    def label(text, x, y):
        top.shapes(layout.layer(_LAYERS.label)).insert(kdb.Text(text, kdb.Trans(x, y)))

    def inverter(dx, sources, drain):
        draw(_LAYERS.active, kdb.Box(dx, 0, dx + 2000, 1000))
        draw(_LAYERS.active, kdb.Box(dx, 2000, dx + 2000, 3000))
        draw(_LAYERS.nwell, kdb.Box(dx - 500, 1500, dx + 2500, 3500))
        draw(_LAYERS.poly, kdb.Box(dx + 800, -200, dx + 1200, 3200))
        for y0 in (0, 2000):
            draw(_LAYERS.contact, kdb.Box(dx + 100, y0 + 300, dx + 300, y0 + 700))
            draw(_LAYERS.contact, kdb.Box(dx + 1700, y0 + 300, dx + 1900, y0 + 700))
            draw(_LAYERS.metal1, kdb.Box(dx, y0 + 200, dx + 400, y0 + 800))
            draw(_LAYERS.metal1, kdb.Box(dx + 1600, y0 + 200, dx + 2000, y0 + 800))
            label(sources[y0], dx + 200, y0 + 500)
            label(drain, dx + 1800, y0 + 500)
        draw(_LAYERS.contact, kdb.Box(dx + 900, 1400, dx + 1100, 1600))
        draw(_LAYERS.metal1, kdb.Box(dx + 850, 1350, dx + 1150, 1650))

    inverter(0, {0: "VGND", 2000: "VPWR"}, "Y")
    label("A", 1000, 1500)
    inverter(3000, {0: "VGND", 2000: "VPWR"}, "Z")
    for box in (
        (1900, 400, 2400, 600),
        (1900, 2400, 2400, 2600),
        (2200, 400, 2400, 2600),
        (2200, 1400, 4150, 1600),
    ):
        draw(_LAYERS.metal1, kdb.Box(*box))
    return layout


def _cards(text, prefix):
    return [line.split() for line in text.splitlines() if line.startswith(prefix)]


def test_every_gate_of_the_input_net_sits_behind_its_own_leg(tmp_path, fake_klayout):
    """The fixture inverter under a runset that connects the gate poly: both
    gates leave node ``A`` for their own leg, each carrying the curated
    star's own leg value; the fake's body terminals -- on the gate net in
    the runset, on the supply in the curated deck -- are listed."""
    fake_klayout["join_poly"] = True
    report = _merged(tmp_path, fake_klayout)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()

    (net,) = [row for row in corr["series_resistance"] if row["curated"] == "A"]
    assert net["topology"] == "star" and net["hub"] == "A"
    assert sorted(
        (leg["terminal"], leg["node"], leg["resistance_ohm"]) for leg in net["legs"]
    ) == [
        ("g", "A__kltt0", 0.055),
        ("g", "A__kltt1", 0.055),
    ]
    assert [
        (row["side"], row["device"], row["terminal"], row["reason"])
        for row in net["unmapped_terminals"]
    ] == [
        ("runset", "$1", "b", "no_curated_terminal"),
        ("runset", "$2", "b", "no_curated_terminal"),
    ]
    assert sorted(card[:4] for card in _cards(text, "RA_plt")) == [
        ["RA_plt0", "A__kltt0", "A", "0.055"],
        ["RA_plt1", "A__kltt1", "A", "0.055"],
    ]
    assert "CA_plc A vsubs" in text
    assert "RA_plr" not in text
    # Each device's gate reads its own leg node; its body stays on the hub.
    gates = [card[2] for card in _cards(text, "X$")]
    assert sorted(gates) == ["A__kltt0", "A__kltt1"]
    assert [card[4] for card in _cards(text, "X$")] == ["A", "A"]
    assert all(row["topology"] == "star" for row in corr["series_resistance"])
    assert corr["attached_card_count"] == 12  # 6 legs + 5 ground C + the tie
    model = report["parasitics"]["model"]["resistance"]
    assert "contact and via (cut) resistance is not included" in model
    assert "cut_landings" not in model


def test_a_runset_that_leaves_the_gate_cluster_apart_maps_nothing_and_reports_why(
    tmp_path, fake_klayout
):
    """The default fake keeps the gate metal apart from the poly, so the
    runset devices' gates sit on a cluster the curated ``A`` never matched:
    every device disagrees on a matched net, every net keeps the shielding
    form, and the report names the reason per terminal."""
    report = _merged(tmp_path, fake_klayout)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    assert {row["topology"] for row in corr["series_resistance"]} == {"shielding"}
    assert (
        corr["series_resistance"][0]["unmapped_terminals"][0]["reason"]
        == "device_mismatch"
    )
    assert "RVGND_plr VGND VGND__kltph" in text
    assert "X$2 VGND" in text and "_kltt" not in text


@pytest.mark.parametrize("pins", [None, frozenset({"Y", "A"})])
def test_driver_drain_and_receiver_gate_sit_on_distinct_nodes(
    tmp_path, fake_klayout, pins
):
    """Issue #11528's acceptance case: on the chain's middle net the first
    inverter's drains and the second's gates are distinct nodes, each
    behind a non-zero leg resistor to the hub, so shorting the parasitic
    ``R`` cards would merge terminals that were distinct."""
    fake_klayout["join_poly"] = True
    report = _merged(tmp_path, fake_klayout, layout=_make_chain_layout, pins=pins)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    devices = {device["name"]: device["nets"] for device in report["devices"]}

    (net,) = [row for row in corr["series_resistance"] if row["curated"] == "Y"]
    assert net["topology"] == "star" and net["hub"] == "Y"
    assert len(net["legs"]) == 4
    assert {leg["terminal"] for leg in net["legs"]} == {"d", "g"}
    assert all(leg["resistance_ohm"] > 0 for leg in net["legs"])
    assert len({leg["node"] for leg in net["legs"]}) == 4
    assert net["written_resistance_ohm"] == pytest.approx(
        net["resistance_ohm"], rel=1e-3
    )
    assert sorted(row["reason"] for row in net["unmapped_terminals"]) == [
        "no_curated_terminal",
        "no_curated_terminal",
    ]

    # Every leg runs from its terminal's node to the hub, each device card
    # reads its leg nodes, and the report keeps the hub for the device.
    legs = {tuple(card[1:3]): float(card[3]) for card in _cards(text, "RY_plt")}
    assert set(legs.values()) == {leg["resistance_ohm"] for leg in net["legs"]}
    for leg in net["legs"]:
        assert (leg["node"], "Y") in legs
        card = next(card for card in _cards(text, "X" + leg["device"]))
        assert (
            card[1 + list(devices[leg["device"]]).index(leg["terminal"])] == leg["node"]
        )
        assert devices[leg["device"]][leg["terminal"]] == "Y"
    drains = [leg["node"] for leg in net["legs"] if leg["terminal"] == "d"]
    gates = [leg["node"] for leg in net["legs"] if leg["terminal"] == "g"]
    assert len(drains) == 2 and len(gates) == 2 and not set(drains) & set(gates)
    assert "CY_plc Y vsubs" in text and text.count("_plc Y ") == 1
    assert "RY_plr" not in text
    # The ports are the runset's own, or the declared ones in declared order.
    assert (".SUBCKT TOP\n" in text) if pins is None else (".SUBCKT TOP A Y\n" in text)
    assert corr["attached_card_count"] == 21  # 12 legs + 8 ground C + the tie
