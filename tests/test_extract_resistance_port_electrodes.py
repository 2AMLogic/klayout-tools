"""``--resistance-port`` declarations that coincide, outnumber the terminal cap
or fall outside the database grid (issue #10675)."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.extract import ExtractError
from klayout_tools.extract_declared_ports import ResistancePort, declared_port_report
from test_extract_resistance_ports import EAST, WEST, _graphs, _pairs
from test_extract_resistance_ports import rail as rail


@pytest.mark.parametrize(
    ("first", "other", "shared", "ohm"),
    [
        ("edge=left", "edge=right", "edge=left", 0.90),
        ("edge=left", "edge=right", "edge=right", 0.90),
        ("edge=bottom", "edge=top", "edge=bottom", 0.009),
        ("edge=bottom", "edge=top", "edge=top", 0.009),
        ("box=0:0:1:1", "box=9:0:10:1", "box=0:0:1:1", 0.72),
        # Two spellings of one end of the rail.
        ("box=0:0:1:1", "box=9:0:10:1", "box=-1:-1:1:2", 0.72),
    ],
)
def test_ports_on_the_same_metal_are_one_electrode(rail, first, other, shared, ohm):
    """A second connection to the same metal would read 0.90 ohm between the two
    left-edge names, and change what either of them reads to the far end."""
    far = first if shared == other else other
    twin = f"name=sense,net=VDD,layer=metal0,{shared}"
    one = first if far == other else other
    ports = [
        f"name=force,net=VDD,layer=metal0,{one}",
        f"name=far,net=VDD,layer=metal0,{far}",
        twin,
    ]
    graph = _graphs(rail, ports)["VDD"]
    assert (graph["status"], graph["diagnostics"]) == ("ok", [])
    assert graph["terminals"] == ["force", "far", "sense"]
    assert [p["name"] for p in graph["declared_ports"]] == graph["terminals"]
    assert _pairs(graph) == {
        ("force", "far"): pytest.approx(ohm),
        ("force", "sense"): 0.0,
        ("far", "sense"): pytest.approx(ohm),
    }


@pytest.mark.parametrize("missed", [[], ["name=lost,net=VDD,layer=metal1,edge=left"]])
def test_only_coincident_ports_reach_the_net(rail, missed):
    """One electrode leaves nothing to solve: its names are still 0 ohm apart."""
    ports = [WEST, WEST.replace("west", "sense"), *missed]
    graph = _graphs(rail, ports)["VDD"]
    assert graph["status"] == "ok"
    codes = [d["code"] for d in graph["diagnostics"]]
    assert codes == ["unattached_port"] * len(missed)
    pairs = _pairs(graph)
    assert pairs.pop(("west", "sense")) == 0.0
    assert list(pairs.values()) == [None] * len(pairs)


def test_disconnected_groups_list_every_name_on_an_electrode():
    metal = kdb.Region(kdb.Box(0, 0, 4000, 1000))
    metal.insert(kdb.Box(6000, 0, 10000, 1000))
    ports = [
        ResistancePort("b", "VDD", "metal0", box_um=(9, 0, 10, 1)),
        ResistancePort("a", "VDD", "metal0", box_um=(0, 0, 1, 1)),
        ResistancePort("a2", "VDD", "metal0", box_um=(0, 0, 1, 1)),
    ]
    graph = declared_port_report(
        [("metal0", 0.09, metal, metal)], [], ports, metal.bbox(), 0.001, 0.0
    )
    assert _pairs(graph) == {("b", "a"): None, ("b", "a2"): None, ("a", "a2"): 0.0}
    (split,) = [
        d for d in graph["diagnostics"] if d["code"] == "terminals_disconnected"
    ]
    assert split["detail"] == {"groups": [["a", "a2"], ["b"]]}


@pytest.mark.parametrize(
    "third",
    [
        "name=third,net=VDD,layer=metal1,edge=left",  # misses the metal
        "name=third,net=VDD,layer=metal0,edge=left",  # shares an electrode
        "name=third,net=VDD,layer=metal0,box=4:0:5:1",
    ],
)
def test_every_declared_port_counts_under_the_terminal_cap(rail, third):
    ports = [WEST, EAST, third]
    graph = _graphs(rail, ports, resistance_graph_caps={"max_terminals": 2})["VDD"]
    assert graph["status"] == "unsupported"
    assert graph["terminals"] == graph["pair_resistance_ohm"] == []
    (refusal,) = [d for d in graph["diagnostics"] if d["code"] == "graph_too_large"]
    assert refusal["detail"] == {"terminals": 3, "max_terminals": 2}

    at_cap = _graphs(rail, ports, resistance_graph_caps={"max_terminals": 3})["VDD"]
    assert at_cap["status"] == "ok"
    assert len(at_cap["pair_resistance_ohm"]) == 3


@pytest.mark.parametrize(
    "box", ["9:0:3000000:1", "-3000000:0:10:1", "9:0:10:1e308", "9:-1e308:10:1"]
)
def test_a_box_beyond_the_database_grid_is_refused(rail, capsys, box):
    far = f"name=far,net=VDD,layer=metal0,box={box}"
    argv = ["extract", rail, "--deck", "gf180mcu", "--top", "RAIL", "--parasitics"]
    argv += ["--resistance-graph", "--resistance-port", WEST, "--resistance-port", far]
    assert main([*argv, "--format", "json"]) == 1
    captured = capsys.readouterr()
    report = json.loads(captured.out or captured.err)
    assert "'far': box" in report["error"]["message"]
    assert "coordinate range" in report["error"]["message"]

    entry = {
        "name": "far",
        "net": "VDD",
        "layer": "metal0",
        "box": [float(v) for v in box.split(":")],
    }
    with pytest.raises(ExtractError, match="'far': box .* coordinate range"):
        _graphs(rail, [WEST, entry])


def test_a_box_as_wide_as_the_grid_still_measures(rail):
    wide = "name=far,net=VDD,layer=metal0,box=9:-2000000:2000000:2000000"
    graph = _graphs(rail, [WEST, wide])["VDD"]
    assert _pairs(graph) == {("west", "far"): pytest.approx(0.81)}
