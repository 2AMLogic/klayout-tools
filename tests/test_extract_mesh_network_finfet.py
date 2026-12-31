"""Large ASAP7 nets keep the mesh in network mode, without split-label support."""

import json
from collections import defaultdict

import klayout.db as kdb
import pytest

from klayout_tools import _time_budget, extract_resistance_graph
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract_finfet import _extract_with_parasitics
from klayout_tools.extract_finfet_owners import (
    finfet_contact_owners,
    merge_terminal_points,
    record_terminal_points,
    terminal_points,
)
from test_asap7_finfet import (
    ACTIVE,
    GATE_PIN,
    LISD,
    M1,
    M1_PIN,
    NSEL,
    SDT,
    V0,
    WELL,
    WELL_PIN,
    _draw_device,
)
from test_extract_mesh_network import _mesh_flags
from test_extract_pin_split import _label
from test_extract_resistance_graph_admission import _net
from test_extract_resistance_network_fingers import _cards


def _flat_finfets(count):
    """``count`` single-finger ASAP7 devices in one flat cell, their drain and
    source M1 pads joined into continuous rails, labelled only on the first."""
    cell = _draw_device(fins=2)
    layer_shapes = [
        (cell.get_info(index), list(cell.top_cell().shapes(index).each()))
        for index in cell.layer_indexes()
    ]
    layout = kdb.Layout()
    layout.dbu = cell.dbu
    top = layout.create_cell("TOP")
    pitch = 1200
    for info, shapes in layer_shapes:
        target = top.shapes(layout.layer(info))
        for shape in shapes:
            if shape.is_box():
                for i in range(count):
                    target.insert(shape.box.moved(i * pitch, 0))
            else:
                target.insert(shape.text)
    metal = top.shapes(layout.layer(*M1))
    span = (count - 1) * pitch
    metal.insert(kdb.Box(170, -160, 262 + span, -90))  # source pads
    metal.insert(kdb.Box(168, 654, 480 + span, 724))  # drain bars
    return layout


def _run_pex(tmp_path, capsys, layout):
    gds = tmp_path / "finfet.gds"
    layout.write(str(gds))
    argv = ["pex", str(gds), "--deck", "asap7", "--extract-only"]
    argv += ["--resistance-graph", "--resistance-graph-r-cut", "0", *_mesh_flags(256)]
    argv += ["-o", str(tmp_path / "pex.spice"), "--outdir", str(tmp_path / "art")]
    assert main([*argv, "--format", "json"]) == 4  # extract-only checks nothing
    report = json.loads(capsys.readouterr().out)
    return report, _cards(tmp_path / "pex.spice")


def _drain_net(report):
    (drain,) = (
        n
        for n in report["extraction"]["resistance_graph"]["nets"]
        if n["net"].startswith("D")
    )
    return drain


# 127 devices and the pin are exactly the mesh crossover.
@pytest.mark.parametrize(
    "count, second_label",
    [(128, None), (128, (100_000, 690)), (127, None), (127, (410, 684))],
)
def test_large_finfet_net_keeps_its_mesh(
    tmp_path, capsys, monkeypatch, count, second_label
):
    # ASAP7 has no split-label support, but network mode still selects meshes.
    matrix = extract_resistance_graph.terminal_resistance_matrix

    def small_matrices_only(graph, **options):
        assert len(graph.terminals) < 128
        return matrix(graph, **options)

    monkeypatch.setattr(
        extract_resistance_graph, "terminal_resistance_matrix", small_matrices_only
    )
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    layout = _flat_finfets(count)
    if second_label:  # A second drain name leaves no single external attachment.
        _label(layout.top_cell(), "D2", *second_label, layer=M1_PIN)
    report, cards = _run_pex(tmp_path, capsys, layout)
    mos = [c for c in cards if c[0].startswith("M$")]
    assert len(mos) == count

    if second_label:
        drain = _drain_net(report)
        assert drain["network"]["written"] == "legacy"
        assert drain["network"]["fallback_reason"] == "terminal_mismatch"
        (refusal,) = (
            d for d in drain["diagnostics"] if d["code"] == "terminal_mismatch"
        )
        assert refusal["detail"]["stage"] == "graph_attachment"
        assert refusal["detail"]["check"] == "external_pin_count"
        return

    for name in ("D", "S"):
        net = _net(report, name)
        assert net["pair_matrix_status"] == "omitted_for_mesh"
        assert net["network"]["written"] == "mesh"
        assert len(net["terminals"]) == count + 1
        assert sum(t.startswith(f"pin:{name}@") for t in net["terminals"]) == 1
        edges = [c for c in cards if c[0].startswith(f"R{name}_g")]
        assert len(edges) == net["network"]["resistor_count"]
        assert any(name in card[1:3] for card in edges)
        # The pin is at its drawn end of the rail, so every other device
        # reaches it through the route. The source label is on the first
        # device's own contact; the drain label is on the bar above it.
        on_pin = [card[0] for card in mos if name in card[1:4]]
        assert on_pin == (["M$1"] if name == "S" else [])


def _boxes(layout, layer, *boxes):
    shapes = layout.top_cell().shapes(layout.layer(*layer))
    for box in boxes:
        shapes.insert(kdb.Box(*box))


def _routed_drains(swapped):
    """The first two drains reach their V0s through crossing or straight LISD."""
    layout = _flat_finfets(128)
    top = layout.top_cell()
    cuts = top.shapes(layout.layer(*V0))
    own = [kdb.Box(x, 244, x + 72, 316) for x in (396, 1596)]
    for shape in [s for s in cuts.each() if s.bbox() in own]:
        cuts.erase(shape)
    labels = top.shapes(layout.layer(*M1_PIN))
    for shape in [s for s in labels.each() if s.text.string == "D"]:
        labels.erase(shape)
    _label(top, "D", 564, 550, layer=M1_PIN)
    _boxes(layout, V0, (528, 514, 600, 586), (1596, 864, 1668, 936))
    _boxes(layout, M1, (396, 514, 600, 586), (1596, 654, 1668, 936))
    if swapped:
        first = [(396, 244, 468, 936), (396, 864, 1668, 936)]
        second = [(1596, 244, 1668, 586), (528, 514, 1668, 586)]
    else:
        first = [(396, 244, 468, 586), (396, 514, 600, 586)]
        second = [(1596, 244, 1668, 936)]
    _boxes(layout, LISD, *first, *second)
    return layout


def _resistance(cards, prefix, a, b):
    """Resistance between two nodes of the written resistor cards, by
    eliminating every other node."""
    graph = defaultdict(lambda: defaultdict(float))
    for card in cards:
        if card[0].startswith(prefix):
            _, p, q, ohm = card
            graph[p][q] += 1 / float(ohm)
            graph[q][p] += 1 / float(ohm)
    assert a in graph and b in graph
    for node in sorted(set(graph) - {a, b}, key=lambda n: len(graph[n])):
        near = graph.pop(node)
        total = sum(near.values())
        for p, g in near.items():
            del graph[p][node]
            for q, h in near.items():
                if p != q:
                    graph[p][q] += g * h / total
    return 1 / graph[a][b]


def test_drain_cards_follow_their_local_interconnect(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    drops = []
    for swapped in (False, True):
        directory = tmp_path / str(swapped)
        directory.mkdir()
        report, cards = _run_pex(directory, capsys, _routed_drains(swapped))
        assert _drain_net(report)["network"]["written"] == "mesh"
        mos = {c[0]: c for c in cards if c[0].startswith("M$")}
        nodes = {n for c in cards if c[0].startswith("RD_g") for n in c[1:3]}
        drains = [({mos[m][1], mos[m][3]} & nodes).pop() for m in ("M$1", "M$2")]
        drops.append([_resistance(cards, "RD_g", "D", n) for n in drains])
    (near, far), swapped_drops = drops
    assert far > 5 * near  # the pin sits on the first V0
    assert swapped_drops == pytest.approx([far, near], rel=1e-6)


def _well_rail(*, swapped=False):
    """128 pFETs, each body in its own well with one N+ tap whose LISD reaches
    a V0 on the VDD rail. ``swapped`` exchanges the first two taps' V0s."""
    layout = _draw_device(polarity="p", fins=2)
    unit = layout.top_cell()
    unit.name = "FET"
    for layer in (GATE_PIN, M1_PIN, WELL_PIN):
        unit.shapes(layout.layer(*layer)).clear()
    top = layout.create_cell("TOP")
    array = (kdb.Vector(2000, 0), kdb.Vector(0, 0), 128, 1)
    top.insert(kdb.CellInstArray(unit.cell_index(), kdb.Trans(), *array))
    top.flatten(True)
    for i in range(128):
        x, h = 2000 * i, (1270 if i == 0 else 2070)
        tap = (x + 910, 100, x + 970, 180)
        _boxes(layout, WELL, (x + 700, 0, x + 1120, 650))
        _boxes(layout, NSEL, (x + 880, 70, x + 1000, 210))
        for layer in (ACTIVE, SDT):
            _boxes(layout, layer, tap)
        _boxes(layout, V0, (x + 1420, h - 50, x + 1460, h - 10))
        _boxes(layout, M1, (x + 1410, h - 60, x + 1470, 2560))
        if not swapped or i > 1:
            _boxes(layout, LISD, (x + 910, 100, x + 970, h))
            _boxes(layout, LISD, (x + 910, h - 60, x + 1470, h))
    if swapped:  # The two routes stay apart: one passes above the other.
        _boxes(layout, LISD, (910, 100, 970, 2070), (910, 2010, 3470, 2070))
        _boxes(layout, LISD, (2910, 100, 2970, 1270), (1410, 1210, 2970, 1270))
    _boxes(layout, M1, (-2000, 2500, 127 * 2000 + 1470, 2560))
    _label(top, "VDD", -1900, 2530, layer=M1_PIN)
    return layout


def test_body_cards_follow_their_well_tap(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    drops = []
    for swapped in (False, True):
        directory = tmp_path / str(swapped)
        directory.mkdir()
        report, cards = _run_pex(directory, capsys, _well_rail(swapped=swapped))
        assert _net(report, "VDD")["network"]["written"] == "mesh"
        mos = {c[0]: c for c in cards if c[0].startswith("M$")}
        bodies = [mos[m][4] for m in ("M$1", "M$2")]
        drops.append([_resistance(cards, "RVDD_g", "VDD", n) for n in bodies])
    (first, second), swapped_drops = drops
    assert second > 1.2 * first  # the two V0s sit at distinct points of the rail
    assert swapped_drops == pytest.approx([second, first], rel=1e-6)


def test_body_without_one_tap_of_its_own_refuses_the_mesh(
    tmp_path, capsys, monkeypatch
):
    # One well holds two taps: the counts match, but which tap either body
    # reaches through the resistive well is not drawn.
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    layout = _well_rail()
    _boxes(layout, WELL, (700, 0, 3120, 60))
    report, cards = _run_pex(tmp_path, capsys, layout)
    rail = _net(report, "VDD")
    assert rail["network"]["written"] == "legacy"
    assert rail["network"]["fallback_reason"] == "terminal_mismatch"
    (refusal,) = (d for d in rail["diagnostics"] if d["code"] == "terminal_mismatch")
    assert refusal["detail"]["check"] == "unverified_attachment"
    assert refusal["detail"]["card_terminals"] == ["B"]
    assert len(refusal["detail"]["card_indices"]) == 2
    assert not [c for c in cards if c[0].startswith("RVDD_g")]


# ``klt extract`` forwards the option as ``False``, other callers omit it.
@pytest.mark.parametrize("options", [{}, {"emit_resistance_network": False}])
def test_ordinary_extraction_records_no_finger_points(options):
    layout = _draw_device(fins=2, fingers=4)
    deck = get_extraction_deck("asap7")
    netlist, _, _ = _extract_with_parasitics(
        layout, layout.top_cell(), deck, "asap7", None, **options
    )
    (circuit,) = netlist.each_circuit()
    (device,) = circuit.each_device()
    assert device.parameter("FINGERS") == 4
    assert [terminal_points(device, t) for t in "SDG"] == [[], [], []]


class _Finger:
    """Just enough of a ``kdb.Device`` to count the points written to it."""

    def __init__(self, x):
        self.trans, self.held, self.writes = kdb.DCplxTrans(), {}, 0
        shapes = [kdb.Polygon(kdb.Box(x + n, 0, x + n + 1, 1)) for n in (0, 2, 4)]
        record_terminal_points(self, 1.0, *shapes)

    def property(self, key):
        return self.held.get(key)

    def set_property(self, key, value):
        self.held[key], self.writes = value, self.writes + 1


def test_a_merge_writes_only_the_absorbed_fingers():
    device = _Finger(0)
    before = device.writes
    for i in range(1, 100):
        merge_terminal_points(device, _Finger(10 * i), swapped=i % 2 == 1)
    # One point list and one count per merge, however many are already held.
    assert device.writes - before == 2 * 99
    for terminal, even, odd in (("S", 0, 2), ("D", 2, 0), ("G", 4, 4)):
        assert [p.x for p in terminal_points(device, terminal)] == [
            10 * i + (odd if i % 2 else even) for i in range(100)
        ]


def test_drains_joined_below_metal_refuse_the_mesh(tmp_path, capsys, monkeypatch):
    # One LISD strap joins two drains' V0s: neither V0 has one card.
    monkeypatch.setattr(_time_budget, "clock", lambda: 0.0)
    layout = _flat_finfets(128)
    _boxes(
        layout,
        LISD,
        (396, 244, 468, 586),
        (1596, 244, 1668, 586),
        (396, 514, 1668, 586),
    )
    report, _ = _run_pex(tmp_path, capsys, layout)
    drain = _drain_net(report)
    assert drain["network"]["written"] == "legacy"
    assert drain["network"]["fallback_reason"] == "terminal_mismatch"
    (refusal,) = (d for d in drain["diagnostics"] if d["code"] == "terminal_mismatch")
    assert refusal["detail"]["check"] == "exclusive_ownership"


@pytest.mark.parametrize("fingers", [3, 4])
def test_every_merged_finger_owns_its_v0(fingers):
    # The merged card keeps the extractor's shapes for one finger only.
    layout = _draw_device(fins=2, fingers=fingers)
    deck = get_extraction_deck("asap7")
    extractor = []
    netlist, _, _ = _extract_with_parasitics(
        layout,
        layout.top_cell(),
        deck,
        "asap7",
        None,
        extractor_out=extractor,
        emit_resistance_network=True,
    )
    l2n = extractor[0]
    (circuit,) = netlist.each_circuit()
    (device,) = circuit.each_device()
    for terminal, first in (("S", 0), ("D", 1)):
        # Column ``j``'s contact starts at x = 168 + 216 j.
        columns = {
            round((p.x / layout.dbu - 168) / 216)
            for p in terminal_points(device, terminal)
        }
        assert columns == set(range(first, fingers + 1, 2))
    (drain,) = (n for n in circuit.each_net() if n.expanded_name() == "D")
    cuts = l2n.polygons_of_net(drain, l2n.layer_index("v0")).merged()
    owners = finfet_contact_owners(l2n, drain, deck, cuts, layout.dbu)
    assert len(owners) == len(set(owners)) == cuts.count() == 2
    assert len({(card, terminal) for card, terminal, _ in owners}) == 1
