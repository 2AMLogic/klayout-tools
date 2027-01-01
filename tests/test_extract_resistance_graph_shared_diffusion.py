"""Contacts on a diffusion shared by abutting MOS fingers (issue #12535).

The diffusion between two gates on one active bar is a terminal of both
cards. On a deck without diffusion contacts (sky130) each contact on it is a
graph port, and both cards own it. That used to read as conflicting owners
and sent the whole net back to the legacy star. The extractor gives both
card terminals the same diffusion polygon, so the shared claim is verified:
the region's contacts share one potential and both cards sit on that node.
A port contested for any other reason still refuses the net.

``test_extract_resistance_graph_shared_owners.py`` covers the ownership,
grouping and mapping rules on hand-written claims.
"""

from __future__ import annotations

from collections import Counter

import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_network_mapping import SHARED_REGION_REASON
from test_extract_resistance_graph_admission import (
    _has_star_leg,
    _net,
    _net_resistors,
    _network_run,
    _shared_diffusion_fingers,
    _single_cell,
    _sky130_fingers,
)
from test_extract_resistance_network import _run_pex_trunk
from test_extract_resistance_network_fingers import _cards
from test_extract_resistance_network_fingers import (
    built_graphs as built_graphs,
)

REGION = [f"via@{x:.4f},{y:.4f}" for x in (2.5, 3.5) for y in (0.25, 0.75)]
PIN = "pin:D@3.0000,2.6500"
GROUPED = "device@2.5000,0.2500"
REGION_OHM = 71.2008442774


def _abutting_fingers(gates, rows):
    """``gates`` fingers on one active bar with ``len(rows)`` contacts per
    region. Regions alternate between nets ``S`` and ``D``, and every region
    between two gates is a terminal of both."""
    layout, rect = _sky130_fingers(
        [(67, "S", 800, -900), (67, "D", 1400, 2650), (66, "G", 800, 1600)]
    )
    end = gates * 600 + 400
    rect(65, 20, 0, 0, end, 1000)  # active
    rect(93, 44, -150, -150, end + 150, 1150)  # N+ implant
    for i in range(gates):
        rect(66, 20, i * 600 + 400, -300, i * 600 + 600, 1700)  # gate finger
    rect(66, 20, 400, 1500, end - 400, 1700)  # common gate
    for i in range(gates + 1):
        x = i * 600 + 200
        for y in rows:
            rect(66, 44, x - 85, y - 85, x + 85, y + 85)
        if i % 2:
            rect(67, 20, x - 100, 80, x + 100, 2800)  # drain strap
        else:
            rect(67, 20, x - 100, -1050, x + 100, 930)  # source strap
    rect(67, 20, 100, -1050, end - 100, -750)  # source bus
    rect(67, 20, 700, 2500, end - 100, 2800)  # drain bus
    return layout


def _bridged_islands():
    """Two fingers on separate active islands. One wide contact lands on
    both islands' drain diffusion, so both cards claim it, each through a
    diffusion polygon of its own."""
    layout, rect = _sky130_fingers(
        [(67, "S", 1800, -900), (67, "D", 1500, 2650), (66, "G", 1800, 1600)]
    )
    for x in (0, 2000):
        rect(65, 20, x, 0, x + 1600, 1000)  # active island
        rect(93, 44, x - 150, -150, x + 1750, 1150)  # N+ implant
        rect(66, 20, x + 700, -300, x + 900, 1700)  # gate finger
    rect(66, 20, 700, 1500, 2900, 1700)  # common gate
    for x in (250, 3350):
        rect(66, 44, x - 85, 415, x + 85, 585)  # source contact
        rect(67, 20, x - 100, -1050, x + 100, 930)  # source strap
    rect(67, 20, 150, -1050, 3450, -750)  # source bus
    rect(66, 44, 1300, 415, 2300, 585)  # the contact over both islands
    rect(67, 20, 1200, 300, 2400, 700)
    rect(67, 20, 1700, 300, 1900, 2800)
    rect(67, 20, 1200, 2500, 3000, 2800)  # drain bus
    rect(67, 44, 2450, 2540, 2620, 2710)  # one-sided mcon, no device here
    return layout


def _sd_nodes(cards, net):
    """Each MOS card's source/drain node on ``net``, in card order."""
    return [
        node
        for card in cards
        if card[0].startswith("M$")
        for node in (card[1], card[3])
        if node == net or node.startswith(f"{net}__t")
    ]


def _merged_nodes(resistors):
    """``root(node)``: the node that stands for ``node`` once every 0 ohm
    resistor has made its two ends one node."""
    alias: dict[str, str] = {}

    def root(node):
        while node in alias:
            node = alias[node]
        return node

    for a, b, ohm in resistors:
        if ohm == 0 and root(a) != root(b):
            alias[root(a)] = root(b)
    return root


def _nodal_rows(edges, names, currents):
    """The nodal equations of ``names`` as an augmented matrix. ``edges`` are
    ``(a, b, siemens)``; a node outside ``names`` is at 0 V."""
    index = {name: i for i, name in enumerate(names)}
    rows = [[0.0] * (len(names) + 1) for _ in names]
    for a, b, conductance in edges:
        for near, far in ((a, b), (b, a)):
            if near in index:
                rows[index[near]][index[near]] += conductance
                if far in index:
                    rows[index[near]][index[far]] -= conductance
    for node, current in currents.items():
        rows[index[node]][-1] += current
    return rows


def _solved(rows):
    """The solution of an augmented matrix, by Gauss-Jordan elimination."""
    size = len(rows)
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(rows[r][col]))
        rows[col], rows[pivot] = rows[pivot], rows[col]
        rows[col] = [value / rows[col][col] for value in rows[col]]
        for r in range(size):
            if r != col and rows[r][col]:
                factor = rows[r][col]
                rows[r] = [
                    v - factor * w for v, w in zip(rows[r], rows[col], strict=True)
                ]
    return [row[size] for row in rows]


def _dc_voltages(resistors, injections, ground):
    """Node voltages of a resistor network with ``ground`` at 0 V.
    ``resistors`` are ``(a, b, ohm)``; a 0 ohm resistor makes its ends one
    node. ``injections`` is the current (A) into each node."""
    root = _merged_nodes(resistors)
    edges = [(root(a), root(b), 1 / ohm) for a, b, ohm in resistors if ohm]
    names = sorted({node for a, b, _ in edges for node in (a, b)} - {root(ground)})
    currents: Counter = Counter()
    for node, current in injections.items():
        currents[root(node)] += current
    voltages = dict(
        zip(names, _solved(_nodal_rows(edges, names, currents)), strict=True)
    )
    return lambda node: voltages.get(root(node), 0.0)


def _written(path, net):
    """The net's written resistors as ``(a, b, ohm)``: network or star."""
    return [
        (card[1], card[2], float(card[3]))
        for card in _cards(path)
        if card[0].startswith((f"R{net}_g", f"R{net}_t"))
    ]


# -- the two-finger fixture --------------------------------------------------


@pytest.mark.parametrize("caps", [None, {"max_terminals": 3}], ids=["default", "cap3"])
@pytest.mark.parametrize("mixed_flavour", [False, True], ids=["same", "lvt"])
def test_shared_region_is_written_from_the_graph(tmp_path, caps, mixed_flavour):
    """Both cards' terminals sit on the node of the region's contacts, one
    resistor from the pin, under the cap and with the region grouped over
    it. The unshared source and the gate are written as before."""
    layout = _shared_diffusion_fingers()
    if mixed_flavour:
        # Only the first gate is low-Vt. Both passes see the same drain.
        _single_cell(layout.top_cell(), layout, 125, 44, -150, -150, 3000, 1150)
    report, path = _network_run(tmp_path, "shared", layout, caps)
    note = report["extraction"]["model"]["resistance_network"]
    assert "two-port graphs with shared diffusion" in note
    drain = _net(report, "D")
    assert drain["terminals"] == ([PIN, *REGION] if caps is None else [GROUPED, PIN])
    assert drain["diagnostics"] == []
    assert drain["network"] == {
        "written": "reduced",
        "resistor_count": 1,
        "fallback_reason": None,
    }
    # Two graph ports over the cap, but three emitted terminals: no scalar.
    assert drain["resistance_source"] == "legacy"
    assert drain["fallback_reason"] == (
        "terminal_count_not_two" if caps is None else SHARED_REGION_REASON
    )
    cards = _cards(path)
    first, second = _sd_nodes(cards, "D")
    assert first == second != "D"
    assert _net_resistors(path, "D") == {
        frozenset(("D", first)): pytest.approx(REGION_OHM, rel=1e-6)
    }
    assert not _has_star_leg(path, "D")
    source = _net(report, "S")
    assert source["network"]["written"] == "reduced"
    assert sorted(_net_resistors(path, "S").values()) == pytest.approx(
        [179.735013915] * 2, rel=1e-6
    )
    assert len(set(_sd_nodes(cards, "S"))) == 2
    gate = _net(report, "G")
    assert gate["terminals"] == ["device@1.6000,0.0000", "device@4.4000,0.0000"]
    assert gate["network"]["written"] == "scalar"


@pytest.mark.parametrize(
    ("pins", "island", "reason"),
    [
        ((), False, None),
        ((), True, "pair_resistance_unavailable"),
        ((3000, 4000), False, "terminal_mismatch"),
    ],
    ids=["internal", "disconnected", "ambiguous-pin"],
)
def test_two_raw_contacts_on_one_shared_region(tmp_path, pins, island, reason):
    """Only a connected pair on an internal net may collapse to one node."""
    layout = _shared_diffusion_fingers(
        drain_pins=pins, drain_rows=(250,), island=island
    )
    report, path = _network_run(tmp_path, "pair", layout)
    nets = report["extraction"]["resistance_graph"]["nets"]
    drain = next(n for n in nets if n["terminals"] == REGION[::2])
    assert drain["resistance_source"] == "legacy"
    assert drain["selected_resistance_ohm"] == drain["legacy_resistance_ohm"]
    assert (drain["pair_resistance_ohm"][0][1] is None) == island
    first, second = _sd_nodes(_cards(path), drain["net"])
    assert drain["network"]["fallback_reason"] == reason
    if reason is None:
        assert drain["fallback_reason"] == SHARED_REGION_REASON
        assert drain["network"]["written"] == "reduced"
        assert drain["network"]["resistor_count"] == 0
        assert first == second == drain["net"]
    else:
        assert drain["fallback_reason"] == reason
        assert drain["network"]["written"] == "legacy"
        assert first != second


@pytest.mark.parametrize("caps", [None, {"max_terminals": 3}], ids=["default", "cap3"])
def test_both_cards_report_the_region_contacts(tmp_path, caps):
    """``terminals[]`` names the same leg and the same contacts for both."""
    layout = _shared_diffusion_fingers()
    layout.write(str(tmp_path / "shared.gds"))
    report = run_extract(
        str(tmp_path / "shared.gds"),
        "sky130",
        output=str(tmp_path / "shared.spice"),
        parasitics=True,
        resistance_graph=True,
        emit_resistance_network=True,
        resistance_graph_caps=caps,
    )
    net = next(n for n in report["parasitics"]["nets"] if n["net"] == "D")
    first, second = net["terminals"]
    assert {first["terminal"], second["terminal"]} == {"S", "D"}
    assert first["device"] != second["device"]
    assert first["leg_net"] == second["leg_net"] != "D"
    for leg in (first, second):
        if caps is None:
            assert leg["graph_terminal"] == REGION[0]
            assert leg["graph_terminals"] == REGION
        else:
            assert leg["graph_terminal"] == GROUPED
            assert "graph_terminals" not in leg


def test_written_network_matches_a_dc_solve_with_both_fingers_conducting(
    tmp_path, built_graphs
):
    """1 A from each finger into the shared region, the pin grounded. The
    reference solves the extracted mesh itself with the region's contacts
    held together. The shared path carries both currents, so each finger
    sees twice the region-to-pin resistance: a star leg per card cannot."""
    layout = _shared_diffusion_fingers()
    report, path = _network_run(tmp_path, "shared", layout)
    ports = set(_net(report, "D")["terminals"])
    mesh = next(g for g in built_graphs if set(dict(g.terminals)) == ports)
    node_of = dict(mesh.terminals)
    region = [node_of[name] for name in REGION]
    solved = _dc_voltages(
        [(e.a, e.b, e.resistance_ohm) for e in mesh.edges]
        + [(region[0], other, 0.0) for other in region[1:]],
        {region[0]: 2.0},
        node_of[PIN],
    )
    expected = solved(region[0])
    assert expected == pytest.approx(2 * REGION_OHM, rel=1e-6)

    def finger_voltages(spice):
        nodes = _sd_nodes(_cards(spice), "D")
        assert len(nodes) == 2
        voltage = _dc_voltages(_written(spice, "D"), Counter(nodes), "D")
        return [voltage(node) for node in nodes]

    assert finger_voltages(path) == pytest.approx([expected] * 2, rel=1e-6)
    _, grouped = _network_run(tmp_path, "grouped", layout, {"max_terminals": 3})
    assert finger_voltages(grouped) == pytest.approx([expected] * 2, rel=1e-6)
    _, star = _run_pex_trunk(tmp_path, "star", layout)
    for voltage in finger_voltages(star):
        assert voltage != pytest.approx(expected, rel=0.25)


def test_grouped_region_keeps_the_star_without_network_mode(tmp_path):
    """``--resistance-graph`` alone has only the star to write. The two
    graph ports stand for three terminals, so it takes no scalar."""
    report, path = _run_pex_trunk(
        tmp_path,
        "graph_only",
        _shared_diffusion_fingers(),
        resistance_graph=True,
        resistance_graph_caps={"max_terminals": 3},
    )
    drain = _net(report, "D")
    assert drain["terminals"] == [GROUPED, PIN]
    assert drain["pair_resistance_ohm"][0][1] == pytest.approx(REGION_OHM, rel=1e-6)
    assert drain["resistance_source"] == "legacy"
    assert drain["fallback_reason"] == SHARED_REGION_REASON
    assert drain["selected_resistance_ohm"] == drain["legacy_resistance_ohm"]
    assert len(_written(path, "D")) == 2 and _has_star_leg(path, "D")


@pytest.mark.parametrize("cap", [None, 1, 3], ids=["headroom", "probe", "built"])
def test_region_on_separate_conductors_keeps_its_contacts_and_the_star(tmp_path, cap):
    """Half the region's contacts sit on an li1 island of their own. The
    region is never built as one port across the two conductors: the pairs
    between them stay ``null`` and the net keeps the star."""
    caps = None if cap is None else {"max_terminals": cap}
    report, path = _network_run(
        tmp_path, "island", _shared_diffusion_fingers(island=True), caps
    )
    drain = _net(report, "D")
    assert drain["network"]["written"] == "legacy"
    assert _has_star_leg(path, "D") and not _net_resistors(path, "D")
    if cap is None:
        assert drain["terminals"] == [PIN, *REGION]
        assert drain["pair_resistance_ohm"][1][3] is None
        assert [d["code"] for d in drain["diagnostics"]] == ["terminals_disconnected"]
        assert drain["network"]["fallback_reason"] == "pair_resistance_unavailable"
        return
    assert drain["diagnostics"] == [
        {
            "code": "graph_too_large",
            "message": f"5 terminals exceed the {cap} cap",
            "detail": {
                "terminals": 5,
                "max_terminals": cap,
                "raw_terminals": 5,
                "adjusted_terminals": 5,
            },
        }
    ]


# -- a port contested for another reason -------------------------------------


def test_contact_over_two_islands_is_refused_under_the_cap(tmp_path):
    """Both cards claim the contact and nothing else, as on a shared region,
    but through separate diffusion polygons: the claim stays contested."""
    report, path = _network_run(tmp_path, "bridge", _bridged_islands())
    drain = _net(report, "D")
    assert drain["terminals"] == [
        "pin:D@1.5000,2.6500",
        "via@1.8000,0.5000",
        "via@2.5350,2.6250",
    ]
    assert drain["diagnostics"] == []
    assert all(
        value is not None for row in drain["pair_resistance_ohm"] for value in row
    )
    assert drain["network"] == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "terminal_mismatch",
    }
    assert _has_star_leg(path, "D")


def test_contact_over_two_islands_is_refused_over_the_cap(tmp_path):
    report, path = _network_run(
        tmp_path, "bridge", _bridged_islands(), {"max_terminals": 2}
    )
    drain = _net(report, "D")
    assert drain["diagnostics"] == [
        {
            "code": "graph_too_large",
            "message": "3 terminals exceed the 2 cap",
            "detail": {
                "terminals": 3,
                "max_terminals": 2,
                "raw_terminals": 3,
                "adjusted_terminals": None,
                "adjusted_terminals_reason": "conflicting_owners",
            },
        }
    ]
    assert drain["network"]["fallback_reason"] == "graph_too_large"
    assert _has_star_leg(path, "D")


# -- many fingers ------------------------------------------------------------


def _finger_counts(report, name):
    return Counter(t.split("@", 1)[0] for t in _net(report, name)["terminals"])


def test_hundred_abutting_fingers_reduce_under_the_default_caps(tmp_path):
    """100 gates, four contacts per region: 201 and 205 raw ports, 50 and 51
    regions. Counting each region once fits the default 64-terminal cap."""
    report, path = _network_run(
        tmp_path, "hundred", _abutting_fingers(100, (200, 400, 600, 800))
    )
    assert "caps" not in report["extraction"]["resistance_graph"]
    cards = _cards(path)
    assert len([c for c in cards if c[0].startswith("M$")]) == 100
    for name, regions in (("D", 50), ("S", 51)):
        result = _net(report, name)
        assert _finger_counts(report, name) == {"device": regions, f"pin:{name}": 1}
        assert result["network"]["written"] == "reduced"
        assert result["network"]["fallback_reason"] is None
        assert len(_net_resistors(path, name)) == result["network"]["resistor_count"]
        assert not _has_star_leg(path, name)
        nodes = Counter(_sd_nodes(cards, name))
        # One node per region. Each holds two cards, bar the bar's two ends.
        assert len(nodes) == regions
        assert Counter(nodes.values()) == ({2: 50} if name == "D" else {2: 49, 1: 2})


def test_low_terminal_cap_names_the_count_that_clears_it(tmp_path):
    """Too low a cap reports how many terminals the regions need, and a
    rerun with that number is no longer refused by the terminal cap."""
    layout = _abutting_fingers(100, (200, 400, 600, 800))
    low, path = _network_run(tmp_path, "low", layout, {"max_terminals": 16})
    adjusted = {}
    for name, raw in (("D", 201), ("S", 205)):
        (diagnostic,) = _net(low, name)["diagnostics"]
        assert diagnostic["code"] == "graph_too_large"
        assert diagnostic["detail"]["raw_terminals"] == raw
        assert diagnostic["detail"]["max_terminals"] == 16
        assert "adjusted_terminals_reason" not in diagnostic["detail"]
        adjusted[name] = diagnostic["detail"]["adjusted_terminals"]
        assert _has_star_leg(path, name)
    assert adjusted == {"D": 51, "S": 52}
    rerun, path = _network_run(
        tmp_path, "rerun", layout, {"max_terminals": max(adjusted.values())}
    )
    for name in ("D", "S"):
        result = _net(rerun, name)
        assert len(result["terminals"]) == adjusted[name]
        assert all(d["code"] != "graph_too_large" for d in result["diagnostics"])
        assert result["network"]["written"] == "reduced"
        assert not _has_star_leg(path, name)


def test_one_contact_per_region_gets_the_pin_as_its_own_port(tmp_path):
    """Two regions hold four card terminals, so the ports do not outnumber
    the cards. The pin is still promoted: shared terminals are grouped, and
    a grouped net needs the pin apart from every card. Each region has one
    contact, so the written network must reproduce the solved pairs."""
    report, path = _network_run(tmp_path, "narrow", _abutting_fingers(4, (500,)))
    drain = _net(report, "D")
    assert drain["terminals"] == [
        "pin:D@1.4000,2.6500",
        "via@0.8000,0.5000",
        "via@2.0000,0.5000",
    ]
    assert drain["network"]["written"] == "reduced"
    nodes = _sd_nodes(_cards(path), "D")
    assert nodes[0] == nodes[1] != nodes[2] == nodes[3]
    node_at = dict(zip(drain["terminals"], ["D", nodes[0], nodes[2]], strict=True))
    for a, name_a in enumerate(drain["terminals"]):
        for b, name_b in enumerate(drain["terminals"][:a]):
            voltage = _dc_voltages(
                _written(path, "D"), {node_at[name_a]: 1.0}, node_at[name_b]
            )
            assert voltage(node_at[name_a]) == pytest.approx(
                drain["pair_resistance_ohm"][a][b], rel=1e-6
            )
