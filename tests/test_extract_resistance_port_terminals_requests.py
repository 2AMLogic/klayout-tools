"""``--resistance-port terminals=``: the selections refused by name, and the
flag and request-document forms (issue #10676). What a tie reads is in
``test_extract_resistance_port_terminals``.
"""

from __future__ import annotations

import itertools
import json
import re

import klayout.db as kdb
import pytest

from _extract_resistance_port_terminals_support import (
    CO,
    M1,
    RAIL,
    _fet,
    _group,
    _row,
    _shorted_circuit,
    _tie,
    _write,
)
from klayout_tools import _time_budget
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError
from klayout_tools.extract_declared_port_terminals import (
    DeviceTerminal,
    tied_device_ports,
)
from klayout_tools.extract_declared_ports import ResistancePort
from test_extract_resistance_ports import _graphs, _pairs


def _sky130_fet(tmp_path) -> str:
    """A sky130 NMOS with li1 on its source, drain and gate. The deck curates
    no diffusion contacts, so a source or drain has nothing to attach a port."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("SKY")
    for layer, datatype, *bounds in [
        (65, 20, 0, 0, 3000, 1000),
        (93, 44, -150, -150, 3150, 1150),
        (66, 20, 1400, -300, 1600, 1300),
        (66, 20, 1200, 1100, 1800, 1700),
        (66, 44, 1450, 1250, 1550, 1350),
        (66, 44, 415, 415, 585, 585),
        (67, 20, 400, -1050, 600, 930),
        (66, 44, 2415, 415, 2585, 585),
        (67, 20, 2400, 80, 2600, 2800),
    ]:
        top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(*bounds))
    for text, x, y in (("S", 500, -900), ("D", 2500, 2650), ("G", 1500, 1500)):
        top.shapes(layout.layer(67, 5)).insert(kdb.Text(text, x, y))
    layout.write(str(tmp_path / "sky.gds"))
    return str(tmp_path / "sky.gds")


@pytest.mark.parametrize(
    ("members", "message"),
    [
        ("$9.S", "'row': device '$9' is not in the extracted netlist"),
        ("$1.Q", "'row': device '$1' has no terminal 'Q' (it has B, D, G, S)"),
        ("$1.D", "'row': device '$1' terminal 'D' is on net 'D1', not 'RAIL'"),
        ("$1.G+$1.S", "'row': device '$1' terminal 'G' is on net 'G1', not 'RAIL'"),
    ],
)
def test_a_selection_the_netlist_cannot_place_is_refused_by_name(
    tmp_path, members, message
):
    path = _row(tmp_path)
    with pytest.raises(ExtractError, match=re.escape(message)):
        _group(path, members.split("+"))


def test_a_gate_is_not_a_contacted_source_or_drain(tmp_path):
    path = _row(tmp_path)
    ports = ["name=gate,net=G1,layer=metal0,edge=left", "name=x,net=G1,terminals=$1.G"]
    with pytest.raises(
        ExtractError,
        match=re.escape(
            "'x': device '$1' terminal 'G' is not a MOS source or drain; only S "
            "and D reach a net through a contact"
        ),
    ):
        _graphs(path, ports)


def test_a_selection_on_a_second_net_is_resolved_too(tmp_path):
    """The tie on the rail is sound; the selection on the drain net is not.
    Resolving the request's selections must not stop at the first net."""
    path = _row(tmp_path)
    ports = [
        RAIL,
        _tie("row", "$1.S", "$2.S"),
        "name=d,net=D1,layer=metal0,edge=left",
        "name=dd,net=D1,terminals=$1.S",
    ]
    with pytest.raises(
        ExtractError,
        match=re.escape("'dd': device '$1' terminal 'S' is on net 'RAIL', not 'D1'"),
    ):
        _graphs(path, ports)


def test_a_deck_without_diffusion_contacts_refuses_the_selection_by_name(tmp_path):
    """sky130 curates no diffusion contacts: a source or drain there has no
    attachment for a port, which is an error naming it, never a quiet drop."""
    path = _sky130_fet(tmp_path)
    ports = ["name=s,net=S,layer=metal0,edge=bottom", "name=row,net=S,terminals=$1.S"]
    with pytest.raises(
        ExtractError,
        match=re.escape(
            "'row': device '$1' terminal 'S': this deck has no diffusion contacts, "
            "so a source or drain has no contact for a port to attach to"
        ),
    ):
        _graphs(path, ports, "sky130")


def test_a_selection_without_contacted_diffusion_is_refused_not_dropped():
    """Behind the deck check: a selected terminal that yields no contacted
    diffusion on its net is named, never left out of the tie. A net with none
    of the selections is simply not tied."""
    circuit = kdb.Circuit()
    net = circuit.create_net("RAIL")
    member = DeviceTerminal("$1", "S")
    ports = [ResistancePort("row", "RAIL", terminals=(member,))]
    with pytest.raises(
        ExtractError,
        match=re.escape(
            "'row': device '$1' terminal 'S' has no contacted source or drain "
            "diffusion on this net for the port to attach to"
        ),
    ):
        tied_device_ports(None, net, None, None, 0.001, ports, {member: net.cluster_id})
    assert tied_device_ports(None, net, None, None, 0.001, ports, {}) == ([], {})


def test_terminal_on_unmeasured_same_named_island_fails_the_cli(tmp_path, capsys):
    shapes, labels = [], []
    _fet(shapes, labels, 0, 1)
    # Leave the source uncontacted. Name the drain after the anonymous source
    # so only one of the two clusters with that reported name has a graph.
    shapes = [
        (layer, box) for layer, box in shapes if layer not in (CO, M1) or box[2] >= 0.5
    ]
    labels = [
        (layer, "$3" if name == "D1" else name, x, y) for layer, name, x, y in labels
    ]
    path = _write(tmp_path / "no-source.gds", "TOP", shapes, labels)
    result = main(
        [
            "extract",
            path,
            "--deck",
            "gf180mcu",
            "--parasitics",
            "--resistance-graph",
            "--resistance-port",
            r"name=end,net=\$3,layer=metal0,box=1.05:0.39:1.27:0.61",
            "--resistance-port",
            r"name=both,net=\$3,terminals=$1.S+$1.D",
            "--format",
            "json",
        ]
    )
    assert result == 1
    captured = capsys.readouterr()
    message = json.loads(captured.out or captured.err)["error"]["message"]
    assert (
        "'both': device '$1' terminal 'S' cannot attach because its own island"
        in message
    )


def test_measured_terminal_port_keeps_the_per_net_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(_time_budget, "clock", itertools.count().__next__)
    graph = _group(
        _row(tmp_path), ["$1.S", "$2.S"], resistance_graph_caps={"max_net_seconds": 0.5}
    )
    assert graph["status"] == "unsupported"
    assert [note["code"] for note in graph["diagnostics"]] == [
        "graph_time_budget_exceeded"
    ]


def test_a_refused_selection_fails_the_cli_with_its_name(tmp_path, capsys):
    path = _row(tmp_path)
    argv = ["extract", path, "--deck", "gf180mcu", "--top", "ROW", "--parasitics"]
    argv += ["--resistance-graph", "--resistance-port", RAIL]
    argv += ["--resistance-port", _tie("row", "$1.S", "$7.S"), "--format", "json"]
    assert main(argv) == 1
    captured = capsys.readouterr()
    report = json.loads(captured.out or captured.err)
    assert (
        "'row': device '$7' is not in the extracted netlist"
        in report["error"]["message"]
    )


@pytest.mark.parametrize(
    ("selector", "message"),
    [
        ("terminals=", "'row': terminals selects no device terminal"),
        ("terminals=$1", "'row': '$1' is not <device>.<terminal>"),
        ("terminals=$1.S+", "'' is not <device>.<terminal>"),
        ("terminals=$1.S+$1.S", "'row': '$1.S' is selected more than once"),
        ("terminals=$1.S,layer=metal0", "'row': terminals reaches the net through"),
        ("terminals=$1.S,box=0:0:1:1", "give none of layer, box, edge"),
        ("terminals=7", "'row': '7' is not <device>.<terminal>"),
    ],
)
def test_malformed_terminal_selections_are_refused(tmp_path, selector, message):
    path = _row(tmp_path)
    with pytest.raises(ExtractError, match=re.escape(message)):
        _graphs(path, [RAIL, f"name=row,net=RAIL,{selector}"])


@pytest.mark.parametrize(
    ("terminals", "message"),
    [
        ([], "terminals selects no device terminal"),
        ([{"device": "$1"}], "is not <device>.<terminal>"),
        ([{"device": "$1", "terminal": "S", "pin": 1}], "unknown key(s) pin"),
        (7, "terminals must be <device>.<terminal> selections"),
    ],
)
def test_request_document_terminal_objects_are_checked(tmp_path, terminals, message):
    path = _row(tmp_path)
    ports = [{"name": "rail", "net": "RAIL", "layer": "metal1", "edge": "left"}]
    ports.append({"name": "row", "net": "RAIL", "terminals": terminals})
    with pytest.raises(ExtractError, match=re.escape(message)):
        _graphs(path, ports)


def test_flag_and_request_document_agree(tmp_path, capsys):
    path = _row(tmp_path)
    argv = ["extract", path, "--deck", "gf180mcu", "--top", "ROW", "--parasitics"]
    argv += ["--resistance-graph", "--resistance-port", RAIL]
    argv += ["--resistance-port", _tie("row", "$1.S", "$2.S"), "--format", "json"]
    assert main(argv) == 0
    flags = json.loads(capsys.readouterr().out)

    request = {
        "schema": "klt.extract.request/1",
        "file": path,
        "deck": "gf180mcu",
        "top": "ROW",
        "parasitics": True,
        "resistance_graph": True,
        "resistance_ports": [
            {"name": "rail", "net": "RAIL", "layer": "metal1", "edge": "left"},
            {
                "name": "row",
                "net": "RAIL",
                "terminals": ["$1.S", {"device": "$2", "terminal": "S"}],
            },
        ],
    }
    document = tmp_path / "request.json"
    document.write_text(json.dumps(request))
    assert main(["extract", str(document), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["parasitics"] == flags["parasitics"]
    (rail,) = [n for n in flags["parasitics"]["nets"] if n["net"] == "RAIL"]
    assert _pairs(rail["resistance_graph"]) == {
        ("rail", "row"): pytest.approx(_shorted_circuit(3, 2, 6.3, 4.5), rel=1e-9)
    }
