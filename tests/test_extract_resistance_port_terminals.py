"""``--resistance-port terminals=``: what device terminals tied into one port
read (issue #10676). The rows and the independent reference circuit are in
``_extract_resistance_port_terminals_support``; the refusals and the request
document are in ``test_extract_resistance_port_terminals_requests``.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from _extract_resistance_port_terminals_support import (
    CO,
    COMP,
    M1,
    M1_LABEL,
    M2,
    M2_LABEL,
    NPLUS,
    PITCH,
    POLY,
    RAIL,
    VIA1,
    _fet,
    _group,
    _rail_to_row,
    _row,
    _shorted_circuit,
    _tie,
    _write,
)
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from test_extract_resistance_ports import _graphs, _pairs

DOC = Path(__file__).parents[1] / "docs" / "cli" / "extract.md"
EAST = "name=east,net=RAIL,layer=metal1,edge=right"
DOC_SECTION = "Tie device terminals into one port"
MEMBERS = ("$1.S", "$2.S", "$3.S")


def _shared_row(tmp_path) -> str:
    """One active strip under four gates; every other diffusion is on the
    rail, so the rail's terminals alternate S and D: $1.S, $2.D, $3.S, $4.D.
    The middle two of those share one diffusion."""
    shapes = [
        (COMP, (-2.5, 0, 13.5, 1.0)),
        (NPLUS, (-2.7, -0.2, 13.7, 1.2)),
        (M2, (-2.5, 0.3, 13.5, 0.7)),
    ]
    labels = [(M2_LABEL, "RAIL", -1.5, 0.5)]
    for g, x in enumerate((1.0, 4.0, 7.0, 10.0)):
        shapes += [
            (POLY, (x, -0.3, x + 0.28, 1.7)),
            (POLY, (x - 0.3, 1.35, x + 0.58, 1.95)),
            (CO, (x - 0.03, 1.54, x + 0.19, 1.76)),
            (M1, (x - 0.13, 1.44, x + 0.29, 1.86)),
        ]
        labels.append((M1_LABEL, f"G{g + 1}", x + 0.14, 1.65))
    for i, cx in enumerate((-1.5, 2.5, 5.5, 8.5, 11.5)):
        shapes += [
            (CO, (cx - 0.11, 0.39, cx + 0.11, 0.61)),
            (M1, (cx - 0.21, 0.29, cx + 0.21, 0.71)),
        ]
        if i % 2 == 0:
            shapes.append((VIA1, (cx - 0.1, 0.4, cx + 0.1, 0.6)))
        else:
            labels.append((M1_LABEL, f"M{i}", cx, 0.5))
    return _write(tmp_path / "shared.gds", "SHARED", shapes, labels)


def test_eight_fingers_tie_into_one_port_under_the_terminal_cap(tmp_path):
    """Ordinarily the eight device faces are eight terminals, refused raw and
    ownership-adjusted alike under a cap of 3. Declared, the rail edge and
    one tie over all eight fingers are two terminals under a cap of 2."""
    path = _row(tmp_path, 8)
    before = _graphs(path, None, resistance_graph_caps={"max_terminals": 3})["RAIL"]
    assert [d["code"] for d in before["diagnostics"]] == ["graph_too_large"]
    assert before["diagnostics"][0]["detail"] == {
        "terminals": 8,
        "max_terminals": 3,
        "raw_terminals": 8,
        "adjusted_terminals": 8,
    }
    members = [f"${i}.S" for i in range(1, 9)]
    ports = [RAIL, _tie("row", *members)]
    caps = {"resistance_graph_caps": {"max_terminals": 2}}
    graph = _graphs(path, ports, **caps)["RAIL"]
    assert (graph["status"], graph["diagnostics"]) == ("ok", [])
    assert graph["terminals"] == ["rail", "row"]
    (ohm,) = _pairs(graph).values()
    # Eight contacts in parallel beat any one of them alone.
    assert 0.0 < ohm < _shorted_circuit(8, 1, 6.3, 4.5)
    assert ohm == pytest.approx(_shorted_circuit(8, 8, 6.3, 4.5), rel=1e-9)
    assert graph["declared_ports"] == [
        {"name": "rail", "layer": "metal1", "edge": "left", "edge_um": -1.0},
        {
            "name": "row",
            "terminals": [{"device": f"${i}", "terminal": "S"} for i in range(1, 9)],
        },
    ]
    # The rail end can be a box instead of the cell edge. This one ties the
    # west 0.5 µm of the 0.4 µm rail, so it reads 1.25 squares nearer.
    boxed = _graphs(
        path,
        ["name=rail,net=RAIL,layer=metal1,box=-1:0.3:-0.5:0.7", ports[1]],
        **caps,
    )["RAIL"]
    assert boxed["terminals"] == ["rail", "row"]
    assert _pairs(boxed)[("rail", "row")] == pytest.approx(ohm - 1.25 * 0.09)

    # The tie is one terminal; the other caps still see the whole graph.
    for cap in ({"max_nodes": 1}, {"max_edges": 1}, {"max_terminals": 1}):
        refused = _graphs(path, ports, resistance_graph_caps=cap)["RAIL"]
        assert refused["status"] == "unsupported"
        assert refused["terminals"] == refused["pair_resistance_ohm"] == []
        assert [d["code"] for d in refused["diagnostics"]] == ["graph_too_large"]


@pytest.mark.parametrize(
    ("override", "co_ohm", "via_ohm"),
    [(None, 6.3, 4.5), (0, 0.0, 0.0), (20, 20.0, 20.0)],
)
def test_the_tie_reads_the_circuit_with_exactly_those_terminals_shorted(
    tmp_path, override, co_ohm, via_ohm
):
    """Two of three fingers tied: the parallel combination of their contact
    cuts, via cuts and metal, as a circuit shorting the same two faces reads
    it. The third source is on the net too, on a diffusion of its own. With
    a cut resistance, shorting it as well would read lower, so an accidental
    short shows; with ideal cuts every finger is the same point on the rail,
    and the nearest one alone sets the value."""
    path = _row(tmp_path)
    options = {} if override is None else {"resistance_graph_r_cut_ohm": override}
    pair = _rail_to_row(path, ["$1.S", "$2.S"], **options)
    assert pair == pytest.approx(_shorted_circuit(3, 2, co_ohm, via_ohm), rel=1e-9)
    every = _rail_to_row(path, ["$1.S", "$2.S", "$3.S"], **options)
    assert every == pytest.approx(_shorted_circuit(3, 3, co_ohm, via_ohm), rel=1e-9)
    alone = [_rail_to_row(path, [member], **options) for member in MEMBERS]
    if override == 0:
        assert abs(every - pair) < 1e-3  # a mesh difference, not a fourth of the path
        assert abs(alone[0] - pair) < 1e-3
    else:
        assert every < pair - 0.1
        assert min(alone) > pair + 0.1

    # The same reduction from three separate measurements: a three-terminal
    # network is its star, and the star with two of its arms shorted.
    split = _graphs(path, [RAIL, _tie("a", "$1.S"), _tie("b", "$2.S")], **options)[
        "RAIL"
    ]
    assert split["terminals"] == ["rail", "a", "b"]
    pairs = _pairs(split)
    r_rail = (pairs["rail", "a"] + pairs["rail", "b"] - pairs["a", "b"]) / 2
    r_a = (pairs["rail", "a"] + pairs["a", "b"] - pairs["rail", "b"]) / 2
    r_b = (pairs["rail", "b"] + pairs["a", "b"] - pairs["rail", "a"]) / 2
    assert pair == pytest.approx(r_rail + r_a * r_b / (r_a + r_b))


def test_contact_cuts_are_in_the_measurement(tmp_path):
    """The tie attaches each terminal through its own contact cut: 0 ohm cuts
    read lower than the deck's 6.3 and 4.5 ohm, by less than two of each in
    series with the pair."""
    path = _row(tmp_path)
    nominal = _rail_to_row(path, ["$1.S", "$2.S"])
    ideal = _rail_to_row(path, ["$1.S", "$2.S"], resistance_graph_r_cut_ohm=0)
    assert ideal < nominal - 1.0
    assert nominal - ideal < 10.8


def test_two_ties_in_one_matrix(tmp_path):
    """A terminal named by two ports ties both: they read 0 ohm apart and the
    same to the rail. A tie naming only the third finger is its own electrode,
    and leaves the first tie's reading as it was."""
    path = _row(tmp_path)
    pair = pytest.approx(_shorted_circuit(3, 2, 6.3, 4.5), rel=1e-9)
    shared = _graphs(path, [RAIL, _tie("row", "$1.S", "$2.S"), _tie("sense", "$1.S")])[
        "RAIL"
    ]
    assert shared["terminals"] == ["rail", "row", "sense"]
    assert _pairs(shared) == {
        ("rail", "row"): pair,
        ("rail", "sense"): pair,
        ("row", "sense"): 0.0,
    }
    pairs = _pairs(
        _graphs(path, [RAIL, _tie("row", "$1.S", "$2.S"), _tie("other", "$3.S")])[
            "RAIL"
        ]
    )
    assert pairs["rail", "row"] == pair
    assert pairs["row", "other"] > pairs["rail", "other"] > pairs["rail", "row"]


def test_a_mixed_row_on_shared_active_and_what_one_of_a_pair_selects(tmp_path):
    """Four gates on one active strip with alternate diffusions on the rail
    mix S and D. The middle two terminals share a diffusion: selecting either
    reaches both their contacts, the same conductor, and reads the same."""
    path = _shared_row(tmp_path)
    report = run_extract(path, "gf180mcu", parasitics=True)
    (rail,) = [n for n in report["parasitics"]["nets"] if n["net"] == "RAIL"]
    assert {(t["device"], t["terminal"]) for t in rail["terminals"]} == {
        ("$1", "S"),
        ("$2", "D"),
        ("$3", "S"),
        ("$4", "D"),
    }
    whole = _group(path, ["$1.S", "$2.D", "$3.S", "$4.D"])
    assert (whole["status"], whole["diagnostics"]) == ("ok", [])
    assert whole["terminals"] == ["rail", "row"]
    assert whole["declared_ports"][1]["terminals"] == [
        {"device": "$1", "terminal": "S"},
        {"device": "$2", "terminal": "D"},
        {"device": "$3", "terminal": "S"},
        {"device": "$4", "terminal": "D"},
    ]
    # $2.D and $3.S are 0 ohm apart, so naming either ties the same metal:
    # the whole row is the same graph with or without $3.S.
    without = _group(path, ["$1.S", "$2.D", "$4.D"])
    assert without["pair_resistance_ohm"] == whole["pair_resistance_ohm"]
    assert without["nodes"] == whole["nodes"]
    either = _group(path, ["$2.D"])
    one = _pairs(either)[("rail", "row")]
    for same in (["$2.D", "$3.S"], ["$3.S"]):
        twin = _group(path, same)
        assert twin["pair_resistance_ohm"] == either["pair_resistance_ohm"]
        assert twin["nodes"] == either["nodes"]
    assert _pairs(whole)[("rail", "row")] < one
    assert _pairs(_group(path, ["$1.S"]))[("rail", "row")] != one


def test_separate_nets_sharing_the_name_tie_their_own_selections(tmp_path):
    """Three rails labelled RAIL, each with one source. Every net ties the
    selections on its own metal and lists just those; a net with none keeps
    the port in place and names the selections in an unattached_port."""
    shapes, labels = [], []
    for i in range(3):
        x = i * 5.0
        _fet(shapes, labels, x, i + 1)
        shapes += [
            (VIA1, (x + 0.14, 0.4, x + 0.34, 0.6)),
            (M2, (x - 1.0, 0.3, x + 2.0, 0.7)),
        ]
        labels.append((M2_LABEL, "RAIL", x, 0.5))
    path = _write(tmp_path / "islands.gds", "ISL", shapes, labels)
    report = run_extract(
        path,
        "gf180mcu",
        parasitics=True,
        resistance_graph=True,
        resistance_ports=[RAIL, _tie("row", "$1.S", "$2.S")],
    )
    graphs = [
        n["resistance_graph"]
        for n in report["parasitics"]["nets"]
        if n["net"] == "RAIL"
    ]
    tied = {
        tuple(m["device"] for m in g["declared_ports"][1]["terminals"]): g
        for g in graphs
    }
    assert set(tied) == {("$1",), ("$2",), ()}
    assert tied["$1",]["status"] == "ok"
    assert _pairs(tied["$1",])[("rail", "row")] == pytest.approx(
        _shorted_circuit(1, 1, 6.3, 4.5), rel=1e-9
    )
    alone = tied[()]
    assert alone["status"] == "skipped"
    assert alone["terminals"] == ["rail", "row"]  # keeps its place in the order
    (missed,) = [d for d in alone["diagnostics"] if d["detail"].get("port") == "row"]
    assert (missed["code"], missed["detail"]) == (
        "unattached_port",
        {"port": "row", "net": "RAIL", "terminals": ["$1.S", "$2.S"]},
    )


def test_only_the_measured_nets_graph_changes(tmp_path):
    """Without a tie, the declared ports read the bare rail, contacts and all
    diffusion left out, exactly as before. The other nets and the written
    netlist are the same with and without the tie."""
    path = _row(tmp_path)
    bare = _graphs(path, [RAIL, EAST])["RAIL"]
    assert bare["declared_ports"] == [
        {"name": "rail", "layer": "metal1", "edge": "left", "edge_um": -1.0},
        {"name": "east", "layer": "metal1", "edge": "right", "edge_um": 8.0},
    ]
    assert _pairs(bare)[("rail", "east")] == pytest.approx(0.09 * 9.0 / 0.4)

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

    spice, parasitics, plain = run(None)
    tied_spice, tied_parasitics, tied = run([RAIL, _tie("row", "$1.S", "$2.S")])
    assert (tied_spice, tied_parasitics) == (spice, parasitics)
    assert {k: v for k, v in tied.items() if k != "RAIL"} == {
        k: v for k, v in plain.items() if k != "RAIL"
    }
    assert plain["RAIL"]["terminals"] == [
        f"device@{i * PITCH + 0.56:.4f},0.5000" for i in range(3)
    ]
    assert tied["RAIL"]["terminals"] == ["rail", "row"]
    assert (
        tied["RAIL"]["selected_resistance_ohm"]
        == plain["RAIL"]["selected_resistance_ohm"]
    )
    assert tied["RAIL"]["resistance_source_reason"] == "declared_ports"


def _jq(program, text):
    """The ``jq`` filters the documented commands use, applied to ``text``."""
    terminals = (
        '.parasitics.nets[] | select(.net == "RAIL") '
        "| .terminals | map({device, terminal})"
    )
    if program == terminals:
        return [
            {"device": t["device"], "terminal": t["terminal"]}
            for net in json.loads(text)["parasitics"]["nets"]
            if net["net"] == "RAIL"
            for t in net["terminals"]
        ]
    assert program == (
        '.parasitics.nets[] | select(.net == "RAIL") | .resistance_graph '
        "| {status, terminals, pair_resistance_ohm, declared_ports}"
    ), program
    (net,) = [n for n in json.loads(text)["parasitics"]["nets"] if n["net"] == "RAIL"]
    graph = net["resistance_graph"]
    return {
        key: graph[key]
        for key in ("status", "terminals", "pair_resistance_ohm", "declared_ports")
    }


def _commands(block):
    """Each ``klt …`` command of a docs block, joined across its lines, with
    the ``jq`` filter it is piped to, if any."""
    text = block.replace("\\\n", " ")
    starts = [m.start() for m in re.finditer(r"^klt ", text, re.M)] + [len(text)]
    for a, b in zip(starts, starts[1:], strict=False):
        words = shlex.split(text[a:b])
        if "|" in words:
            at = words.index("|")
            yield words[1:at], words[at + 1 :]
        else:
            yield words[1:], None


def test_documented_rail_to_row_example_runs(tmp_path, monkeypatch, capsys):
    """The commands and the two outputs under 'Tie device terminals into one
    port': where the device and terminal names come from, and the measured
    rail-to-row graph."""
    section = DOC.read_text().split(DOC_SECTION, 1)[1].split("\n### ", 1)[0]
    blocks = re.findall(r"```(bash|json)\n(.*?)```", section, re.S)
    outputs = []
    shown = []
    monkeypatch.chdir(tmp_path)
    for kind, body in blocks:
        if kind == "json":
            shown.append(json.loads(body))
            continue
        for argv, jq in _commands(body):
            assert main(argv) == 0
            outputs.append(capsys.readouterr().out)
            if jq:
                assert jq[0] == "jq"
                outputs[-1] = _jq(" ".join(jq[1:]), outputs[-1])
    assert (
        outputs[1]
        == shown[0]
        == [
            {"device": "$1", "terminal": "S"},
            {"device": "$2", "terminal": "S"},
        ]
    )
    graph = outputs[-1]
    assert {k: v for k, v in graph.items() if k != "pair_resistance_ohm"} == {
        k: v for k, v in shown[1].items() if k != "pair_resistance_ohm"
    }
    for row, documented in zip(
        graph["pair_resistance_ohm"], shown[1]["pair_resistance_ohm"], strict=True
    ):
        assert row == pytest.approx(documented, abs=5e-5)  # shown to 4 decimals
