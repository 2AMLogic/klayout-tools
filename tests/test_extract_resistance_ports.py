"""``klt extract --resistance-port``: declared measurement ports (issue #10675).

Expected values are hand-counted squares times the GF180 deck's published
sheet and cut resistances: Metal1/Metal2 90 mΩ/sq nominal, 76 low, 104 high;
4.5, 0 and 15 Ω per Via1 cut.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_declared_ports import DeclaredPortCollector
from klayout_tools.extract_resistance_graph import (
    LandingInput,
    PortInput,
    RoleInput,
    build_resistance_graph,
    effective_resistance,
    terminal_resistance_matrix,
)

M1, M1_LABEL, VIA1, M2, M2_LABEL = (34, 0), (34, 10), (35, 0), (36, 0), (36, 10)
RAIL = (M1, (0, 0, 10, 1))
VDD = (M1_LABEL, "VDD", 5, 0.5)
WEST = "name=west,net=VDD,layer=metal0,edge=left"
EAST = "name=east,net=VDD,layer=metal0,edge=right"
DOC = Path(__file__).parents[1] / "docs" / "cli" / "extract.md"


def _write(path, shapes, labels) -> str:
    """Boxes and labels in µm, in one top cell."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("RAIL")
    for layer, box in shapes:
        top.shapes(layout.layer(*layer)).insert(kdb.DBox(*box))
    for layer, text, x, y in labels:
        top.shapes(layout.layer(*layer)).insert(kdb.DText(text, x, y))
    layout.write(str(path))
    return str(path)


@pytest.fixture
def rail(tmp_path) -> str:
    return _write(tmp_path / "rail.gds", [RAIL], [VDD])


def _graphs(path, ports, deck="gf180mcu", **options) -> dict[str, dict]:
    report = run_extract(
        path,
        deck,
        parasitics=True,
        resistance_graph=True,
        resistance_ports=ports,
        **options,
    )
    return {net["net"]: net["resistance_graph"] for net in report["parasitics"]["nets"]}


def _pairs(graph) -> dict[tuple[str, str], float | None]:
    """The upper triangle by name, after checking the matrix is well formed."""
    names, matrix = graph["terminals"], graph["pair_resistance_ohm"]
    assert [len(row) for row in matrix] == [len(names)] * len(names)
    for i, row in enumerate(matrix):
        assert row[i] == 0.0
        assert row == [other[i] for other in matrix]
    return {
        (a, names[j]): matrix[i][j]
        for i, a in enumerate(names)
        for j in range(i + 1, len(names))
    }


@pytest.mark.parametrize(
    ("options", "ohm"),
    [
        ([], 0.90),
        (["--deck-option", "parasitic_corner=lrhc"], 0.76),
        (["--deck-option", "parasitic_corner=hrhc"], 1.04),
    ],
)
def test_edge_ports_measure_the_whole_rail_at_each_corner(rail, capsys, options, ohm):
    argv = ["extract", rail, "--deck", "gf180mcu", "--top", "RAIL", "--parasitics"]
    argv += ["--resistance-graph", "--resistance-port", WEST, "--resistance-port", EAST]
    assert main([*argv, *options, "--format", "json"]) == 0
    (net,) = json.loads(capsys.readouterr().out)["parasitics"]["nets"]
    graph = net["resistance_graph"]
    assert graph["status"] == "ok"
    assert graph["diagnostics"] == []
    assert _pairs(graph) == {("west", "east"): pytest.approx(ohm)}
    assert graph["declared_ports"] == [
        {"name": "west", "layer": "metal0", "edge": "left", "edge_um": 0.0},
        {"name": "east", "layer": "metal0", "edge": "right", "edge_um": 10.0},
    ]


def test_bottom_and_top_edges_cross_the_rail_the_short_way(rail):
    ports = [
        "name=s,net=VDD,layer=metal0,edge=bottom",
        "name=n,net=VDD,layer=metal0,edge=top",
    ]
    assert _pairs(_graphs(rail, ports)["VDD"]) == {("s", "n"): pytest.approx(0.009)}


def test_box_ports_leave_only_the_metal_between_their_inner_faces(rail):
    """8 squares, not the 9 of two boxes contracted at their centres. The
    second box runs past the metal on three sides, which adds nothing."""
    ports = [
        "name=west,net=VDD,layer=metal0,box=0:0:1:1",
        "name=east,net=VDD,layer=metal0,box=9:-1:12:2",
    ]
    graph = _graphs(rail, ports)["VDD"]
    assert _pairs(graph) == {("west", "east"): pytest.approx(0.72)}
    assert graph["declared_ports"][1]["box_um"] == [9.0, -1.0, 12.0, 2.0]


def test_matrix_follows_declaration_order_and_a_box_ties_its_metal(rail):
    """Names in neither lexical order nor its reverse, with three different
    pair values. The middle box shorts one square of the rail for the outer
    pair as well: 9 squares, not 10."""
    ports = [
        "name=m,net=VDD,layer=metal0,edge=left",
        "name=z,net=VDD,layer=metal0,box=3:0:4:1",
        "name=a,net=VDD,layer=metal0,edge=right",
    ]
    graph = _graphs(rail, ports)["VDD"]
    assert graph["terminals"] == ["m", "z", "a"]
    assert _pairs(graph) == {
        ("m", "z"): pytest.approx(0.27),
        ("m", "a"): pytest.approx(0.81),
        ("z", "a"): pytest.approx(0.54),
    }


def test_another_net_in_or_against_the_box_stays_separate(tmp_path):
    """The west box also covers VSS metal and the east one ends on its edge."""
    vss = [(M1, (0, 2, 10, 3)), (M1_LABEL, "VSS", 5, 2.5)]
    path = _write(tmp_path / "two.gds", [RAIL, vss[0]], [VDD, vss[1]])
    ports = [
        "name=west,net=VDD,layer=metal0,box=0:0:1:3",
        "name=east,net=VDD,layer=metal0,box=9:0:10:2",
    ]
    graphs = _graphs(path, ports)
    assert _pairs(graphs["VDD"]) == {("west", "east"): pytest.approx(0.72)}
    assert graphs["VSS"] == _graphs(path, None)["VSS"]


#: Squares a 0.26 µm wire of ten contributes between its far end and a via
#: that extraction passes as a line along the last square's lower side. A fine
#: uniform mesh converges to about 9.49; the graded mesh (#10682) reads 9.691.
_SQUARES_TO_VIA = 9.690897


@pytest.mark.parametrize(
    ("corner", "sheet", "cut"),
    [("nominal", 0.09, 4.5), ("lrhc", 0.076, 0.0), ("hrhc", 0.104, 15.0)],
)
@pytest.mark.parametrize("stacked_box", [False, True])
def test_two_layer_path_adds_the_cut_to_both_sheets(
    tmp_path, corner, sheet, cut, stacked_box
):
    """A ten-square Metal1 run and a ten-square Metal2 run, both 0.26 µm wide,
    overlap in one square that holds a Via1 cut. A box over the via's Metal1
    landing leaves the cut and Metal2 in the path."""
    w = 0.26
    path = _write(
        tmp_path / "stack.gds",
        [
            (M1, (0, 0, 10 * w, w)),
            (VIA1, (9 * w, 0, 10 * w, w)),
            (M2, (9 * w, 0, 19 * w, w)),
        ],
        [(M1_LABEL, "VDD", w, w / 2)],
    )
    ports = [WEST, "name=east,net=VDD,layer=metal1,edge=right"]
    if stacked_box:
        ports.append(f"name=via,net=VDD,layer=metal0,box={9 * w}:0:{10 * w}:{w}")
    pairs = _pairs(
        _graphs(path, ports, deck_options={"parasitic_corner": corner})["VDD"]
    )
    run = _SQUARES_TO_VIA * sheet
    if not stacked_box:
        assert pairs == {("west", "east"): pytest.approx(2 * run + cut)}
        return
    assert pairs[("west", "via")] == pytest.approx(9 * sheet)
    assert pairs[("east", "via")] == pytest.approx(run + cut)


@pytest.mark.parametrize(
    ("selector", "detail"),
    [
        ("layer=metal0,box=3:4:4:5", {"box_um": [3.0, 4.0, 4.0, 5.0]}),
        # VSS metal only, and a box that ends exactly on VDD's edge.
        ("layer=metal0,box=3:2:4:3", {"box_um": [3.0, 2.0, 4.0, 3.0]}),
        ("layer=metal0,box=3:1:4:1.5", {"box_um": [3.0, 1.0, 4.0, 1.5]}),
        ("layer=metal1,box=0:0:1:1", {"box_um": [0.0, 0.0, 1.0, 1.0]}),
        # VSS reaches the cell's top edge; VDD does not.
        ("layer=metal0,edge=top", {"edge": "top", "edge_um": 3.0}),
    ],
)
def test_a_selector_without_matching_metal_is_named(tmp_path, selector, detail):
    path = _write(
        tmp_path / "two.gds",
        [RAIL, (M1, (0, 2, 10, 3))],
        [VDD, (M1_LABEL, "VSS", 5, 2.5)],
    )
    lost = f"name=lost,net=VDD,{selector}"
    role = selector.split(",")[0].removeprefix("layer=")
    named = {"port": "lost", "net": "VDD", "role": role, **detail}

    graph = _graphs(path, [WEST, lost, EAST])["VDD"]
    (diagnostic,) = graph["diagnostics"]
    assert (diagnostic["code"], diagnostic["detail"]) == ("unattached_port", named)
    assert "'lost'" in diagnostic["message"]
    assert _pairs(graph) == {
        ("west", "lost"): None,
        ("west", "east"): pytest.approx(0.90),
        ("lost", "east"): None,
    }

    alone = _graphs(path, [WEST, lost])["VDD"]
    assert (alone["status"], alone["pair_resistance_ohm"]) == ("skipped", [])
    assert [d["code"] for d in alone["diagnostics"]] == [
        "too_few_terminals",
        "unattached_port",
    ]


def test_ports_on_separate_islands_of_one_net_name(tmp_path):
    """Two unconnected shapes sharing a label are two nets; neither reports a
    resistance between them."""
    path = _write(
        tmp_path / "islands.gds",
        [(M1, (0, 0, 4, 1)), (M1, (6, 0, 10, 1))],
        [(M1_LABEL, "VDD", 2, 0.5), (M1_LABEL, "VDD", 8, 0.5)],
    )
    report = run_extract(
        path,
        "gf180mcu",
        parasitics=True,
        resistance_graph=True,
        resistance_ports=[WEST, EAST],
    )
    graphs = [net["resistance_graph"] for net in report["parasitics"]["nets"]]
    assert [graph["status"] for graph in graphs] == ["skipped", "skipped"]
    missed = [
        d["detail"]["port"]
        for graph in graphs
        for d in graph["diagnostics"]
        if d["code"] == "unattached_port"
    ]
    assert sorted(missed) == ["east", "west"]


def test_declared_ports_replace_the_contacts_under_the_terminal_cap(tmp_path):
    """A sky130 li1 strip with three one-sided contacts, itself over the cap."""
    li1, li1_label, licon1 = (67, 20), (67, 5), (66, 44)
    path = _write(
        tmp_path / "li1.gds",
        [(li1, (0, 0, 5, 0.17))]
        + [(licon1, (x, 0, x + 0.17, 0.17)) for x in (1.0, 2.0, 3.0)],
        [(li1_label, "S", 0.5, 0.08)],
    )
    caps = {"resistance_graph_caps": {"max_terminals": 2}}
    before = _graphs(path, None, "sky130", **caps)["S"]
    assert before["diagnostics"][0]["code"] == "graph_too_large"
    ports = [
        "name=west,net=S,layer=metal0,edge=left",
        "name=east,net=S,layer=metal0,edge=right",
    ]
    graph = _graphs(path, ports, "sky130", **caps)["S"]
    assert graph["terminals"] == ["west", "east"]
    assert _pairs(graph)[("west", "east")] == pytest.approx(
        graph["legacy_resistance_ohm"], rel=1e-4
    )

    refused = _graphs(path, ports, "sky130", resistance_graph_caps={"max_nodes": 1})
    assert refused["S"]["status"] == "unsupported"
    assert refused["S"]["terminals"] == refused["S"]["pair_resistance_ohm"] == []
    assert [d["code"] for d in refused["S"]["diagnostics"]] == ["graph_too_large"]


def test_mos_diffusion_is_not_a_strap_beside_the_rail(tmp_path):
    """A 12 µm wide GF180 NMOS with ten contacts under its source rail. The
    graph models contacted diffusion as an ideal conductor up to the device
    face. As a path between two places on the rail it would short the metal."""
    comp, nplus, poly, contact = (22, 0), (32, 0), (30, 0), (33, 0)
    shapes = [
        (comp, (0, 0, 12, 1.6)),
        (nplus, (-0.3, -0.3, 12.3, 1.9)),
        (poly, (-0.4, 0.66, 12.4, 0.94)),
        (M1, (0, 0.1, 12, 0.5)),
        (M1, (0, 1.1, 12, 1.5)),
    ]
    shapes += [
        (contact, (x, y, x + 0.22, y + 0.22))
        for x in (0.4 + 1.2 * i for i in range(10))
        for y in (0.19, 1.19)
    ]
    path = _write(
        tmp_path / "mos.gds",
        shapes,
        [(M1_LABEL, "S", 6, 0.3), (M1_LABEL, "D", 6, 1.3)],
    )
    ports = [WEST.replace("VDD", "S"), EAST.replace("VDD", "S")]
    graphs = _graphs(path, ports)
    assert _pairs(graphs["S"]) == {("west", "east"): pytest.approx(30 * 0.09)}
    assert graphs["D"] == _graphs(path, None)["D"]


def test_ports_change_only_the_measured_nets_graph(tmp_path):
    """The scalar, the written netlist and undeclared runs are untouched."""
    path = _write(
        tmp_path / "two.gds",
        [RAIL, (M1, (0, 2, 10, 3))],
        [VDD, (M1_LABEL, "VSS", 5, 2.5)],
    )

    def run(ports):
        output = tmp_path / "out.spice"
        report = run_extract(
            path,
            "gf180mcu",
            output=str(output),
            parasitics=True,
            resistance_graph=True,
            resistance_ports=ports,
        )
        graphs = {
            n["net"]: n.pop("resistance_graph") for n in report["parasitics"]["nets"]
        }
        return output.read_bytes(), report["parasitics"], graphs

    spice, parasitics, graphs = run(None)
    assert run([]) == (spice, parasitics, graphs)
    assert all("declared_ports" not in graph for graph in graphs.values())
    # Box ports measure 0.72 Ω here. The net's lumped R stays 0.90 Ω.
    boxes = [
        "name=west,net=VDD,layer=metal0,box=0:0:1:1",
        "name=east,net=VDD,layer=metal0,box=9:0:10:1",
    ]
    ported_spice, ported_parasitics, ported = run(boxes)
    assert (ported_spice, ported_parasitics) == (spice, parasitics)
    assert ported["VSS"] == graphs["VSS"]
    assert ported["VDD"]["selected_resistance_ohm"] == 0.9
    assert ported["VDD"]["resistance_source"] == "legacy"
    assert ported["VDD"]["resistance_source_reason"] == "declared_ports"


def test_request_document_matches_the_flags(rail, tmp_path, capsys):
    argv = ["extract", rail, "--deck", "gf180mcu", "--parasitics", "--resistance-graph"]
    box = "name=mid,net=VDD,layer=metal0,box=-1:0:1.5:1"
    argv += ["--resistance-port", box, "--resistance-port", EAST, "--format", "json"]
    assert main(argv) == 0
    flags = json.loads(capsys.readouterr().out)
    request = {
        "schema": "klt.extract.request/1",
        "file": rail,
        "deck": "gf180mcu",
        "parasitics": True,
        "resistance_graph": True,
        "resistance_ports": [
            {"name": "mid", "net": "VDD", "layer": "metal0", "box": [-1, 0, 1.5, 1]},
            {"name": "east", "net": "VDD", "layer": "metal0", "edge": "right"},
        ],
    }
    document = tmp_path / "request.json"
    document.write_text(json.dumps(request))
    assert main(["extract", str(document), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["parasitics"] == flags["parasitics"]


@pytest.mark.parametrize(
    ("ports", "message"),
    [
        ("west", "must be given as an array"),
        ([7], "must be a string or object"),
        ([WEST + ",x=1", EAST], "bad segment 'x=1'"),
        ([WEST + ",edge=top", EAST], "repeats key 'edge'"),
        ([{"name": "a", "at": 1}, EAST], "unknown key(s) at"),
        (["name=west,layer=metal0,edge=left", EAST], "needs a non-empty 'net'"),
        ([WEST + ",box=0:0:1:1", EAST], "exactly one of box and edge"),
        (["name=w,net=VDD,layer=metal0", EAST], "exactly one of box and edge"),
        (["name=w,net=VDD,layer=metal0,edge=west", EAST], "edge must be one of"),
        (["name=w,net=VDD,layer=metal0,box=0:0:1", EAST], "four finite numbers"),
        (["name=w,net=VDD,layer=metal0,box=0:0:1:nan", EAST], "four finite numbers"),
        (["name=w,net=VDD,layer=metal0,box=0:0:1:um", EAST], "four finite numbers"),
        (["name=w,net=VDD,layer=metal0,box=1:0:1:1", EAST], "x1 > x0"),
        ([WEST, WEST], "'west' is given more than once"),
        ([WEST], "only port on net 'VDD'"),
        ([WEST.replace("metal0", "M1"), EAST], "available: poly, metal0"),
        ([WEST.replace("VDD", "VCC"), EAST.replace("VDD", "VCC")], "measured: VDD"),
    ],
)
def test_malformed_declarations_are_refused(rail, ports, message):
    with pytest.raises(ExtractError, match=re.escape(message)):
        _graphs(rail, ports)


def test_ports_need_a_graph_and_never_reach_device_cards(rail):
    with pytest.raises(ExtractError, match="requires --resistance-graph"):
        run_extract(rail, "gf180mcu", parasitics=True, resistance_ports=[WEST, EAST])
    for option in ("emit_selected_resistance", "emit_resistance_network"):
        with pytest.raises(ExtractError, match="not a device terminal"):
            _graphs(rail, [WEST, EAST], **{option: True})


def test_only_an_equipotential_patch_ties_the_conductor_inside_it():
    """The same end boxes at the builder: 9 squares contracted at their
    centres, 8 between the inner faces. A cut landing inside a tied box adds
    no sheet resistance of its own, whichever way it attaches."""
    lower = RoleInput("lower", 1.0, (kdb.Polygon(kdb.Box(0, 0, 10000, 1000)),))
    upper = RoleInput("upper", 0.0, (kdb.Polygon(kdb.Box(9000, 0, 10000, 1000)),))

    def ports(tie: bool, *extra: PortInput) -> list[PortInput]:
        west = PortInput("west", (("lower", kdb.Box(0, 0, 1000, 1000)),), True, tie)
        east = PortInput("east", (("lower", kdb.Box(9000, 0, 10000, 1000)),), True, tie)
        return [west, east, *extra]

    for tie, squares in ((False, 9.0), (True, 8.0)):
        graph = build_resistance_graph([lower], ports(tie), [], 0.001)
        assert effective_resistance(graph, "west", "east") == pytest.approx(squares)

    via = PortInput("via", (("upper", kdb.Box(9000, 0, 9000, 1000)),))
    for landing in (kdb.Box(9400, 400, 9600, 600), kdb.Box(10000, 0, 10000, 1000)):
        graph = build_resistance_graph(
            [lower, upper],
            ports(True, via),
            [LandingInput("lower", "upper", landing, 0.04, 2.0)],
            0.001,
        )
        matrix = terminal_resistance_matrix(graph)
        assert matrix.terminals == ("east", "via", "west")
        assert matrix.pair_resistance_ohm[0] == pytest.approx((0.0, 2.0, 8.0))


def test_documented_example_runs(tmp_path, monkeypatch, capsys):
    """The commands and the output under '--resistance-port' in the docs."""
    section = DOC.read_text().split("### Declared measurement ports", 1)[1]
    commands = re.search(r"```bash\n(.*?)```", section, re.S).group(1)
    shown = json.loads(re.search(r"```json\n(.*?)```", section, re.S).group(1))
    monkeypatch.chdir(tmp_path)
    for command in commands.replace("\\\n", " ").strip().splitlines():
        words = shlex.split(command)
        assert words[0] == "klt"
        assert main(words[1:]) == 0
        output = capsys.readouterr().out
    (net,) = json.loads(output)["parasitics"]["nets"]
    graph = net["resistance_graph"]
    assert {key: graph[key] for key in shown if key != "pair_resistance_ohm"} == {
        key: value for key, value in shown.items() if key != "pair_resistance_ohm"
    }
    for row, documented in zip(
        graph["pair_resistance_ohm"], shown["pair_resistance_ohm"], strict=True
    ):
        assert row == pytest.approx(documented)


def test_cell_edge_ignores_metal_without_a_sheet_resistance():
    """The caller reads every drawn metal level (#10570); only those the deck
    can price move the cell edge an edge port refers to."""
    deck = SimpleNamespace(diffusion=None, poly=None, metals=(object(), None))
    collector = DeclaredPortCollector(
        None,
        False,
        None,
        deck,
        extraction_deck=None,
        drawn={
            "metal0": kdb.Region(kdb.Box(0, 0, 100, 10)),
            "metal1": kdb.Region(kdb.Box(-50, 0, 200, 10)),
        },
    )
    assert collector._cell_box == kdb.Box(0, 0, 100, 10)
