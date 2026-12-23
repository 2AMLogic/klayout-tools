"""`klt pex --device-only-leg` parity on a split net label (issue #9557).

One label drawn on several disconnected nets is written ``NAME``, ``NAME$1``,
``NAME$2``, ... -- ``NetlistSpiceWriter`` disambiguates when it writes, so
inside the circuit every one of them is still ``NAME``. The star, ladder and
reduced-network legs were all named after that bare label, so the second
net's ``NAME__t0`` collided with the first net's and came out ``NAME__t02``:
``_device_only_parity`` strips ``__t<digits>`` and folded the leaf onto the
*first* net, and ``device_cards_match`` read ``false`` although the two
extractions carried identical device cards. A leg is now named after the node
the deck gives its own net (``NAME$1__t0``).

Lives apart from ``tests/test_pex.py`` because that file is size-capped by the
per-file ratchet (``scripts/README.md``).
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitics import _inject_parasitics
from klayout_tools.pex import _device_only_parity, run_pex
from test_extract_resistance_network_guards import _plan_entry
from test_pex import (
    _fake_three_leg_sim,
    _write_gds,
    _write_request,
    _write_schematic_dut,
    _write_testbench,
)

_LABEL = "VGND"


def _nmos(top, layout, x0, gate, drain, source):
    """The sky130 NMOS ``tests/test_extract.py``'s
    ``_make_two_disjoint_nmos_shared_label_layout`` draws, at ``x0``."""

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    draw(65, 20, kdb.Box(x0, 0, x0 + 2000, 1000))  # diff.drawing
    draw(66, 20, kdb.Box(x0 + 800, -200, x0 + 1200, 1300))  # poly.drawing
    draw(66, 44, kdb.Box(x0 + 100, 300, x0 + 300, 700))  # licon1 (S)
    draw(67, 20, kdb.Box(x0, 200, x0 + 400, 800))  # li1 (S)
    draw(66, 44, kdb.Box(x0 + 1700, 300, x0 + 1900, 700))  # licon1 (D)
    draw(67, 20, kdb.Box(x0 + 1600, 200, x0 + 2000, 800))  # li1 (D)
    draw(66, 44, kdb.Box(x0 + 900, 1000, x0 + 1100, 1200))  # licon1 (G)
    draw(67, 20, kdb.Box(x0 + 850, 950, x0 + 1150, 1250))  # li1 (G)
    label(67, 5, source, x0 + 200, 500)
    label(67, 5, drain, x0 + 1800, 500)
    label(67, 5, gate, x0 + 1000, 1100)


def _shared_source_layout(count, label=_LABEL):
    """One sub-cell -- a single NMOS whose source carries ``label`` --
    instantiated ``count`` times side by side: the repeated labelled sub-cell
    of the issue, so every one of its three labelled nets comes out ``count``
    times, as distinct nets sharing one name."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    unit = layout.create_cell("UNIT")
    _nmos(unit, layout, 0, "G", "D", label)
    for index in range(count):
        top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(6000 * index, 0)))
    return layout


def _two_terminal_shared_label_layout(count, label=_LABEL):
    """``count`` disjoint nets all carrying ``label``, each with two device
    terminals: an NMOS drain strapped over li1 to a second NMOS's source."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    for index in range(count):
        x0 = 7000 * index
        _nmos(top, layout, x0, f"GA{index}", label, f"SA{index}")
        _nmos(top, layout, x0 + 3000, f"GB{index}", f"SB{index}", label)
        # Left drain li1 (x0+1600 .. x0+2000) to right source li1
        # (x0+3000 .. x0+3400), both y 200 .. 800; nothing else lies between.
        top.shapes(layout.layer(67, 20)).insert(kdb.Box(x0 + 1600, 450, x0 + 3400, 550))
    return layout


def _device_cards(text):
    """The element cards of a deck: no comment, continuation or directive."""
    return [line for line in text.splitlines() if line[:1] not in ("*", "+", ".", "")]


def _deck_nodes(text):
    return {node for line in _device_cards(text) for node in line.split()[1:]}


def _run_pex(tmp_path, layout, monkeypatch, **options):
    """``klt pex --device-only-leg`` on ``layout``, simulation stubbed: the
    parity is computed before any testbench runs."""
    _fake_three_leg_sim(monkeypatch)
    dut = _write_schematic_dut(tmp_path / "schematic_dut.spice")
    bench = _write_testbench(tmp_path / "testbench.spice", dut)
    request = _write_request(tmp_path / "request.json", bench)
    return run_pex(
        _write_gds(layout, tmp_path / "shared_label.gds"),
        [str(request)],
        "sky130",
        output=str(tmp_path / "extracted.spice"),
        device_only_leg=True,
        **options,
    )


def _shared_label_entries(tmp_path, labels, **options):
    """``run_extract --parasitics``'s ``parasitics.nets[]`` entries per label
    in ``labels``, the deck they were written into and the report's
    ``--safe-spice-names`` node map (empty without the flag) -- after checking
    every entry's leaves against that deck: each leaf is ``<the deck's node
    for its net>__t<i>`` and, once mapped, a node the deck's own cards carry.
    A terminal left on the net itself (the ladder's middle) reports the bare
    label, as it always has."""
    report = run_extract(
        str(tmp_path / "shared_label.gds"),
        "sky130",
        output=str(tmp_path / "report.spice"),
        parasitics=True,
        **options,
    )
    deck = (tmp_path / "report.spice").read_text()
    nodes = _deck_nodes(deck)
    renamed = (report.get("safe_spice_names") or {}).get("nets", {})
    by_label = {
        label: [e for e in report["parasitics"]["nets"] if e["net"] == label]
        for label in labels
    }
    for label, entries in by_label.items():
        assert len(entries) > 1, label
        for entry in entries:
            hub = entry["spice_name"]
            assert hub in nodes
            for terminal in entry["terminals"]:
                leg = terminal["leg_net"]
                if leg != label:
                    deck_leg = renamed.get(leg, leg)
                    assert deck_leg.startswith(hub + "__t"), (leg, hub)
                    assert deck_leg in nodes, leg
    return by_label, deck, renamed


@pytest.mark.parametrize("label", [_LABEL, "N__t0"])
@pytest.mark.parametrize("islands", [2, 3])
def test_split_label_star_leaves_match_the_device_only_leg(
    tmp_path, monkeypatch, islands, label
):
    """The reported failure: a labelled sub-cell instantiated twice (then
    three times), so every one of its nets comes out as several nets sharing
    one name, and ``device_cards_match`` must read ``true`` -- the second
    instance's legs keeping the deck's ``$1`` (``$2`` on the third). A label
    that already ends in ``__t0`` folds back the same way."""
    report = _run_pex(tmp_path, _shared_source_layout(islands, label), monkeypatch)

    assert report["device_cards_match"] is True
    assert report["device_card_count"] == islands
    deck = (tmp_path / "extracted.spice").read_text()
    device_only = (tmp_path / "extracted.device-only.spice").read_text()
    assert f"{label}$1" in deck and f"{label}__t02" not in deck

    by_label, _, _ = _shared_label_entries(tmp_path, (label, "D", "G"))
    for name, entries in by_label.items():
        assert sorted(e["spice_name"] for e in entries) == sorted(
            [name, *(f"{name}${n}" for n in range(1, islands))]
        )
        for entry in entries:
            hub = entry["spice_name"]
            assert [t["leg_net"] for t in entry["terminals"]] == [f"{hub}__t0"]
            # The device card sits on that leaf; the parasitic-free deck names
            # the node it folds back to.
            assert any(f" {hub}__t0 " in line for line in _device_cards(deck))
            assert any(f" {hub} " in line for line in _device_cards(device_only))


def test_split_label_leaf_keeps_its_report_spelling_under_safe_names(tmp_path):
    """``--safe-spice-names`` renames the deck's node (``VGND_1__t0``); the
    leaf is still reported in the label's own spelling, and the report's
    rename map leads to the deck's node, as it does for every other unsafe
    leg name."""
    _write_gds(_shared_source_layout(2), tmp_path / "shared_label.gds")
    by_label, deck, renamed = _shared_label_entries(
        tmp_path, (_LABEL,), safe_spice_names=True
    )

    second = next(e for e in by_label[_LABEL] if e["spice_name"] != _LABEL)
    (leaf,) = [t["leg_net"] for t in second["terminals"]]
    assert (second["spice_name"], leaf) == ("VGND_1", "VGND$1__t0")
    assert renamed[leaf] == "VGND_1__t0" and renamed["VGND$1"] == "VGND_1"
    assert renamed[leaf] in _deck_nodes(deck)


def test_split_label_ladder_leaves_match_the_device_only_leg(tmp_path, monkeypatch):
    """The distributed ladder mints its legs the same way, so a two-terminal
    net that shares its label is told apart on that path too."""
    options = {"critical_nets": [_LABEL], "distributed_rc": True}
    report = _run_pex(
        tmp_path, _two_terminal_shared_label_layout(2), monkeypatch, **options
    )
    assert report["device_cards_match"] is True
    assert report["device_card_count"] == 4

    by_label, deck, _ = _shared_label_entries(tmp_path, (_LABEL,), **options)
    entries = by_label[_LABEL]
    assert len(entries) == 2
    for entry in entries:
        assert entry["rc_model"] == "distributed"
        hub = entry["spice_name"]
        # The leaf keeps the deck's ``$<n>``; the middle leg is the net
        # itself and, as ever, reports the bare label.
        assert [t["leg_net"] for t in entry["terminals"]] == [f"{hub}__t0", _LABEL]
        (segment,) = entry["segments"]
        assert (segment["net_a"], segment["net_b"]) == (f"{hub}__t0", _LABEL)
        # The ladder's one segment card joins the leaf to the deck's node.
        resistors = [
            line.split()[1:3] for line in _device_cards(deck) if line[0] == "R"
        ]
        assert resistors.count([f"{hub}__t0", hub]) == 1


@SKIP_NO_NGSPICE
def test_split_label_legs_simulate_under_their_deck_names(tmp_path):
    """Real ngspice on all three legs: the ``$1``-named nodes are accepted as
    node names (only a *leading* ``$`` opens a comment), and the parasitic and
    the parasitic-free deck both run against a schematic with the same
    interface."""
    gds = _write_gds(_shared_source_layout(2), tmp_path / "shared_label.gds")
    ports = _deck_ports(_extract_deck(gds, tmp_path / "probe.spice"))
    assert {"D", "D$1"} <= set(ports)
    report = run_pex(
        gds,
        [str(_three_leg_request(tmp_path, ports))],
        "sky130",
        output=str(tmp_path / "extracted.spice"),
        device_only_leg=True,
    )

    assert report["device_cards_match"] is True
    # The stand-in schematic is resistors only, so the legs' model sets
    # differ and the passing rows are not a checked comparison (#9443).
    assert report["status"] == "not_checked"
    assert [
        (row["extracted_status"], row["device_only_status"]) for row in report["delta"]
    ] == [("pass", "pass"), ("pass", "pass")]


def _extract_deck(layout_path, output):
    run_extract(layout_path, "sky130", output=str(output))
    return output.read_text()


def _deck_ports(text):
    header = next(line for line in text.splitlines() if line.startswith(".SUBCKT"))
    return header.split()[2:]


def _three_leg_request(tmp_path, ports):
    """A testbench whose schematic DUT declares the extracted interface
    ``ports``, an ideal source on every node, so both measurements read their
    source whatever the DUT is."""
    dut = tmp_path / "schematic_dut.spice"
    dut.write_text(
        f".SUBCKT TOP {' '.join(ports)}\n"
        + "".join(f"R{i} {port} vsubs 1G\n" for i, port in enumerate(ports[:-1]))
        + ".ENDS TOP\n"
    )
    volts = {"D": 1.8, "D$1": 0.9}
    bench = tmp_path / "testbench.spice"
    bench.write_text(
        f'.include "{dut}"\n.model nfet nmos level=1\n'
        + "".join(f"V{i} {p} 0 DC {volts.get(p, 0.0)}\n" for i, p in enumerate(ports))
        + f"X1 {' '.join(ports)} TOP\n"
        "Cload vsubs 0 1f\n"
    )
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": str(bench),
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {"name": name, "spice": f".meas tran {name} FIND v({node}) AT=1u"}
                    for name, node in (("vd", "D"), ("vd1", "D$1"))
                ],
            }
        )
    )
    return request


def _repeated_label_circuit(resistor):
    """A circuit whose last net ``N`` carries three resistors at the reduced
    network's graph positions (x = 1, 5, 9 um), behind a one-terminal decoy
    net created first that already owns the label ``N``."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    netlist.add(resistor)
    ground = circuit.create_net("0")
    decoy = circuit.create_net("N")
    net = circuit.create_net("N")
    decoy.cluster_id, net.cluster_id = 11, 13
    placements = [(decoy, 1.0), (net, 1.0), (net, 5.0), (net, 9.0)]
    for index, (owner, x) in enumerate(placements):
        device = circuit.create_device(resistor, f"R{index}")
        device.connect_terminal("A", owner)
        device.connect_terminal("B", ground)
        device.trans = kdb.DCplxTrans(1.0, 0.0, False, x, 1.8)
    return netlist, circuit, decoy, net


def _deck_node_names(netlist, path):
    """Every net's node, in ``circuit.each_net()`` order, as
    ``NetlistSpiceWriter`` itself spells it."""
    written = []
    circuit = next(netlist.each_circuit())

    class _Recorder(kdb.NetlistSpiceWriterDelegate):
        def write_device(self, device):
            if not written:
                written.extend(self.net_to_string(net) for net in circuit.each_net())

    writer = kdb.NetlistSpiceWriter(_Recorder())
    writer.use_net_names = True
    netlist.write(str(path), writer, "probe")
    return written


@pytest.mark.parametrize(
    ("model", "legs"),
    [
        ("star", ["N$1__t0", "N$1__t1", "N$1__t2"]),
        ("ladder", ["N$1__t0", "N", "N$1__t2"]),
        ("reduced", ["N$1__t0", "N", "N$1__t2"]),
    ],
)
def test_every_emitter_names_a_repeated_labels_legs_after_the_deck(
    tmp_path, model, legs
):
    """Unit level, through ``_inject_parasitics``: the first ``N`` keeps
    ``N__t<i>`` while the second's legs are ``N$1__t<i>``, on the star, the
    ladder and the reduced network alike -- and each is a node the real writer
    emits."""
    resistor = kdb.DeviceClassResistor()
    resistor.name = "R"
    netlist, circuit, decoy, net = _repeated_label_circuit(resistor)
    entries = [
        {
            "net": "N",
            "net_id": n.cluster_id,
            "resistance_ohm": 6.0,
            "capacitance_ff": 3.0,
        }
        for n in (decoy, net)
    ]
    options = {}
    if model == "ladder":
        options["distributed_rc_nets"] = frozenset({"N"})
    elif model == "reduced":
        entries[1].update(_plan_entry())
        options["emit_resistance_network"] = True
    first, second = _inject_parasitics(kdb, circuit, entries, [], "0", **options)[
        "nets"
    ]

    assert [t["leg_net"] for t in first["terminals"]] == ["N__t0"]
    assert [t["leg_net"] for t in second["terminals"]] == legs

    # The names are the writer's own: every leg the report names is a node
    # the deck carries, and the deck calls the second net ``N$1``.
    tokens = _deck_node_names(netlist, tmp_path / "probe.spice")
    positions = [net.cluster_id for net in circuit.each_net()]
    assert (tokens[positions.index(11)], tokens[positions.index(13)]) == ("N", "N$1")
    assert set(legs) <= set(tokens)
    assert "N__t02" not in tokens


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["BUS", "G", "BUS", "X", "BUS"], ["BUS", "G", "BUS$1", "X", "BUS$2"]),
        # A label that already ends in ``$<n>`` takes part in the numbering.
        (["BUS", "BUS$2", "BUS", "BUS"], ["BUS", "BUS$2", "BUS$3", "BUS$4"]),
        (["BUS", "BUS$3", "BUS", "BUS"], ["BUS", "BUS$3", "BUS$1", "BUS$2"]),
        (["BUS", "BUS", "BUS$1", "BUS$1"], ["BUS", "BUS$1", "BUS$1$1", "BUS$1$2"]),
        (["BUS", "bus", "BUS"], ["BUS", "bus", "BUS$1"]),
    ],
)
def test_deck_net_names_follow_the_writer(tmp_path, names, expected):
    """``_deck_net_names`` reproduces ``NetlistSpiceWriter``'s own
    disambiguation -- ``tl::unique_name`` over each net's expanded name, in
    circuit order -- so a leg named after it folds back onto the deck's node
    even where a drawn label already carries a ``$<n>``."""
    from klayout_tools.extract_terminal_topology import _deck_net_names

    resistor = kdb.DeviceClassResistor()
    resistor.name = "R"
    netlist = kdb.Netlist()
    netlist.add(resistor)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    nets = []
    for index, name in enumerate(names):
        net = circuit.create_net(name)
        net.cluster_id = 100 + index
        nets.append(net)
    for index in range(1, len(nets)):
        device = circuit.create_device(resistor, f"R{index}")
        device.connect_terminal("A", nets[index - 1])
        device.connect_terminal("B", nets[index])

    named = [(net.cluster_id, net.expanded_name()) for net in circuit.each_net()]
    tokens = _deck_node_names(netlist, tmp_path / "probe.spice")
    assert tokens == expected
    assert _deck_net_names(named) == dict(
        zip([net_id for net_id, _ in named], tokens, strict=True)
    )


_PARASITIC = """\
.SUBCKT TOP BUS BUS$1 vsubs
M$1 BD__t0 BG__t0 BUS$1__t0 vsubs nfet L=0.4U W=1U
Rbus_t0 BUS__t0 BUS 19.2
Rbus_dup1_t0 BUS$1__t0 BUS$1 19.2
Cbus BUS vsubs 1e-16
.ENDS TOP
"""
_DEVICE_ONLY = """\
.SUBCKT TOP BUS BUS$1 vsubs
M$1 BD BG BUS$1 vsubs nfet L=0.4U W=1U
.ENDS TOP
"""


def _parity(tmp_path, parasitic, device_only):
    (tmp_path / "parasitic.spice").write_text(parasitic)
    (tmp_path / "device_only.spice").write_text(device_only)
    return _device_only_parity(
        str(tmp_path / "parasitic.spice"), str(tmp_path / "device_only.spice")
    )


def test_device_only_parity_maps_a_split_labels_leaves_back(tmp_path):
    assert _parity(tmp_path, _PARASITIC, _DEVICE_ONLY) == {
        "device_card_count": 1,
        "device_cards_match": True,
    }


def test_device_only_parity_still_rejects_the_bare_label_leaf(tmp_path):
    """The reported shape: the second net's leaf folded onto the first."""
    folded = _PARASITIC.replace("BUS$1__t0", "BUS__t02")
    assert _parity(tmp_path, folded, _DEVICE_ONLY)["device_cards_match"] is False


@pytest.mark.parametrize(
    "device_only",
    [
        _DEVICE_ONLY.replace("W=1U", "W=2U"),  # a changed device
        _DEVICE_ONLY.replace("M$1 BD BG", "M$1 BD BGX"),  # a re-wired device
        _DEVICE_ONLY.replace(".ENDS", "Rreal a b 1k\n.ENDS"),  # a real resistor
    ],
)
def test_device_only_parity_still_flags_a_real_divergence(tmp_path, device_only):
    assert _parity(tmp_path, _PARASITIC, device_only)["device_cards_match"] is False
