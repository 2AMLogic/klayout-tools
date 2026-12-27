"""The lumped SPEF writes no dangling star-leg ``*RES`` (issue #11265).

The default (lumped) parasitic model used to give every device terminal a
``*RES`` card from the net's node to an internal ``<net>:<N>`` node that
nothing else in the block referenced, so the file read as a wire-resistance
model while no current crossed those cards. The terminal legs are no longer
written; the zero-ohm pin legs, the ``*CAP`` cards and the ``*D_NET`` totals
stay; and the no-device-terminal Gamma-shunt resistor -- the one lumped
``*RES`` that carries resistance, sitting between the pins and the
capacitance -- is kept.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_spef import _spef_name, _write_spef
from test_extract import _make_two_disjoint_nmos_shared_label_layout, _write_gds

_CORPUS_INV = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"


def _block(text: str, net: str, *, occurrence: int = 0):
    """One ``*D_NET`` block as ``(total_ff, conn, caps, resistors)``, each
    card split into fields."""
    lines = text.split(f"*D_NET {_spef_name(net)} ")[occurrence + 1].split("*END", 1)[0]
    total, _, body = lines.partition("\n")
    cards = {"*CONN": [], "*CAP": [], "*RES": []}
    section = None
    for line in body.splitlines():
        if line in cards:
            section = line
        elif line.strip():
            cards[section].append(line.split())
    return float(total), cards["*CONN"], cards["*CAP"], cards["*RES"]


def _assert_joined(net_node: str, conn, caps, resistors) -> None:
    """No ``*RES`` ends at a node nothing else in the block references (a
    ``*CONN``-declared pin, the net's own primary ``net_node`` and a ``*CAP``
    node all count as referenced), and the net's own ``*CAP`` nodes are each
    reachable from every ``*I`` pin through ``*RES`` cards."""
    pins = {fields[1] for fields in conn if fields[0] == "*I"}
    own_cap_nodes = {cap[1] for cap in caps}
    neighbors = defaultdict(list)
    for _, a, b, _ in resistors:
        neighbors[a].append(b)
        neighbors[b].append(a)
    for node, adjacent in neighbors.items():
        assert len(adjacent) > 1 or node in own_cap_nodes | pins | {net_node}, node
    if not pins:
        return
    pending = [min(pins)]
    reached = set(pending)
    while pending:
        for node in neighbors.get(pending.pop(), ()):
            if node not in reached:
                reached.add(node)
                pending.append(node)
    missing = (pins | own_cap_nodes) - reached
    assert not missing, f"unreachable from {min(pins)}: {sorted(missing)}"


def _write(tmp_path, nets, *, port_names=(), net_instance_pins=None) -> str:
    path = tmp_path / "out.spef"
    _write_spef(
        str(path),
        design_name="top",
        klt_version=None,
        parasitics_report={"nets": nets},
        port_names=list(port_names),
        net_instance_pins=net_instance_pins,
    )
    return path.read_text()


def _lumped(net, *, hub_net=None, legs, capacitance_ff=3.0, resistance_ohm=5.0):
    return {
        "net": net,
        "hub_net": net if hub_net is None else hub_net,
        "capacitance_ff": capacitance_ff,
        "resistance_ohm": resistance_ohm,
        "terminals": [{"leg_net": leg, "resistance_ohm": ohms} for leg, ohms in legs],
        "coupled": [],
    }


def test_connectivity_check_rejects_an_isolated_instance_pin():
    conn = [["*I", "u1:A", "B"], ["*I", "u2:B", "B"]]
    caps = [["1", "a:1", "3.000000"]]
    resistors = [["1", "a:1", "u1:A", "0.000000"]]
    with pytest.raises(AssertionError, match="unreachable from u1:A: .*u2:B"):
        _assert_joined("a:1", conn, caps, resistors)


@pytest.mark.parametrize("hub_net", ["a", "a__deck"])
@pytest.mark.parametrize("leg_ohms", [5.0, 0.0])
def test_terminals_join_pins_and_capacitance_on_one_node(tmp_path, hub_net, leg_ohms):
    """A lumped net with device terminals writes its capacitance on the node
    the ``*I`` legs join and no card to an unreferenced node -- the ``0.0``
    legs are what ``drop-r`` reports. A ``hub_net`` that differs from ``net``
    (a label drawn on several nets, renamed by the deck) plans the same
    node: the hub is still the net's own object."""
    text = _write(
        tmp_path,
        [
            _lumped(
                "a", hub_net=hub_net, legs=[("a__t0", leg_ohms), ("a__t1", leg_ohms)]
            )
        ],
        net_instance_pins={"a": (("u1", "A"), ("u2", "B"))},
    )
    total, conn, caps, resistors = _block(text, "a")
    assert total == 3.0
    assert conn == [["*I", "u1:A", "B"], ["*I", "u2:B", "B"]]
    assert caps == [["1", "a:1", "3.000000"]]
    assert resistors == [
        ["1", "a:1", "u1:A", "0.000000"],
        ["2", "a:1", "u2:B", "0.000000"],
    ]
    _assert_joined("a:1", conn, caps, resistors)


def test_drop_r_terminal_legs_are_not_written(tmp_path):
    """``drop-r`` leaves every terminal on the hub with a 0 ohm leg; those
    cards were stubs too."""
    text = _write(
        tmp_path,
        [_lumped("d", legs=[("d", 0.0), ("d", 0.0)], resistance_ohm=0.0)],
        net_instance_pins={"d": (("u1", "A"),)},
    )
    assert _block(text, "d") == (
        3.0,
        [["*I", "u1:A", "B"]],
        [["1", "d:1", "3.000000"]],
        [["1", "d:1", "u1:A", "0.000000"]],
    )


def test_terminals_without_pins_leave_no_res_section(tmp_path):
    """Without DEF connections there is nothing to wire in, so the block is
    the one ``*CAP`` card."""
    text = _write(tmp_path, [_lumped("a", legs=[("a__t0", 5.0)])])
    assert text.split("*D_NET", 1)[1] == " a 3.000000\n*CAP\n1 a:1 3.000000\n*END\n\n"


def test_terminals_on_a_port_keep_the_bare_name_node(tmp_path):
    """A unique port's primary node stays its own bare name, with or without
    a differing ``hub_net``."""
    nets = [
        _lumped("p", legs=[("p__t0", 5.0)]),
        _lumped("q", hub_net="q__deck", legs=[("q__t0", 5.0)]),
    ]
    text = _write(tmp_path, nets, port_names=["p", "q"])
    for net in ("p", "q"):
        total, conn, caps, resistors = _block(text, net)
        assert total == 3.0
        assert conn == [["*P", net, "B"]]
        assert caps == [["1", net, "3.000000"]]
        assert resistors == []


def test_coupling_stays_on_the_joined_node_when_hub_net_differs(tmp_path):
    """Self and coupling ``*CAP`` both attach to the node the pins join; the
    partner is referenced by its own primary node, and the pair's card is
    written once, in the first block."""
    c = _lumped("c", hub_net="c__deck", legs=[("c__t0", 5.0)], capacitance_ff=4.0)
    c["coupled"] = [{"net": "e", "capacitance_ff": 0.25}]
    text = _write(
        tmp_path,
        [c, _lumped("e", legs=[("e__t0", 1.0)], capacitance_ff=1.0)],
        net_instance_pins={"c": (("u1", "A"),), "e": (("u2", "B"),)},
    )
    total, conn, caps, resistors = _block(text, "c")
    assert total == 4.25
    assert caps == [["1", "c:1", "4.000000"], ["2", "c:1", "e:1", "0.250000"]]
    assert resistors == [["1", "c:1", "u1:A", "0.000000"]]
    _assert_joined("c:1", conn, caps, resistors)
    total, conn, caps, resistors = _block(text, "e")
    assert total == 1.0
    assert caps == [["1", "e:1", "1.000000"]]
    assert resistors == [["1", "e:1", "u2:B", "0.000000"]]
    _assert_joined("e:1", conn, caps, resistors)


@pytest.mark.parametrize("finished_report", [False, True], ids=["extract", "report"])
def test_coupling_between_same_labelled_terminal_islands(tmp_path, finished_report):
    layout = _make_two_disjoint_nmos_shared_label_layout()
    top = layout.top_cell()
    # met1 overlaps the first VGND island and contacts the second through mcon.
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 200, 6400, 800))
    top.shapes(layout.layer(67, 44)).insert(kdb.Box(6100, 300, 6300, 700))
    gds = _write_gds(layout, tmp_path / "islands.gds")
    spef = tmp_path / "during-extract.spef"
    report = run_extract(gds, "sky130", parasitics=True, spef_output=str(spef))
    nets = report["parasitics"]["nets"]
    first, second = [entry for entry in nets if entry["net"] == "VGND"]
    assert first["net_id"] != second["net_id"]
    assert first["terminals"] and second["terminals"]
    assert {first["hub_net"], second["hub_net"]} == {"VGND", "VGND$1"}
    (coupled,) = first["coupled"]
    assert coupled["net_id"] == second["net_id"]

    # Extraction writes SPEF before deck spelling is resolved in the report.
    text = _write(tmp_path, nets) if finished_report else spef.read_text()
    first_total, _, first_caps, first_res = _block(text, "VGND")
    second_total, _, second_caps, second_res = _block(text, "VGND", occurrence=1)
    first_ground, coupling = first_caps
    (second_ground,) = second_caps
    assert first_ground[1] != second_ground[1]
    assert coupling[1:3] == [first_ground[1], second_ground[1]]
    assert float(coupling[3]) == pytest.approx(coupled["capacitance_ff"], abs=1e-6)
    assert first_total == pytest.approx(
        first["capacitance_ff"] + coupled["capacitance_ff"], abs=1e-6
    )
    assert second_total == pytest.approx(second["capacitance_ff"], abs=1e-6)
    assert not first_res and not second_res


@pytest.mark.parametrize("other_model", ["gamma-shunt", "distributed"])
def test_lumped_island_avoids_its_neighbours_node_numbers(tmp_path, other_model):
    if other_model == "gamma-shunt":
        other = _lumped("a", hub_net="a__hub", legs=[])
        other_hub = "a:2"
    else:
        other = {
            "net": "a",
            "hub_net": "a",
            "rc_model": "distributed",
            "capacitance_ff": 3.0,
            "terminals": [
                {"leg_net": "a", "capacitance_ff": 1.0},
                {"leg_net": "a__t1", "capacitance_ff": 2.0},
            ],
            "segments": [{"net_a": "a", "net_b": "a__t1", "resistance_ohm": 2.0}],
        }
        other_hub = "a:1"
    other["net_id"] = 7
    island = _lumped("a", legs=[("a__t0", 5.0)])
    island["net_id"] = 5
    island["coupled"] = [{"net": "a", "net_id": 7, "capacitance_ff": 0.25}]

    baseline = _block(_write(tmp_path, [other]), "a")
    text = _write(tmp_path, [island, other])
    assert _block(text, "a", occurrence=1) == baseline
    _, _, other_caps, other_res = baseline
    _, _, (ground, coupling), _ = _block(text, "a")
    assert ground[1] not in {cap[1] for cap in other_caps}
    assert all(ground[1] not in res[1:3] for res in other_res)
    assert coupling[1:] == [ground[1], other_hub, "0.250000"]


@pytest.mark.parametrize("port", [False, True])
def test_gamma_shunt_block_is_unchanged(tmp_path, port):
    """The no-device-terminal Gamma-shunt keeps its ``*RES``: it sits between
    the pins' node and the capacitance, so it is in the path."""
    entry = _lumped(
        "b", hub_net="b__hub", legs=[], capacitance_ff=2.0, resistance_ohm=7.0
    )
    text = _write(tmp_path, [entry], port_names=["b"] if port else [])
    total, conn, caps, resistors = _block(text, "b")
    net_node = "b" if port else "b:1"
    assert total == 2.0
    assert conn == ([["*P", "b", "B"]] if port else [])
    assert caps == [["1", "b:2", "2.000000"]]
    assert resistors == [["1", net_node, "b:2", "7.000000"]]
    _assert_joined(net_node, conn, caps, resistors)


def test_gamma_shunt_pins_hang_off_the_resistor_not_the_capacitance(tmp_path):
    text = _write(
        tmp_path,
        [_lumped("b", hub_net="b__hub", legs=[], resistance_ohm=7.0)],
        net_instance_pins={"b": (("u1", "A"), ("u2", "B"))},
    )
    total, conn, caps, resistors = _block(text, "b")
    assert caps == [["1", "b:2", "3.000000"]]
    assert resistors == [
        ["1", "b:1", "b:2", "7.000000"],
        ["2", "b:1", "u1:A", "0.000000"],
        ["3", "b:1", "u2:B", "0.000000"],
    ]
    _assert_joined("b:1", conn, caps, resistors)


def test_extracted_spef_has_no_stub_and_leaves_report_and_netlist_alone(tmp_path):
    """End to end on a real layout: every ``*D_NET`` total and ``*CAP`` value
    is the report's own, no ``*RES`` ends at an unreferenced node, and the
    SPICE netlist and ``parasitics`` block are what a run without ``--spef``
    writes."""
    plain_spice = tmp_path / "plain.spice"
    plain = run_extract(
        str(_CORPUS_INV), "sky130", parasitics=True, output=str(plain_spice)
    )
    netlist = tmp_path / "inv.spice"
    spef_path = tmp_path / "inv.spef"
    report = run_extract(
        str(_CORPUS_INV),
        "sky130",
        parasitics=True,
        output=str(netlist),
        spef_output=str(spef_path),
    )
    assert netlist.read_bytes() == plain_spice.read_bytes()
    assert report["parasitics"] == plain["parasitics"]

    text = spef_path.read_text()
    parasitics = report["parasitics"]
    ports = {net["name"] for net in report["nets"] if net["pin"]}
    entries = parasitics["nets"]
    assert any(entry["terminals"] for entry in entries)
    assert sum(_block(text, entry["net"])[0] for entry in entries) == pytest.approx(
        parasitics["total_capacitance_ff"]
        + parasitics["total_coupling_capacitance_ff"],
        abs=1e-5,
    )
    for entry in entries:
        assert entry["rc_model"] == "lumped"
        _, conn, caps, resistors = _block(text, entry["net"])
        net_node = entry["net"] if entry["net"] in ports else f"{entry['net']}:1"
        ground = [cap for cap in caps if len(cap) == 3]
        assert [float(cap[2]) for cap in ground] == [
            pytest.approx(entry["capacitance_ff"], abs=1e-6)
        ]
        assert {cap[1] for cap in ground} == {net_node}
        _assert_joined(net_node, conn, caps, resistors)
        if entry["terminals"]:
            assert resistors == []
