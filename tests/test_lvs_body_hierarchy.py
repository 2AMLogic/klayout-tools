"""`body_verification` over a circuit hierarchy (issue #12083).

The body check used to read only the selected top circuit's own devices, so a
hierarchical compare whose MOS devices all sit in leaf cells reported
`unchecked`, and a top with its own devices could report `verified` while a
body lower down was untied. It now tallies every device placement under the
top. The nested in-memory case uses `Netlist.flatten()` as its oracle: the
hierarchical tally must equal the tally of the flattened netlist.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools import lvs, lvs_body
from klayout_tools.lvs import run_lvs
from test_asap7_finfet import DBU, M1, _draw_device, _write

# --------------------------------------------------------------------------- #
# End to end: deck-backed ASAP7 compares with every MOS device in a leaf cell


def _leaf_library(tmp_path, cells, *, polarity):
    """``TOP`` placing one single-FinFET cell per entry of ``cells``; a
    repeated name places the same cell definition again. A pFET has no
    substrate global joining its cell to ``TOP``, so there a top-level M1
    strap ties the ``S`` pads."""
    out = kdb.Layout()
    out.dbu = DBU
    top = out.create_cell("TOP")
    device = _draw_device(polarity=polarity)
    built = {}
    for k, name in enumerate(cells):
        if name not in built:
            built[name] = out.create_cell(name)
            built[name].copy_tree(device.top_cell())
        top.insert(kdb.CellInstArray(built[name].cell_index(), kdb.Trans(k * 2000, 0)))
    if polarity == "p":
        strap = kdb.Box(170, -160, (len(cells) - 1) * 2000 + 262, -90)
        top.shapes(out.layer(*M1)).insert(strap)
    return _write(out, tmp_path, "lib.gds")


def _run(tmp_path, cells, *, polarity, card, calls, flatten, options=None):
    layout = _leaf_library(tmp_path, cells, polarity=polarity)
    reference = tmp_path / "lib.cdl"
    definitions = "".join(
        f".SUBCKT {name} S G D\n{card}\n.ENDS\n" for name in dict.fromkeys(cells)
    )
    reference.write_text(f"{definitions}.SUBCKT TOP\n{calls}\n.ENDS\n")
    return run_lvs(
        json.dumps(
            {
                "layout": {"file": layout, "deck": "asap7", "top": "TOP"},
                "reference": {"netlist": str(reference), "top": "TOP"},
                "options": {
                    **(options or {}),
                    "flatten_layout": flatten,
                    "flatten_reference": flatten,
                },
            }
        )
    )


def _body_warnings(report):
    return [
        m
        for m in report["mismatches"]
        if m["category"] == lvs.CATEGORY_DEVICE_BODY_UNVERIFIED
    ]


_PLACEMENTS = {
    "two-cells": (["U1", "U2"], "X1 vss b c U1\nX2 vss e f U2"),
    "one-cell-twice": (["U1", "U1"], "X1 vss b c U1\nX2 vss e f U1"),
}


@pytest.mark.parametrize("flatten", [False, True], ids=["hierarchical", "flat"])
@pytest.mark.parametrize("placement", list(_PLACEMENTS))
def test_leaf_nmos_bodies_are_reported(tmp_path, placement, flatten):
    """Each leaf's body follows its pin up to the top's substrate global, even
    though the bulk policy renamed the net ``S,vsubs`` inside the leaf."""
    cells, calls = _PLACEMENTS[placement]
    report = _run(
        tmp_path,
        cells,
        polarity="n",
        card="M0 D G S S nmos_rvt w=81n l=20n nfin=3",
        calls=calls,
        flatten=flatten,
        options={"finfet_bulk": {"nmos": "S"}},
    )

    assert report["status"] == "match"
    body = report["body_verification"]
    assert body["status"] == lvs.BODY_STATUS_UNVERIFIED, body
    assert body["inspected_count"] == 2
    assert body["device_count"] == 2
    assert body["findings"] == [{"class": "nmos_rvt", "device_count": 2}]
    (warning,) = _body_warnings(report)
    assert warning["severity"] == "warning"
    assert warning["device"]["class"] == "nmos_rvt"
    assert warning["description"].startswith("2 NMOS device body terminal(s)")


@pytest.mark.parametrize("flatten", [False, True], ids=["hierarchical", "flat"])
def test_leaf_pmos_bodies_on_a_labelled_well_are_verified(tmp_path, flatten):
    """The well label ``VB`` lives only in the leaf. Flattening spells that net
    ``$1.VB``, which is still the labelled net and not an anonymous one."""
    report = _run(
        tmp_path,
        ["U1", "U2"],
        polarity="p",
        card="M0 D G S VB pmos_rvt w=81n l=20n nfin=3",
        calls="X1 a b c U1\nX2 a e f U2",
        flatten=flatten,
    )

    assert report["status"] == "match"
    body = report["body_verification"]
    assert body["status"] == lvs.BODY_STATUS_VERIFIED, body
    assert body["inspected_count"] == 2
    assert body["device_count"] == 0
    assert body["findings"] == []
    assert _body_warnings(report) == []


# --------------------------------------------------------------------------- #
# Connectivity rules on in-memory netlists

_DECK = SimpleNamespace(nfet_class="nfet", pfet_class="pfet", substrate_net="vsubs")


class _Builder:
    def __init__(self):
        self.netlist = kdb.Netlist()
        self.classes = {
            "nfet": kdb.DeviceClassMOS4Transistor(),
            "pfet": kdb.DeviceClassMOS4Transistor(),
            "res": kdb.DeviceClassResistor(),
        }
        for name, device_class in self.classes.items():
            device_class.name = name
            self.netlist.add(device_class)

    def circuit(self, name):
        circuit = kdb.Circuit()
        circuit.name = name
        self.netlist.add(circuit)
        return circuit

    def device(self, circuit, class_name, body=None):
        device = circuit.create_device(self.classes[class_name])
        if body is not None:
            device.connect_terminal("B", body)

    @staticmethod
    def pin(circuit, name, net):
        circuit.connect_pin(circuit.create_pin(name).id(), net)

    @staticmethod
    def instance(circuit, child, **wiring):
        subcircuit = circuit.create_subcircuit(child)
        pins = {pin.name(): pin.id() for pin in child.each_pin()}
        for name, net in wiring.items():
            subcircuit.connect_pin(pins[name], net)


def _tally(netlist):
    return lvs_body._body_inspected_and_unverified_counts(
        netlist.circuit_by_name("TOP"), _DECK
    )


def _flattened_tally(netlist):
    flat = netlist.dup()
    flat.flatten()
    return _tally(flat)


def _nested_netlist():
    """``TOP`` (own devices) -> ``MID`` x2 -> ``LEAF`` x2, plus an ``ORPHAN``
    definition nothing instantiates."""
    build = _Builder()

    leaf = build.circuit("LEAF")
    vss, vb = leaf.create_net("leaf_vss"), leaf.create_net("leaf_vb")
    build.pin(leaf, "VSS", vss)
    build.pin(leaf, "VB", vb)
    build.device(leaf, "nfet", vss)
    build.device(leaf, "pfet", vb)
    build.device(leaf, "pfet", leaf.create_net("VDD"))  # internal, labelled
    build.device(leaf, "nfet", leaf.create_net("vsubs"))  # internal substrate
    build.device(leaf, "pfet", leaf.create_net())  # internal, anonymous
    build.device(leaf, "res")  # not a MOS class

    mid = build.circuit("MID")
    mid_vss, mid_vb = mid.create_net(), mid.create_net()
    build.pin(mid, "VSS", mid_vss)
    build.pin(mid, "VB", mid_vb)
    build.instance(mid, leaf, VSS=mid_vss, VB=mid_vb)
    build.instance(mid, leaf, VSS=mid.create_net("tap"), VB=mid.create_net())

    top = build.circuit("TOP")
    substrate, vdd = top.create_net("vsubs"), top.create_net("VDD")
    build.device(top, "nfet", substrate)
    build.device(top, "pfet", vdd)
    build.instance(top, mid, VSS=substrate, VB=vdd)
    build.instance(top, mid, VSS=substrate)  # VB left open

    build.device(orphan := build.circuit("ORPHAN"), "nfet")
    assert orphan.name == "ORPHAN"
    return build.netlist


def test_every_reachable_placement_is_tallied_as_flattening_would():
    netlist = _nested_netlist()

    inspected, unverified = _tally(netlist)

    # Four LEAF placements (two MID x two LEAF) plus TOP's own two devices.
    assert inspected == {"nfet": 4 * 2 + 1, "pfet": 4 * 3 + 1}
    # nfet: the internal substrate net x4, the two placements whose pin reaches
    # TOP's `vsubs`, and TOP's own. pfet: the anonymous internal net x4, two
    # placements on MID's anonymous net, one on the open pin.
    assert unverified == {"nfet": 4 + 2 + 1, "pfet": 4 + 3}
    assert (inspected, unverified) == _flattened_tally(netlist)


@pytest.mark.parametrize("body_in_leaf", [True, False], ids=["bodies", "feedthrough"])
def test_one_leaf_net_on_two_pins_joins_the_parent_nets(body_in_leaf):
    """A leaf net carrying two pins ties the parent nets wired to them, so a
    body on the parent's substrate net is then on a named net too. No flatten
    oracle here: KLayout 0.30.14's flatten disconnects the leaf's body in this
    shape."""
    build = _Builder()
    leaf = build.circuit("LEAF")
    tie = leaf.create_net()
    build.pin(leaf, "A", tie)
    build.pin(leaf, "B", tie)
    if body_in_leaf:
        build.device(leaf, "nfet", tie)
    top = build.circuit("TOP")
    substrate = top.create_net("vsubs")
    build.device(top, "nfet", substrate)
    build.instance(top, leaf, A=substrate, B=top.create_net("VSS"))

    inspected, unverified = _tally(build.netlist)

    assert inspected == {"nfet": 2 if body_in_leaf else 1}
    assert unverified == {}


def test_hierarchy_with_no_eligible_device_is_unchecked():
    build = _Builder()
    leaf = build.circuit("LEAF")
    build.device(leaf, "res")
    build.instance(build.circuit("TOP"), leaf)
    build.device(build.circuit("ORPHAN"), "nfet")

    inspected, unverified = _tally(build.netlist)
    body = lvs_body._body_verification_report(inspected, unverified, _DECK)

    assert body["status"] == lvs.BODY_STATUS_UNCHECKED
    assert body["inspected_count"] == 0
    assert "the subcircuits it instantiates" in body["reason"]
