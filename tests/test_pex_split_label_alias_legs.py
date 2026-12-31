"""A leg is named after the node the *written* deck gives its net, aliases
included (issue #9557).

``NetlistSpiceWriter`` suffixes a repeated label ``NAME$1`` by itself, but the
extraction also renames nets while it serializes (``spice_net_aliases``):
``--safe-spice-names`` gives every duplicate an explicit ``NAME$<n>`` whose
suffix steps over names that are the same node to a case-insensitive reader,
and a below-top net that shadows a port takes an alias whichever net comes
first. Legs named from the writer's bare suffix then missed the node they
belong to: ``Y$1__t0`` and a drawn ``y$1``'s ``y$1__t0`` are one node to
``ngspice`` once ``--safe-spice-names`` has spelled them ``Y_1__t0`` and
``y_1__t0``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitics import _inject_parasitics
from klayout_tools.extract_top_cell_pins import (
    _BELOW_TOP_IDS,
    circuit_spice_aliases,
    spice_net_aliases,
    spice_port_names,
)
from klayout_tools.pex import _device_only_parity
from test_extract_case_collision import _relabel
from test_extract_case_collision_final_names import _gds, _make_inverter
from test_pex_device_only_split_label import _deck_node_names


def _circuit(nets, *, port=None, below_top=()):
    """``TOP`` with one net per ``(label, cluster_id)`` -- in that order --
    each carrying one resistor to ground. ``port`` names the label that gets
    a pin and ``below_top`` the cluster ids marked as below-top islands."""
    resistor = kdb.DeviceClassResistor()
    resistor.name = "R"
    netlist = kdb.Netlist()
    netlist.add(resistor)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    ground = circuit.create_net("0")
    for index, (label, net_id) in enumerate(nets):
        net = circuit.create_net(label)
        net.cluster_id = net_id
        if label == port and net_id not in below_top:
            circuit.connect_pin(circuit.create_pin(label).id(), net)
        device = circuit.create_device(resistor, f"R{index}")
        device.connect_terminal("A", net)
        device.connect_terminal("B", ground)
        device.trans = kdb.DCplxTrans(1.0, 0.0, False, 1.0, 1.8)
    if below_top:
        circuit.set_property(_BELOW_TOP_IDS, sorted(below_top))
    return netlist, circuit


def _legs_by_id(circuit, nets, **options):
    entries = [
        {
            "net": label,
            "net_id": net_id,
            "resistance_ohm": 6.0,
            "capacitance_ff": 3.0,
        }
        for label, net_id in nets
    ]
    report = _inject_parasitics(kdb, circuit, entries, [], "0", **options)
    return {
        entry["net_id"]: [t["leg_net"] for t in entry["terminals"]]
        for entry in report["nets"]
    }


_Y_Y_LOWER = [("Y", 11), ("Y", 13), ("y$1", 15)]


@pytest.mark.parametrize(
    ("safe", "second_y"),
    [
        # The writer's own suffix: ``Y$1`` and the drawn ``y$1`` are the case
        # twins the refusal (test_extract_case_collision_final_names) names.
        (False, "Y$1__t0"),
        # ``--safe-spice-names`` aliases the second ``Y`` past ``y$1``.
        (True, "Y$2__t0"),
    ],
)
def test_star_legs_follow_the_safe_names_alias(tmp_path, safe, second_y):
    netlist, circuit = _circuit(_Y_Y_LOWER)
    legs = _legs_by_id(circuit, _Y_Y_LOWER, safe_spice_names=safe)
    third_y = "y$1__t0" if safe else "y$1__t02"
    assert legs == {11: ["Y__t0"], 13: [second_y], 15: [third_y]}

    # Every leg is a node the real write, under the real aliases, carries.
    aliases = spice_net_aliases(netlist, all_duplicates=safe)
    with spice_port_names(netlist, aliases=aliases):
        tokens = _deck_node_names(netlist, tmp_path / "probe.spice")
    assert {leg for names in legs.values() for leg in names} <= set(tokens)
    if safe:  # the deck ngspice reads has no two nodes that differ only by case
        assert len({token.casefold() for token in tokens}) == len(tokens)


def test_legs_of_a_below_top_island_follow_the_port_alias(tmp_path):
    """The island is created first, so the writer's own rule would give the
    *port* the ``$1`` -- but the alias moves the island, and its legs with it."""
    nets = [("Y", 13), ("Y", 11)]
    netlist, circuit = _circuit(nets, port="Y", below_top=(13,))
    assert circuit_spice_aliases(circuit) == {13: "Y$1"}

    legs = _legs_by_id(circuit, nets)
    assert legs == {13: ["Y$1__t0"], 11: ["Y__t0"]}
    with spice_port_names(netlist, aliases=spice_net_aliases(netlist)):
        tokens = _deck_node_names(netlist, tmp_path / "probe.spice")
    assert {"Y$1", "Y$1__t0", "Y", "Y__t0"} <= set(tokens)


def test_circuit_spice_aliases_reads_the_production_rule():
    _, circuit = _circuit(_Y_Y_LOWER)
    assert circuit_spice_aliases(circuit) == {}
    assert circuit_spice_aliases(circuit, all_duplicates=True) == {13: "Y$2"}


def test_safe_names_deck_and_device_only_deck_stay_in_parity(tmp_path):
    """End to end on the layout the case-collision suite uses -- two ``Y``
    drains and a drawn ``y$1`` -- the deck's second ``Y`` (``Y_2``) carries
    ``Y_2__t0``, so the parasitic-free leg is the same circuit."""
    layout = _relabel(_make_inverter(), {"VGND": "y$1"})
    gds = _gds(tmp_path, layout)
    deck = tmp_path / "parasitic.spice"
    device_only = tmp_path / "device_only.spice"
    result = run_extract(
        gds, "sky130", output=str(deck), parasitics=True, safe_spice_names=True
    )
    run_extract(gds, "sky130", output=str(device_only), safe_spice_names=True)

    text = deck.read_text()
    assert " Y_2__t0 " in text and " y_1__t0 " in text and "Y_1__t0" not in text
    assert _device_only_parity(str(deck), str(device_only)) == {
        "device_card_count": 2,
        "device_cards_match": True,
    }
    renames = result["safe_spice_names"]["nets"]
    assert renames["Y$2__t0"] == "Y_2__t0" and renames["Y$2"] == "Y_2"
