"""Ownership of a port that several card terminals hold through one shared
diffusion region (issue #12535), on hand-written claims.

A :class:`~klayout_tools.extract_network_mapping.SharedPortOwner` claim says
geometry verified that every claimant reaches the contact through the same
diffusion polygon. Such a port is grouped, mapped and reduced with all its
holders on one node. A port with several plain claims stays contested.
``test_extract_resistance_graph_shared_diffusion.py`` covers the layouts.
"""

from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import patch

import klayout.db as kdb
import pytest

from klayout_tools import extract_graph_mos
from klayout_tools.extract_graph_admission import (
    build_admitted_graph,
    group_owned_ports,
)
from klayout_tools.extract_graph_mos import _diffusion_role, _same_diffusion
from klayout_tools.extract_network_mapping import (
    SHARED_REGION_REASON,
    SharedPortOwner,
    _owners_need_pin,
    _with_selected_resistance,
    electrical_nodes,
    map_device_terminals,
    shared_port_holders,
)
from klayout_tools.extract_resistance_network import reduced_network_plan
from test_extract_resistance_graph_admission import (
    DBU,
    _contact,
    _network_run,
    _shared_diffusion_fingers,
    _strips,
)


def test_four_contacts_compare_the_same_two_polygons_once(tmp_path):
    with patch.object(
        extract_graph_mos, "_same_diffusion", wraps=_same_diffusion
    ) as compare:
        _network_run(tmp_path, "shared", _shared_diffusion_fingers())
    compare.assert_called_once()


def test_only_matching_physical_diffusion_can_cross_flavour_passes():
    polygon = kdb.Region(kdb.Box(0, 0, 100, 100))
    default = [("nfet_sd", polygon)]
    assert _same_diffusion(default, [(_diffusion_role("nfet_sd_lvt", "lvt"), polygon)])
    for layer in ("pfet_sd_lvt", "nfet_sd_recognition_lvt", "nfet_sd_other"):
        assert not _same_diffusion(default, [(_diffusion_role(layer, "lvt"), polygon)])


def test_zero_ohm_checks_compare_distinct_ports_once():
    """More cards on the region must not multiply the row comparisons."""
    pairs = [[0.0, 0.0, 5.0], [0.0, 0.0, 5.0], [5.0, 5.0, 0.0]]
    cards = [(0, 1)] * 20
    with patch.object(math, "isclose", wraps=math.isclose) as compare:
        assert electrical_nodes(pairs, [*cards, (2,)]) == [cards, [(2,)]]
    assert compare.call_count <= len(pairs)
    pairs[1][2] = pairs[2][1] = 6.0
    assert electrical_nodes(pairs, [*cards, (2,)]) is None


def test_shared_port_holders_needs_every_claim_verified():
    near, far = "via@0.1,0.1", "via@0.3,0.1"
    shared = [SharedPortOwner(card, 1, port) for card in (7, 8) for port in (near, far)]
    assert shared_port_holders(shared) == {
        near: ((7, 1), (8, 1)),
        far: ((7, 1), (8, 1)),
    }
    assert shared_port_holders([(7, 1, near), (9, 1, far)]) == {}
    # One unverified claim contests the port.
    assert shared_port_holders([*shared[:3], (8, 1, far)]) is None
    # Terminals on one region reach the same contacts.
    assert shared_port_holders([*shared, (8, 1, "via@0.5,0.1")]) is None
    # A verified claim nobody shares is an ordinary one.
    assert shared_port_holders([SharedPortOwner(7, 1, near)]) == {}


def test_owners_need_pin_for_shared_terminals():
    port = "via@0.1,0.1"
    shared = [SharedPortOwner(7, 1, port), SharedPortOwner(8, 1, port)]
    assert _owners_need_pin(1, shared, 2)
    assert not _owners_need_pin(1, [(7, 1, port)], 2)
    # Contested without a shared region: only the two-port rule applies.
    assert not _owners_need_pin(3, [(7, 1, port), (8, 1, port)], 3)
    assert _owners_need_pin(2, [(7, 1, port), (8, 1, port)], 3)
    assert _owners_need_pin(4, [], 3)


def test_group_owned_ports_counts_a_shared_region_once():
    near, far, lone = (_contact(x) for x in (40, 60, 240))
    claims = [
        SharedPortOwner(card, terminal, port.name)
        for card, terminal in ((7, 2), (8, 0))
        for port in (near, far)
    ]
    grouping = group_owned_ports([near, far, lone], [*claims, (8, 2, lone.name)])
    assert [port.name for port in grouping.ports] == [
        "device@0.0500,0.0500",
        "device@0.2500,0.0500",
    ]
    assert grouping.owners == (
        (7, 2, "device@0.0500,0.0500"),
        (8, 0, "device@0.0500,0.0500"),
        (8, 2, "device@0.2500,0.0500"),
    )
    assert [isinstance(o, SharedPortOwner) for o in grouping.owners] == [
        True,
        True,
        False,
    ]
    assert grouping.cards == (("device@0.0500,0.0500", (near, far)),)
    assert (grouping.raw_terminals, grouping.adjusted_terminals) == (3, 2)


def test_shared_region_on_separate_strips_keeps_its_shared_claims():
    """Split back into its contacts, the region is still both cards'."""
    role, ports, _ = _strips(((0, 0, 100, 100), (200, 0, 300, 100)), False)
    claims = [SharedPortOwner(card, 1, port.name) for card in (1, 2) for port in ports]
    graph, grouping = build_admitted_graph(
        [role], ports, [], DBU, claims, {"max_terminals": 1}
    )
    assert grouping.ports == tuple(ports)
    assert sorted(grouping.owners) == sorted(claims)
    assert all(isinstance(owner, SharedPortOwner) for owner in grouping.owners)
    assert shared_port_holders(grouping.owners) is not None
    assert graph.diagnostics[0].detail["adjusted_terminals"] == 2


def test_map_device_terminals_gives_shared_ports_to_every_holder():
    ports = ["pin:D@5,5", "via@1,0", "via@2,0", "via@9,9"]
    positions = [(0.0, 0.0), (3.0, 0.0)]
    owners = [(0, 1), (0, 2), (1, 1), (1, 2)]
    assert map_device_terminals(ports, positions, assigned=owners) == (
        None,
        "terminal_mismatch",
    )
    mapping, reason = map_device_terminals(
        ports, positions, assigned=owners, shared_ports={1, 2}
    )
    assert reason is None
    assert mapping.device_groups == ((1, 2), (1, 2))
    # The open landing is internal: three ports for one region and no card.
    assert mapping.pin_index == 0
    # Sharing one port does not make another one shareable.
    assert map_device_terminals(
        ports, positions, assigned=[*owners, (0, 3), (1, 3)], shared_ports={1, 2}
    ) == (None, "terminal_mismatch")


def _selected(terminals, owners):
    return _with_selected_resistance(
        {
            "status": "ok",
            "terminals": terminals,
            "pair_resistance_ohm": [[0.0, 5.0], [5.0, 0.0]],
            "legacy_resistance_ohm": 42.0,
        },
        owners=owners,
    )


def test_two_ports_with_a_shared_region_select_no_scalar():
    region, pin = "device@1,0", "pin:D@5,5"
    shared = [SharedPortOwner(card, 1, region) for card in (0, 1)]
    result = _selected([region, pin], shared)
    assert result["resistance_source"] == "legacy"
    assert result["resistance_source_reason"] == SHARED_REGION_REASON
    assert result["selected_resistance_ohm"] == 42.0
    assert _selected([region, pin], [(0, 1, region)])["resistance_source"] == "graph"


def test_two_contacts_with_unverified_claims_keep_the_star():
    ports = ["via@1,0", "via@2,0"]
    owners = [(card, 1, port) for card in (0, 1) for port in ports]
    assert _selected(ports, owners)["resistance_source_reason"] == "terminal_mismatch"
    assert (
        _selected(ports, owners[:2])["resistance_source_reason"] == "terminal_mismatch"
    )


def _plan(owners, external_pins):
    entry = _selected(["device@1,0", "pin:D@5,5"], owners)
    entry = {
        "resistance_graph": entry,
        "_device_port_owners": owners,
        "_network_external_pins": external_pins,
    }
    refs = [
        SimpleNamespace(
            device=lambda card=card: SimpleNamespace(
                id=lambda: card, trans=SimpleNamespace(disp=kdb.DPoint(card, 0.0))
            ),
            terminal_id=lambda: 1,
        )
        for card in (0, 1)
    ]
    network, mapping = reduced_network_plan(
        entry,
        refs,
        emit_resistance_network=True,
        variant_dropped_r=False,
        variant_dropped_c=False,
        emit_selected_resistance=False,
    )
    return network, mapping, entry["resistance_graph"]["network"]


def test_plan_reduces_a_two_port_shared_region_to_one_resistor():
    shared = [SharedPortOwner(card, 1, "device@1,0") for card in (0, 1)]
    network, mapping, written = _plan(shared, 1)
    assert written == {
        "written": "reduced",
        "resistor_count": 1,
        "fallback_reason": None,
    }
    assert mapping.device_groups == ((0,), (0,)) and mapping.pin_index == 1
    assert network.coincident == ((0, 0),)
    (resistor,) = network.resistors
    assert (resistor.terminal_a, resistor.terminal_b) == (0, 1)
    assert resistor.resistance_ohm == pytest.approx(5.0, rel=1e-9)


def test_plan_refuses_a_shared_region_with_an_unlocated_pin():
    """A second external pin has no port: the region's cards are grouped,
    so the pin cannot be left on an arbitrary card's node."""
    shared = [SharedPortOwner(card, 1, "device@1,0") for card in (0, 1)]
    network, _, written = _plan(shared, 2)
    assert network is None
    assert written == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
