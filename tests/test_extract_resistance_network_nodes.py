"""Card terminals 0 ohm apart and isolated gate faces in ``klt pex
--resistance-network`` (issue #10576).

Adjacent GF180 fingers share a diffusion stripe, so two card terminals of one
net can be a single electrical node. A gate's poly past the channel can be a
conductor of its own, holding nothing but the gate's second face. Neither
keeps a solved net on the legacy star. The checks read the device nodes from
the written SPICE and solve the written resistors.
"""

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_network_mapping import TerminalMapping
from klayout_tools.extract_resistance_network import reduced_network_plan
from klayout_tools.extract_terminal_topology import _node_holders
from klayout_tools.pex import run_pex
from test_extract_resistance_graph_gate_terminals import _gate_bus
from test_extract_resistance_network import _nodal_pair_resistances, _run_pex_trunk
from test_extract_resistance_network_fingers import _cards, _parallel_fingers

FINGERS = 4
PITCH = 860


def _new_layout(name):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell(name)

    def rect(layer, *bounds):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(*bounds))

    def contact(cx, cy):
        rect(33, cx - 110, cy - 110, cx + 110, cy + 110)

    return layout, rect, contact


def _finger_row(drain_label=False):
    """Four parallel fingers on one active bar, S/D stripes alternating
    between a lower and an upper Metal1 bus. Both inner drain-bus stripes and
    the middle source-bus stripe are shared by two fingers."""
    layout, rect, contact = _new_layout("FINGERS")
    rect(22, 0, 820, 3860, 1820)  # active
    rect(32, -250, 570, 4110, 2070)  # N+ implant
    for i in range(FINGERS):
        rect(30, 500 + PITCH * i, 570, 780 + PITCH * i, 3460)  # gate finger
    rect(30, 500, 3040, 3360, 3460)  # common gate
    contact(1930, 3250)
    rect(34, 1720, 3040, 2140, 3460)
    for i in range(FINGERS + 1):
        x = 210 + PITCH * i
        contact(x, 1320)
        rect(34, x - 210, *((1110, x + 210, 2640) if i % 2 else (0, x + 210, 1530)))
    rect(34, 0, 0, 3860, 300)  # source bus
    rect(34, 860, 2340, 3000, 2640)  # drain bus
    if drain_label:
        layout.top_cell().shapes(layout.layer(34, 10)).insert(kdb.Text("D", 1930, 2490))
    return layout


def _gate_driven_by_two_drains():
    """One gate and the drains of two other devices on a Metal1 bus."""
    layout, rect, contact = _new_layout("DRIVEN_GATE")
    for x in (0, 4000, 8000):
        rect(22, x, 0, x + 1400, 1000)  # active
        rect(32, x - 200, -200, x + 1600, 1200)  # N+ implant
        rect(30, x + 560, -300, x + 840, 1700)  # Poly2 gate
        rect(30, x + 400, 1350, x + 1000, 1950)  # gate contact pad
        for cx, cy in ((x + 240, 500), (x + 1160, 500), (x + 700, 1650)):
            contact(cx, cy)
            rect(34, cx - 210, cy - 210, cx + 210, cy + 210)
    rect(34, 490, 1440, 910, 2700)  # gate riser of the first device
    for x in (4000, 8000):
        rect(34, x + 950, 290, x + 1370, 2700)  # drain risers
    rect(34, 490, 2400, 9370, 2700)  # bus
    return layout


def _pex(tmp_path, layout, name, *, network=True):
    gds, spice = tmp_path / f"{name}.gds", tmp_path / f"{name}.spice"
    layout.write(str(gds))
    report = run_pex(
        str(gds),
        [],
        "gf180mcu",
        output=str(spice),
        artifacts_dir=str(tmp_path / f"{name}_art"),
        extract_only=True,
        resistance_graph=network,
        resistance_network=network,
    )
    text = spice.read_text().replace("\n+", "")  # join continued cards
    cards = [line.split() for line in text.splitlines() if line.strip()]
    return report["extraction"], cards


def _graph_nets(extraction):
    return {net["net"]: net for net in extraction["resistance_graph"]["nets"]}


def _instance(kind, net):
    """The instance-name stem of a net's emitted cards (``\\$1`` -> ``R_1``)."""
    return kind + net.replace("\\$", "_")


def _node_of(card, net):
    """The one S/D node of a MOS card that belongs to ``net``."""
    (node,) = [n for n in (card[1], card[3]) if n == net or n.startswith(f"{net}__t")]
    return node


def _solved(cards, net, nodes):
    """Pair resistances of the written ``net`` resistors, keyed by node."""
    order = sorted(set(nodes))
    resistors = [c for c in cards if c[0].startswith(f"{_instance('R', net)}_g")]
    assert {n for c in resistors for n in c[1:3]} == set(order)
    dc = _nodal_pair_resistances(
        [(order.index(a), order.index(b), 1 / float(r)) for _, a, b, r in resistors],
        len(order),
    )
    return len(resistors), lambda a, b: dc[order.index(a)][order.index(b)]


def _assert_pairs(solve, graph, node_at):
    """The written network reproduces each solved pair between ``node_at``'s
    ports, and a pair 0 ohm apart is one SPICE node."""
    ports, pairs = graph["terminals"], graph["pair_resistance_ohm"]
    for a, node_a in node_at.items():
        for b, node_b in node_at.items():
            expected = pairs[ports.index(a)][ports.index(b)]
            assert (node_a == node_b) == (expected == 0.0), (a, b)
            assert solve(node_a, node_b) == pytest.approx(expected, rel=1e-6)


@pytest.mark.parametrize("drain_label", [False, True], ids=["internal", "labelled"])
def test_fingers_on_a_shared_stripe_share_a_written_node(tmp_path, drain_label):
    layout = _finger_row(drain_label)
    plain, plain_cards = _pex(tmp_path, layout, "plain", network=False)
    extraction, cards = _pex(tmp_path, layout, "network")
    mos = [c for c in cards if c[0].startswith("M$")]
    plain_mos = [c for c in plain_cards if c[0].startswith("M$")]
    assert len(mos) == FINGERS
    assert [c[4:] for c in mos] == [c[4:] for c in plain_mos]
    integrity = {n["net"]: n for n in extraction["parasitic_integrity"]["nets"]}
    node_counts = []
    for name, graph in _graph_nets(extraction).items():
        faces = {}  # finger index -> its S/D face on this net
        for port in graph["terminals"]:
            x = float(port.split("@")[1].split(",")[0]) * 1000
            if port.startswith("device@") and port.endswith(",1.3200"):
                faces[int((x - 500) // PITCH)] = port
        if not faces:
            continue  # the common gate
        assert sorted(faces) == list(range(FINGERS))
        assert any(
            a != b and graph["pair_resistance_ohm"][i][j] == 0.0
            for i, a in enumerate(graph["terminals"])
            for j, b in enumerate(graph["terminals"])
        )
        node_at = {port: _node_of(mos[i], name) for i, port in faces.items()}
        nodes = set(node_at.values())
        assert name in nodes  # the net itself stays connected
        node_counts.append(len(nodes))
        count, solve = _solved(cards, name, nodes)
        assert graph["network"] == {
            "written": "reduced",
            "resistor_count": count,
            "fallback_reason": None,
        }
        _assert_pairs(solve, graph, node_at)
        # One capacitor per node, together the net's own ground capacitance.
        caps = [c for c in cards if c[0].startswith(f"{_instance('C', name)}_n")]
        assert sorted(c[1] for c in caps) == sorted(nodes)
        (whole,) = [c for c in plain_cards if c[0] == _instance("C", name)]
        assert [float(c[3]) for c in caps] == pytest.approx(
            [float(whole[3]) / len(nodes)] * len(nodes), rel=1e-6, abs=0
        )
        assert integrity[name]["integrity"]["open"]["status"] == "pass"
    # Two shared stripes on the drain bus, one of three on the source bus.
    assert sorted(node_counts) == [2, 3]


def test_pin_on_a_source_contact_leaves_the_card_on_the_net(tmp_path):
    """The label sits on one of the card's own contacts, so the pin and the
    card are one node: no resistor, and the whole capacitance on the net."""
    layout = _parallel_fingers()
    shapes = layout.top_cell().shapes
    bus = kdb.Box(100, -1050, 4400, -750)
    next(s for s in shapes(layout.layer(67, 20)).each() if s.box == bus).delete()
    labels = shapes(layout.layer(67, 5))
    next(s for s in labels.each() if s.text.string == "S").delete()
    labels.insert(kdb.Text("S", 250, 250))
    report, path = _run_pex_trunk(
        tmp_path, "on_contact", layout, resistance_graph=True, resistance_network=True
    )
    graph = _graph_nets(report["extraction"])["S"]
    pin, near, _far = graph["terminals"]
    assert (pin, near) == ("pin:S@0.2500,0.2500", "via@0.2500,0.2500")
    assert graph["pair_resistance_ohm"][0][1] == 0.0
    assert graph["network"] == {
        "written": "reduced",
        "resistor_count": 0,
        "fallback_reason": None,
    }
    cards = _cards(path)
    assert next(c[3] for c in cards if c[0] == "M$1") == "S"
    assert not [c for c in cards if c[0].startswith("RS_")]
    (cap,) = [c for c in cards if c[0].startswith("CS_n")]
    assert cap[1] == "S"


def test_isolated_gate_face_leaves_three_card_terminals_reduced(tmp_path):
    layout = _gate_driven_by_two_drains()
    extraction, cards = _pex(tmp_path, layout, "driven")
    ((name, graph),) = [
        (name, graph)
        for name, graph in _graph_nets(extraction).items()
        if len(graph["terminals"]) == 4
    ]
    isolated, connected = "device@0.7000,0.0000", "device@0.7000,1.0000"
    drains = ["device@4.8400,0.5000", "device@8.8400,0.5000"]
    assert graph["terminals"] == [isolated, connected, *drains]
    # The report keeps the raw matrix and says which face is on its own.
    assert graph["pair_resistance_ohm"][0] == [0.0, None, None, None]
    (diagnostic,) = graph["diagnostics"]
    assert diagnostic["code"] == "terminals_disconnected"
    assert [isolated] in diagnostic["detail"]["groups"]
    mos = {c[0]: c for c in cards if c[0].startswith("M$")}
    node_at = {
        connected: mos["M$1"][2],
        **{
            port: _node_of(mos[m], name)
            for m, port in zip(("M$2", "M$3"), drains, strict=True)
        },
    }
    assert len(set(node_at.values())) == 3
    count, solve = _solved(cards, name, node_at.values())
    assert graph["network"] == {
        "written": "reduced",
        "resistor_count": count,
        "fallback_reason": None,
    }
    _assert_pairs(solve, graph, node_at)


def test_isolated_gate_face_keeps_the_gate_to_pin_resistor(tmp_path):
    """The isolated face sorts before the connected one, so it must not
    become the gate's representative."""
    layout = _gate_bus(gate_offsets=(0,))
    extraction, cards = _pex(tmp_path, layout, "gate_pin")
    graph = _graph_nets(extraction)["G"]
    isolated, connected, pin = graph["terminals"]
    assert (isolated, connected) == ("device@0.7000,0.0000", "device@0.7000,1.0000")
    assert pin == "pin:G@0.7000,1.6500"
    assert graph["pair_resistance_ohm"][0] == [0.0, None, None]
    assert [d["code"] for d in graph["diagnostics"]] == ["terminals_disconnected"]
    assert graph["network"] == {
        "written": "reduced",
        "resistor_count": 1,
        "fallback_reason": None,
    }
    gate = next(c[2] for c in cards if c[0] == "M$1")
    (resistor,) = [c for c in cards if c[0].startswith("RG_g")]
    assert gate != "G" and set(resistor[1:3]) == {gate, "G"}
    assert float(resistor[3]) == pytest.approx(
        graph["pair_resistance_ohm"][1][2], rel=1e-6
    )

    report = run_extract(
        str(tmp_path / "gate_pin.gds"),
        "gf180mcu",
        output=str(tmp_path / "report.spice"),
        parasitics=True,
        resistance_graph=True,
        emit_resistance_network=True,
    )
    net = next(n for n in report["parasitics"]["nets"] if n["net"] == "G")
    (leg,) = net["terminals"]
    assert (leg["leg_net"], leg["graph_terminal"]) == (gate, connected)
    assert leg["graph_terminals"] == [isolated, connected]


# -- the per-net plan on hand-written matrices ------------------------------


def _ref(card, x):
    disp = SimpleNamespace(x=x, y=0.0)
    device = SimpleNamespace(id=lambda: card, trans=SimpleNamespace(disp=disp))
    return SimpleNamespace(device=lambda: device, terminal_id=lambda: 1)


def _plan(terminals, pairs, owners, cards):
    """The plan for ``cards`` one-terminal devices; ``owners`` is each port's
    card, ``None`` for a pin or an unowned port."""
    entry = {
        "resistance_graph": {
            "status": "ok",
            "resistance_source": "legacy",
            "resistance_source_reason": "terminal_count_not_two",
            "terminals": terminals,
            "pair_resistance_ohm": pairs,
            "legacy_resistance_ohm": 1.0,
        },
        "_device_port_owners": [
            (card, 1, port)
            for card, port in zip(owners, terminals, strict=True)
            if card is not None
        ],
        "_network_external_pins": sum(t.startswith("pin:") for t in terminals),
    }
    network, mapping = reduced_network_plan(
        entry,
        [_ref(card, float(card)) for card in range(cards)],
        emit_resistance_network=True,
        variant_dropped_r=False,
        variant_dropped_c=False,
        emit_selected_resistance=False,
    )
    return network, mapping, entry["resistance_graph"]["network"]


def _by_group(groups, resistance=1.0):
    """A pair matrix of ``resistance`` within each group and null across."""
    size = sum(map(len, groups))
    group_of = {port: k for k, group in enumerate(groups) for port in group}
    return [
        [
            0.0 if i == j else resistance if group_of[i] == group_of[j] else None
            for j in range(size)
        ]
        for i in range(size)
    ]


FACES = [f"device@{x}.0,0.0" for x in range(5)]


@pytest.mark.parametrize(
    ("terminals", "groups", "owners", "cards"),
    [
        pytest.param(FACES[:3], [(0, 1), (2,)], (0, 1, 2), 3, id="whole_card"),
        pytest.param(
            FACES, [(0, 1, 2), (3, 4)], (0, 1, 2, 0, 1), 3, id="faces_of_two_cards"
        ),
        pytest.param(
            FACES, [(0, 1, 2), (3, 4)], (0, 1, 2, 0, 0), 3, id="two_faces_of_one_card"
        ),
        pytest.param(
            [*FACES[:3], "via@3.0,0.0"],
            [(0, 1, 2), (3,)],
            (0, 1, 2, 0),
            3,
            id="owned_contact",
        ),
        pytest.param(
            [*FACES[:3], "via@3.0,0.0"],
            [(0, 1, 2), (3,)],
            (0, 1, 2, None),
            3,
            id="unowned_landing",
        ),
        pytest.param(
            [*FACES[:3], "pin:N@3.0,0.0"],
            [(0, 1, 2), (3,)],
            (0, 1, 2, None),
            3,
            id="pin",
        ),
        pytest.param(FACES[:3], [(0,), (1,), (2,)], (0, 0, 1), 2, id="nothing_joined"),
    ],
)
def test_other_disconnected_groups_keep_the_legacy_star(
    terminals, groups, owners, cards
):
    network, _, written = _plan(terminals, _by_group(groups), owners, cards)
    assert network is None
    assert written == {
        "written": "legacy",
        "resistor_count": None,
        "fallback_reason": "pair_resistance_unavailable",
    }


def test_every_isolated_face_of_a_connected_card_is_left_out():
    pairs = _by_group([(1, 3, 4), (0,), (2,)], resistance=2.0)
    network, mapping, written = _plan(FACES, pairs, (0, 0, 1, 1, 2), 3)
    assert written["written"] == "reduced"
    assert mapping.isolated_faces == (0, 2)
    assert mapping.graph_indices == (1, 3, 4)
    assert mapping.device_groups == ((0, 1), (2, 3), (4,))
    assert {(r.terminal_a, r.terminal_b) for r in network.resistors} == {
        (1, 3),
        (1, 4),
        (3, 4),
    }


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf")])
def test_invalid_pair_beside_an_isolated_face_is_refused(bad):
    pairs = _by_group([(1, 2, 3), (0,)])
    pairs[2][3] = pairs[3][2] = bad
    network, _, written = _plan(FACES[:4], pairs, (0, 0, 1, 2), 3)
    assert network is None
    assert written["fallback_reason"] == "pair_resistance_unavailable"


def test_coincident_ports_join_their_cards_through_owned_faces():
    """Card 0 owns ports 0 and 1, card 1 owns 2 and 3, and ports 1 and 2 are
    the same point: both cards are one node, and shorting 0-1-3 leaves port 4
    at the end of 1 ohm in parallel with 1 + 1 and 1 + 3 ohm."""
    # A path 0 -1- 1 -3- 3 with port 4 one ohm from each of 0, 1 and 3.
    edges = [(0, 1, 1.0), (1, 3, 1 / 3), (0, 4, 1.0), (1, 4, 1.0), (3, 4, 1.0)]
    raw = _nodal_pair_resistances(
        [(a - (a > 2), b - (b > 2), g) for a, b, g in edges], 4
    )
    node = (0, 1, 1, 2, 3)  # port -> node of the drawn network
    pairs = [[raw[a][b] for b in node] for a in node]
    network, mapping, written = _plan(FACES, pairs, (0, 0, 1, 1, 2), 3)
    assert written["written"] == "reduced"
    assert network.coincident == ((0, 2),)
    (resistor,) = network.resistors
    assert (resistor.terminal_a, resistor.terminal_b) == (0, 4)
    assert resistor.resistance_ohm == pytest.approx(1 / 3)
    assert mapping.graph_indices == (0, 2, 4)


def test_card_terminal_on_the_pin_node_joins_it():
    terminals = [*FACES[:2], "pin:N@2.0,0.0"]
    pairs = [[0.0, 5.0, 0.0], [5.0, 0.0, 5.0], [0.0, 5.0, 0.0]]
    network, _, written = _plan(terminals, pairs, (0, 1, None), 2)
    assert written["resistor_count"] == 1
    assert network.coincident == ((0, 2),)


def test_net_that_is_one_node_needs_no_resistor():
    network, _, written = _plan(FACES[:3], [[0.0] * 3] * 3, (0, 1, 2), 3)
    assert written == {
        "written": "reduced",
        "resistor_count": 0,
        "fallback_reason": None,
    }
    assert network.coincident == ((0, 1, 2),)


@pytest.mark.parametrize(
    "pairs",
    [
        # 0 ohm apart, yet at different resistances to the third terminal.
        [[0.0, 0.0, 5.0], [0.0, 0.0, 6.0], [5.0, 6.0, 0.0]],
        # 0-1 and 1-2 coincide while 0 and 2 do not.
        [[0.0, 0.0, 5.0], [0.0, 0.0, 0.0], [5.0, 0.0, 0.0]],
        # No zero pair: 9 ohm end to end breaks the triangle inequality.
        [[0.0, 1.0, 9.0], [1.0, 0.0, 1.0], [9.0, 1.0, 0.0]],
    ],
    ids=["disagreeing_rows", "intransitive", "not_a_resistance_matrix"],
)
def test_matrix_singular_for_another_reason_is_refused(pairs):
    network, _, written = _plan(FACES[:3], pairs, (0, 1, 2), 3)
    assert network is None
    assert written["fallback_reason"] == "singular_system"


def test_a_pin_holds_the_node_it_shares_with_a_device_leg():
    # Device legs on ports 0 and 1, then two pins (#10720): port 3 is 0 ohm
    # from port 1.
    mapping = TerminalMapping(((0,), (1,)), 2, (3,), ("AIN", "PAD"))
    graph_of_leg, holders = _node_holders(mapping, ((1, 3),), hub_index=2)
    # The second pin, not the device leg: its net would connect to nothing.
    assert holders[graph_of_leg[1]] == holders[graph_of_leg[3]] == 3
