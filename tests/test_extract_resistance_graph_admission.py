"""Terminal-cap admission by card-terminal ownership (issue #10135).

A net reaches the graph builder by its port count. On a deck without
diffusion contacts every one-sided MOS contact is its own port, so a
contacted parallel-finger net was refused before the ownership grouping of
issue #9965 could reduce it. Over the cap, the contacts one card terminal
owns are counted once -- and built as one port -- so a net that reduces to
its cards is admitted under the configured cap. Conflicting owners, and a
card whose contacts reach separate conductors, keep every raw port.

``test_extract_resistance_graph_admission_count.py`` covers the count a
refusal names (issue #11991).
"""

from __future__ import annotations

from collections import Counter

import klayout.db as kdb
import pytest

from klayout_tools.extract_graph_admission import (
    build_admitted_graph,
    group_owned_ports,
    split_card_ports,
)
from klayout_tools.extract_graph_mos import graph_port_name
from klayout_tools.extract_resistance_graph import (
    PortInput,
    RoleInput,
    terminal_resistance_matrix,
)
from test_extract_resistance_network import _run_pex_trunk
from test_extract_resistance_network_fingers import _cards, _parallel_fingers

DBU = 0.001


def _single_cell(top, layout, layer, datatype, *bounds):
    top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(*bounds))


def _new_top(name):
    layout = kdb.Layout()
    layout.dbu = DBU
    return layout, layout.create_cell(name)


def _sky130_fingers(labels):
    """A top cell drawing SKY130 nfet fingers; ``labels`` pins the netlist."""
    layout, top = _new_top("TOP")

    def rect(layer, datatype, *bounds):
        _single_cell(top, layout, layer, datatype, *bounds)

    for layer, name, x, y in labels:
        top.shapes(layout.layer(layer, 5)).insert(kdb.Text(name, x, y))
    return layout, rect


def _shared_diffusion_fingers():
    """Two fingers on one active bar. The drain region between the gates is
    both cards' terminal, so each of its contacts has conflicting owners;
    the source regions belong to one card each."""
    layout, rect = _sky130_fingers(
        [(67, "S", 3000, -900), (67, "D", 3000, 2650), (66, "G", 3000, 1550)]
    )
    rect(65, 20, 0, 0, 6000, 1000)  # active
    rect(93, 44, -150, -150, 6150, 1150)  # N+ implant
    for x in (1500, 4300):
        rect(66, 20, x, -300, x + 200, 1700)  # gate finger
    rect(66, 20, 1500, 1500, 4500, 1700)  # common gate
    for x in (500, 2500, 3500, 5500):
        for y in (250, 750):
            rect(66, 44, x - 85, y - 85, x + 85, y + 85)
    rect(67, 20, 400, -1050, 600, 930)  # source stub, finger 1
    rect(67, 20, 5400, -1050, 5600, 930)  # source stub, finger 2
    rect(67, 20, 100, -1050, 6000, -750)  # source bus
    rect(67, 20, 2400, 80, 2600, 2800)
    rect(67, 20, 3400, 80, 3600, 2800)
    rect(67, 20, 1200, 2500, 5500, 2800)  # drain bus
    return layout


def _isolated_source_islands():
    """One finger whose source diffusion carries two li1 islands. The
    extractor joins them through the device face; the graph sees two
    conductors, so the second island's contact has no pair resistance."""
    layout, rect = _sky130_fingers(
        [(67, "S", 250, 250), (67, "D", 1350, 2650), (66, "G", 800, 1550)]
    )
    rect(65, 20, 0, 0, 1600, 1000)  # active
    rect(93, 44, -150, -150, 1750, 1150)  # N+ implant
    rect(66, 20, 700, -300, 900, 1700)  # gate
    for y in (250, 750):
        rect(66, 44, 165, y - 85, 335, y + 85)  # source contacts
    rect(66, 44, 1265, 165, 1435, 335)  # drain contact
    rect(67, 20, 100, 100, 400, 400)  # source island with the pin
    rect(67, 20, 100, 600, 400, 930)  # isolated source island
    rect(67, 20, 1200, 80, 1500, 2800)  # drain li1
    return layout


def _wide_parallel_fingers(fingers=17, rows=(200, 400, 600, 800)):
    """``fingers`` parallel fingers, four contacts per source and drain
    face: 69 raw ports per net against 17 cards and a pin."""
    layout, rect = _sky130_fingers(
        [(67, "S", 2000, -900), (67, "D", 3000, 2650), (66, "G", 800, 1550)]
    )
    for i in range(fingers):
        x = i * 2000
        rect(65, 20, x, 0, x + 1600, 1000)  # active
        rect(93, 44, x - 150, -150, x + 1750, 1150)  # N+ implant
        rect(66, 20, x + 700, -300, x + 900, 1700)  # gate finger
        for dx in (250, 1350):
            for y in rows:
                rect(66, 44, x + dx - 85, y - 85, x + dx + 85, y + 85)
        rect(67, 20, x + 100, -1050, x + 400, 930)
        rect(67, 20, x + 1200, 80, x + 1500, 2800)
    end = (fingers - 1) * 2000
    rect(66, 20, 700, 1500, end + 900, 1700)  # common gate
    rect(67, 20, 100, -1050, end + 400, -750)  # source bus
    rect(67, 20, 1200, 2500, end + 1500, 2800)  # drain bus
    return layout


def _network_run(tmp_path, name, layout, caps=None):
    """``klt pex --resistance-graph --resistance-network`` on ``layout``."""
    return _run_pex_trunk(
        tmp_path,
        name,
        layout,
        resistance_graph=True,
        resistance_network=True,
        resistance_graph_caps=caps,
    )


def _net(report, name):
    return next(
        n for n in report["extraction"]["resistance_graph"]["nets"] if n["net"] == name
    )


def _net_resistors(path, net):
    """``{frozenset((a, b)): ohm}`` for the net's emitted pair resistors."""
    return {
        frozenset(card[1:3]): float(card[3])
        for card in _cards(path)
        if card[0].startswith(f"R{net}_g")
    }


def _has_star_leg(path, net):
    return any(card[0].startswith(f"R{net}_t") for card in _cards(path))


# -- klt pex on the parallel-finger fixtures --------------------------------


@pytest.mark.parametrize(("net", "cap"), [("D", 4), ("S", 4), ("G", 3)])
def test_owned_ports_admit_an_over_cap_parallel_net(tmp_path, net, cap):
    """Raw ports over the cap, card terminals under it: the net builds and
    writes the resistors the same fixture writes with raw-port headroom,
    with the pin kept as its own terminal."""
    layout = _parallel_fingers(split_gates=net == "G", gate_landing=True)
    reference, reference_path = _network_run(tmp_path, "reference", layout)
    assert len(_net(reference, net)["terminals"]) > cap
    grouped, grouped_path = _network_run(
        tmp_path, "grouped", layout, {"max_terminals": cap}
    )
    result = _net(grouped, net)
    assert result["network"] == _net(reference, net)["network"]
    assert result["network"]["written"] == "reduced"
    # One port per card terminal, one for the pin, one per unowned landing.
    assert (
        result["terminals"]
        == {
            "G": [
                "device@0.8000,0.0000",
                "pin:G@0.8000,1.5500",
                "via@-0.4000,0.5000",
            ],
            "D": [
                "device@1.3500,0.2500",
                "device@5.3500,0.2500",
                "pin:D@3.0000,2.6500",
                "via@3.5350,2.6250",
            ],
            "S": [
                "device@0.2500,0.2500",
                "device@4.2500,0.2500",
                "pin:S@2.0000,-0.9000",
            ],
        }[net]
    )
    assert len(result["pair_resistance_ohm"]) == len(result["terminals"])
    assert result["diagnostics"] == []
    resistors = _net_resistors(grouped_path, net)
    assert len(resistors) == result["network"]["resistor_count"] > 0
    assert resistors == pytest.approx(_net_resistors(reference_path, net), rel=1e-6)
    assert len([c for c in _cards(grouped_path) if c[0].startswith("M$")]) == 2


def test_parallel_fingers_reduce_under_the_default_cap(tmp_path):
    """The issue's case at the default caps: 69 raw ports per net stay over
    the 64 cap, the 17 cards and the pin do not, so each net writes the
    reduced network with one port per card."""
    report, path = _network_run(tmp_path, "wide", _wide_parallel_fingers())
    assert "caps" not in report["extraction"]["resistance_graph"]
    for name in ("D", "S"):
        result = _net(report, name)
        assert Counter(t.split("@", 1)[0] for t in result["terminals"]) == {
            "device": 17,
            f"pin:{name}": 1,
        }
        assert len(result["pair_resistance_ohm"]) == 18
        assert result["diagnostics"] == []
        assert result["network"]["written"] == "reduced"
    resistors = _net_resistors(path, "D")
    assert len(resistors) == _net(report, "D")["network"]["resistor_count"] > 0
    assert all(ohm > 0 for ohm in resistors.values())
    assert len([c for c in _cards(path) if c[0].startswith("M$")]) == 17


def test_card_terminals_over_the_cap_keep_the_cap(tmp_path):
    """Four card, pin and landing terminals still exceed a cap of three:
    the net stays ``graph_too_large``, now naming both counts."""
    report, path = _network_run(
        tmp_path, "over", _parallel_fingers(), {"max_terminals": 3}
    )
    drain = _net(report, "D")
    assert drain["diagnostics"] == [
        {
            "code": "graph_too_large",
            "message": "4 terminals exceed the 3 cap",
            "detail": {
                "terminals": 4,
                "max_terminals": 3,
                "raw_terminals": 6,
                "adjusted_terminals": 4,
            },
        }
    ]
    assert drain["resistance_source"] == "legacy"
    assert drain["fallback_reason"] == "graph_too_large"
    assert drain["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "graph_too_large",
    }
    assert _has_star_leg(path, "D")
    assert _net(report, "S")["network"]["written"] == "reduced"


@pytest.mark.parametrize("cap", ["max_cells", "max_nodes", "max_edges"])
def test_grouped_graph_keeps_the_geometry_caps(tmp_path, cap):
    """The cell, node and edge caps bound the grouped graph as before, and
    their diagnostic is not the terminal cap's."""
    report, _ = _network_run(
        tmp_path, cap, _parallel_fingers(), {"max_terminals": 4, cap: 3}
    )
    drain = _net(report, "D")
    (diagnostic,) = drain["diagnostics"]
    assert diagnostic["code"] == "graph_too_large"
    assert "max_terminals" not in diagnostic["detail"]
    assert drain["network"]["fallback_reason"] == "graph_too_large"


@pytest.mark.parametrize("limit", ["max_cells", "max_nodes", "max_edges"])
def test_unverified_over_cap_count_names_the_build_limit(tmp_path, limit):
    """A build cap too small for the connectivity check leaves the count
    unknown, naming that cap -- not the report of conflicting owners."""
    report, _ = _network_run(
        tmp_path, "no_probe", _parallel_fingers(), {"max_terminals": 3, limit: 1}
    )
    drain = _net(report, "D")
    (diagnostic,) = drain["diagnostics"]
    assert diagnostic["detail"] == {
        "terminals": 6,
        "max_terminals": 3,
        "raw_terminals": 6,
        "adjusted_terminals": None,
        "adjusted_terminals_reason": "build_limit",
        "adjusted_terminals_limits": [limit],
    }
    assert drain["network"]["fallback_reason"] == "graph_too_large"


def test_conflicting_contact_owners_keep_the_raw_terminal_cap(tmp_path):
    """The shared drain's contacts have two owners each, so no count can
    replace the raw one: the cap applies to it and the adjusted count is
    explicitly unknown. The unshared source still groups."""
    report, path = _network_run(
        tmp_path, "shared", _shared_diffusion_fingers(), {"max_terminals": 3}
    )
    drain = _net(report, "D")
    assert drain["diagnostics"] == [
        {
            "code": "graph_too_large",
            "message": "5 terminals exceed the 3 cap",
            "detail": {
                "terminals": 5,
                "max_terminals": 3,
                "raw_terminals": 5,
                "adjusted_terminals": None,
                "adjusted_terminals_reason": "conflicting_owners",
            },
        }
    ]
    assert drain["network"]["fallback_reason"] == "graph_too_large"
    assert _has_star_leg(path, "D")
    assert _net(report, "S")["terminals"] == [
        "device@0.5000,0.2500",
        "device@5.5000,0.2500",
        "pin:S@3.0000,-0.9000",
    ]
    assert _net(report, "S")["network"]["written"] == "reduced"


def test_conflicting_owners_still_refuse_the_reduction_at_headroom(tmp_path):
    """Under the cap nothing is grouped and the safeguard is unchanged: a
    contested contact keeps the legacy star with ``terminal_mismatch``."""
    report, _ = _network_run(tmp_path, "shared", _shared_diffusion_fingers())
    assert _net(report, "D")["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }


def test_isolated_device_face_keeps_null_pairs_and_the_legacy_star(tmp_path):
    """One face alone in a second conductor group: the cross pairs stay
    ``null``, no network is written and the star keeps the legacy R."""
    report, path = _network_run(tmp_path, "islands", _isolated_source_islands())
    source = _net(report, "S")
    assert source["terminals"] == [
        "pin:S@0.2500,0.2500",
        "via@0.2500,0.2500",
        "via@0.2500,0.7500",
    ]
    assert source["pair_resistance_ohm"] == [
        [0.0, 0.0, None],
        [0.0, 0.0, None],
        [None, None, 0.0],
    ]
    assert [d["code"] for d in source["diagnostics"]] == ["terminals_disconnected"]
    assert source["fallback_reason"] == "terminal_count_not_two"
    assert source["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "pair_resistance_unavailable",
    }
    (resistor,) = [c for c in _cards(path) if c[0].startswith("RS_t")]
    assert float(resistor[3]) == pytest.approx(
        source["legacy_resistance_ohm"], rel=1e-6
    )


@pytest.mark.parametrize("cap", [1, 2])
def test_a_card_on_separate_conductors_is_not_grouped(tmp_path, cap):
    """Both contacts share a card with the pin's contact but reach separate
    conductors: merging them would tie the islands, so the card keeps its
    contacts and the net its raw count."""
    report, path = _network_run(
        tmp_path, "islands", _isolated_source_islands(), {"max_terminals": cap}
    )
    source = _net(report, "S")
    assert source["diagnostics"] == [
        {
            "code": "graph_too_large",
            "message": f"3 terminals exceed the {cap} cap",
            "detail": {
                "terminals": 3,
                "max_terminals": cap,
                "raw_terminals": 3,
                "adjusted_terminals": 3,
            },
        }
    ]
    assert source["network"]["written"] == "legacy"
    assert _has_star_leg(path, "S")


# -- the grouping itself ----------------------------------------------------


def _contact(x):
    box = kdb.Box(x, 40, x + 20, 60)
    return PortInput(graph_port_name("via", box, DBU), (("metal0", box),))


def test_group_owned_ports_counts_each_card_once():
    near, far, lone, loose = (_contact(x) for x in (40, 60, 240, 440))
    pin = PortInput("pin:N@5.0000,0.0500", (("metal0", kdb.Box(500, 40, 510, 60)),))
    ports = [near, far, lone, loose, pin]
    grouping = group_owned_ports(
        ports,
        [(7, 1, near.name), (7, 1, far.name), (7, 2, lone.name), (7, 2, lone.name)],
    )
    assert [port.name for port in grouping.ports] == [
        "device@0.0500,0.0500",
        "device@0.2500,0.0500",
        "pin:N@5.0000,0.0500",
        "via@0.4500,0.0500",
    ]
    assert grouping.owners == (
        (7, 1, "device@0.0500,0.0500"),
        (7, 2, "device@0.2500,0.0500"),
    )
    assert grouping.ports[0].patches == (near.patches + far.patches)
    assert grouping.cards == (("device@0.0500,0.0500", (near, far)),)
    assert (grouping.raw_terminals, grouping.adjusted_terminals) == (5, 4)


def test_group_owned_ports_leaves_a_contested_port_ungrouped():
    near, far = _contact(40), _contact(60)
    grouping = group_owned_ports(
        [near, far], [(7, 1, near.name), (7, 2, near.name), (7, 2, far.name)]
    )
    assert grouping.ports == (near, far)
    assert grouping.owners is None
    assert grouping.cards == ()
    assert (grouping.raw_terminals, grouping.adjusted_terminals) == (2, None)


def test_group_owned_ports_keeps_a_card_whose_port_name_is_taken():
    """A device-body edge already named like the card's first contact: the
    card keeps its contacts as individually owned ports."""
    near, far = _contact(40), _contact(60)
    edge = PortInput("device@0.0500,0.0500", (("poly", kdb.Box(50, 0, 50, 100)),))
    grouping = group_owned_ports(
        [edge, near, far], [(7, 1, near.name), (7, 1, far.name)]
    )
    assert grouping.ports == (edge, near, far)
    assert grouping.owners == ((7, 1, near.name), (7, 1, far.name))
    assert grouping.adjusted_terminals == 3


def _strips(boxes, owned):
    """A metal0 role over ``boxes`` with one contact per strip, claimed by
    one card when ``owned``."""
    contacts = [_contact(x) for x in (40, 240)]
    role = RoleInput("metal0", 0.125, tuple(kdb.Box(*box) for box in boxes))
    owners = [(1, 1, port.name) for port in contacts] if owned else []
    return role, contacts, owners


@pytest.mark.parametrize("cap", [1, 2], ids=["over_cap", "headroom"])
def test_build_admitted_graph_never_ties_separate_conductors(cap):
    """Both contacts on separate strips belong to one card. With headroom
    the raw pair is ``null``; over the cap, merging them would invent the
    tie the raw graph refuses to make, so the raw count stands."""
    role, ports, claims = _strips(((0, 0, 100, 100), (200, 0, 300, 100)), True)
    graph, grouping = build_admitted_graph(
        [role], ports, [], DBU, claims, {"max_terminals": cap}
    )
    if cap == 2:
        assert grouping is None
        assert [name for name, _ in graph.terminals] == [port.name for port in ports]
        matrix = terminal_resistance_matrix(graph)
        assert [d.code for d in matrix.diagnostics] == ["terminals_disconnected"]
        return
    assert grouping.ports == tuple(ports)
    assert grouping.owners == tuple(claims)
    assert grouping.adjusted_terminals == 2
    (diagnostic,) = graph.diagnostics
    assert (diagnostic.code, diagnostic.detail) == (
        "graph_too_large",
        {
            "terminals": 2,
            "max_terminals": 1,
            "raw_terminals": 2,
            "adjusted_terminals": 2,
        },
    )


def test_build_admitted_graph_merges_contacts_on_one_conductor():
    role, ports, claims = _strips(((0, 0, 300, 100),), True)
    graph, grouping = build_admitted_graph(
        [role], ports, [], DBU, claims, {"max_terminals": 1}
    )
    assert graph.status == "ok"
    assert [name for name, _ in graph.terminals] == ["device@0.0500,0.0500"]
    assert grouping.owners == ((1, 1, "device@0.0500,0.0500"),)
    assert grouping.adjusted_terminals == 1


def test_split_card_ports_keeps_a_card_on_one_conductor():
    role, ports, claims = _strips(((0, 0, 300, 100),), True)
    grouping = group_owned_ports(ports, claims)
    graph = build_admitted_graph([role], list(grouping.ports), [], DBU, [], None)[0]
    assert split_card_ports(graph, grouping) is grouping
