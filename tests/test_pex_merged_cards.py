"""The merged runset leg's writer (issue #11528): the cards it writes and
the node each device terminal ends on, running
:func:`klayout_tools.pex_merged_leg.merge_parasitics` over a hand-written
netlist, and what the report says about both."""

from __future__ import annotations

import json

from helpers.merged_terminals_fixtures import (
    CURATED_NETS,
    DRIVER,
    MATCHED,
    PARASITICS,
    RECEIVER,
    RUNSET_NETS,
    _parasitic,
    _runset_devices,
)
from klayout_tools.pex_boundary_paths import (
    _MERGED_RESISTANCE_SCOPE,
    merged_boundary_paths,
)
from klayout_tools.pex_merged_leg import merge_parasitics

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
